"""Where MultiAgent keeps things you enter in the app: API keys (the vault) and preferences.

Both live in one folder (default ~/.config/multiagent, override with the MULTIAGENT_HOME environment variable):
  keys.json      API keys, grouped and ordered per provider. Plain by default; with a password the whole
                 key list is encrypted (scrypt key derivation + HMAC-SHA256 keystream + HMAC authentication,
                 all from the Python standard library).
  settings.json  last used model / auto-switch / effort / shell / key rotation, models you added, and which
                 providers / keys you disabled (keys appear only as one-way fingerprints).

Without a password the keys are only protected by file permissions (chmod 600 where the OS supports it).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
from pathlib import Path

MIN_PASSWORD = 6


def config_dir() -> Path:
    """MULTIAGENT_HOME if set; on Linux / macOS $XDG_CONFIG_HOME/multiagent if that is set; else ~/.config/multiagent."""
    home = os.environ.get("MULTIAGENT_HOME")
    if home:
        return Path(home)
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    if os.name == "posix" and xdg and os.path.isabs(xdg):          # the spec: ignore a relative path
        return Path(xdg) / "multiagent"
    return Path.home() / ".config" / "multiagent"


def _write_private(path: Path, text: str) -> None:
    """Atomic write; owner-only permissions where supported."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def hide(key: str) -> str:
    """Display form of a hidden key: shows only the first and last 4 characters of long keys."""
    if len(key) <= 12:
        return "•" * len(key)
    return f"{key[:4]}{'•' * 8}{key[-4:]}"


def fingerprint(provider: str, key: str) -> str:
    """Short one-way id of a key. Lets 'this key is disabled' be remembered without writing the key itself
    into the (unencrypted) settings file."""
    return hashlib.sha256(f"multiagent:{provider}:{key}".encode("utf-8")).hexdigest()[:20]


def split_keys(text: str) -> list[str]:
    """Pasted text -> keys (separated by commas, spaces or new lines; quotes stripped)."""
    out = []
    for part in text.replace(",", " ").replace(";", " ").split():
        part = part.strip("\"'")
        if part and part not in out:
            out.append(part)
    return out


# ------------------------------------------------------------------------------------------ crypto ---------
def _derive(password: str, salt: bytes, kdf: dict) -> tuple[bytes, bytes]:
    pw = password.encode("utf-8")
    name = kdf.get("name")
    if name == "scrypt":
        n, r, p = kdf["n"], kdf["r"], kdf["p"]
        if (not isinstance(n, int) or isinstance(n, bool) or n < 2 ** 14 or n > 2 ** 17 or n & (n - 1)
                or not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= 16
                or not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 4
                or 128 * n * r > 128 * 1024 * 1024):
            raise ValueError("unsupported scrypt parameters")
        raw = hashlib.scrypt(pw, salt=salt, n=n, r=r, p=p, dklen=64, maxmem=128 * 1024 * 1024)
    elif name == "pbkdf2":
        iterations = kdf["iter"]
        if (not isinstance(iterations, int) or isinstance(iterations, bool)
                or not 100_000 <= iterations <= 2_000_000):
            raise ValueError("unsupported PBKDF2 parameters")
        raw = hashlib.pbkdf2_hmac("sha256", pw, salt, iterations, dklen=64)
    else:
        raise ValueError("unsupported key derivation function")
    return raw[:32], raw[32:]


def _kdf_params() -> dict:
    if hasattr(hashlib, "scrypt"):
        try:
            hashlib.scrypt(b"x", salt=b"x" * 16, n=2 ** 14, r=8, p=1, dklen=16, maxmem=64 * 1024 * 1024)
            return {"name": "scrypt", "n": 2 ** 15, "r": 8, "p": 1}
        except (ValueError, MemoryError):
            pass
    return {"name": "pbkdf2", "iter": 600_000}


def _stream(enc_key: bytes, nonce: bytes, n: int) -> bytes:
    out, ctr = bytearray(), 0
    while len(out) < n:
        out += hmac.new(enc_key, nonce + ctr.to_bytes(8, "big"), hashlib.sha256).digest()
        ctr += 1
    return bytes(out[:n])


def encrypt(password: str, plaintext: bytes) -> dict:
    kdf, salt, nonce = _kdf_params(), secrets.token_bytes(16), secrets.token_bytes(16)
    ek, mk = _derive(password, salt, kdf)
    ct = bytes(a ^ b for a, b in zip(plaintext, _stream(ek, nonce, len(plaintext))))
    mac = hmac.new(mk, salt + nonce + ct, hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return {"kdf": kdf, "salt": b64(salt), "nonce": b64(nonce), "data": b64(ct), "mac": b64(mac)}


def decrypt(password: str, blob: dict) -> bytes | None:
    """None = wrong password (or the file was modified)."""
    try:
        salt, nonce = base64.b64decode(blob["salt"]), base64.b64decode(blob["nonce"])
        ct, mac = base64.b64decode(blob["data"]), base64.b64decode(blob["mac"])
        ek, mk = _derive(password, salt, blob["kdf"])
    except (KeyError, ValueError, TypeError, MemoryError):
        return None
    if not hmac.compare_digest(mac, hmac.new(mk, salt + nonce + ct, hashlib.sha256).digest()):
        return None
    return bytes(a ^ b for a, b in zip(ct, _stream(ek, nonce, len(ct))))


# ------------------------------------------------------------------------------------------ vault --------
class VaultError(Exception):
    pass


class Vault:
    """API keys grouped per provider, in the order you arranged them. path=None keeps everything in memory."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict[str, list[str]] = {}
        self.password: str | None = None        # kept in memory only, so we can re-encrypt on save
        self.encrypted = False
        self.locked = False
        self._blob: dict | None = None
        self.load()

    # -- persistence -------------------------------------------------------------------
    def load(self) -> None:
        self.data, self.encrypted, self.locked, self._blob = {}, False, False, None
        if not self.path or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise VaultError(f"cannot read {self.path}: {e}") from e
        if not isinstance(raw, dict):
            raise VaultError(f"cannot read {self.path}: not a MultiAgent key file")
        if raw.get("encrypted"):
            self.encrypted, self.locked, self._blob = True, True, raw
        else:
            try:
                self.data = self._clean(raw.get("providers", {}))
            except (TypeError, ValueError, AttributeError) as e:
                raise VaultError(f"cannot read {self.path}: the key list is not in the expected form") from e

    @staticmethod
    def _clean(d) -> dict[str, list[str]]:
        return {str(p): [k for k in dict.fromkeys(ks) if isinstance(k, str) and k] for p, ks in dict(d).items()}

    def save(self) -> None:
        if self.locked:
            raise VaultError("the key vault is locked")
        if not self.path:
            return
        body = {"providers": {p: ks for p, ks in self.data.items() if ks}}
        if self.encrypted:
            doc = {"version": 1, "encrypted": True,
                   **encrypt(self.password or "", json.dumps(body).encode("utf-8"))}
        else:
            doc = {"version": 1, "encrypted": False, **body}
        try:
            _write_private(self.path, json.dumps(doc, indent=2))
        except OSError as e:                  # read-only folder, a virus scanner holding the file, disk full ...
            raise VaultError(f"could not save {self.path}: {e.strerror or e}") from e

    def _edit(self, change):
        """Every change to the keys or the password goes through here: do it, save it, and if saving fails put
        everything back as it was - so what the app is using never differs from what is on disk."""
        before = ({p: list(ks) for p, ks in self.data.items()}, self.password, self.encrypted)
        try:
            out = change()
            self.save()
        except BaseException:
            self.data, self.password, self.encrypted = before
            raise
        return out

    # -- password ----------------------------------------------------------------------
    def unlock(self, password: str) -> bool:
        if not self.locked:
            return True
        plain = decrypt(password, self._blob or {})
        if plain is None:
            return False
        try:
            self.data = self._clean(json.loads(plain.decode("utf-8")).get("providers", {}))
        except (ValueError, AttributeError, TypeError):
            return False
        self.password, self.locked = password, False
        return True

    def set_password(self, password: str) -> None:
        if self.locked:
            raise VaultError("unlock the vault first")
        if len(password) < MIN_PASSWORD:
            raise VaultError(f"use at least {MIN_PASSWORD} characters")

        def change():
            self.password, self.encrypted = password, True
        self._edit(change)

    def clear_password(self) -> None:
        if self.locked:
            raise VaultError("unlock the vault first")

        def change():
            self.password, self.encrypted = None, False
        self._edit(change)

    # -- keys --------------------------------------------------------------------------
    def keys(self, provider: str) -> list[str]:
        return [] if self.locked else list(self.data.get(provider, []))

    def count(self) -> int:
        return 0 if self.locked else sum(len(v) for v in self.data.values())

    def _need_open(self) -> None:
        if self.locked:
            raise VaultError("the key vault is locked - unlock it first")

    def add(self, provider: str, key: str) -> None:
        self._need_open()
        if key in self.data.get(provider, []):
            raise VaultError("that key is already saved")
        self._edit(lambda: self.data.setdefault(provider, []).append(key))     # (new list for a new provider)

    def replace(self, provider: str, index: int, key: str) -> None:
        self._need_open()
        lst = self.data.get(provider, [])
        if not 0 <= index < len(lst):
            raise VaultError("no such key")
        if key in lst and lst.index(key) != index:
            raise VaultError("that key is already saved")

        def change():
            lst[index] = key
        self._edit(change)

    def remove(self, provider: str, index: int) -> str:
        self._need_open()
        lst = self.data.get(provider, [])
        if not 0 <= index < len(lst):
            raise VaultError("no such key")
        return self._edit(lambda: lst.pop(index))

    def move(self, provider: str, index: int, delta: int) -> int:
        """Moves a key up (-1) or down (+1) within its provider; returns the new index."""
        self._need_open()
        lst = self.data.get(provider, [])
        j = index + delta
        if not 0 <= index < len(lst):
            raise VaultError("no such key")
        if not 0 <= j < len(lst):
            raise VaultError("already at the " + ("top" if delta < 0 else "bottom"))

        def change():
            lst[index], lst[j] = lst[j], lst[index]
        self._edit(change)
        return j


# ---------------------------------------------------------------------------------------- preferences -----
class Prefs:
    """Small JSON file of things the Settings page remembers. path=None keeps them in memory."""

    SHAPES = {"disabled_providers": list, "disabled_keys": dict, "models_added": list}     # what the rest of the app relies on

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict = {}
        self.problem: str | None = None        # why the saved settings could not (all) be used; shown once at start-up
        self._kept = False
        self._lock = threading.Lock()          # the dashboard and the terminal can both change a setting
        if self.path and self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("expected a JSON object")
            except (OSError, ValueError) as e:
                data = {}
                self.problem = f"{self.path} could not be read ({e}) - starting from the defaults"
            odd = [k for k, t in self.SHAPES.items() if k in data and not isinstance(data[k], t)]
            for k in odd:
                del data[k]
            if odd and not self.problem:
                self.problem = f"{self.path}: ignored {', '.join(odd)} (not in the expected form)"
            if isinstance(data.get("disabled_keys"), dict):
                data["disabled_keys"] = {str(p): [f for f in fps if isinstance(f, str)]
                                         for p, fps in data["disabled_keys"].items() if isinstance(fps, list)}
            for name in ("disabled_providers", "models_added"):      # lists of names: anything else in them is noise
                if isinstance(data.get(name), list):
                    data[name] = [x for x in data[name] if isinstance(x, str)]
            self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def update(self, **kw) -> str | None:
        """Remember these values. Returns None, or a short reason if the file could not be written (the values
        still apply for this run). Callers pass that reason on to the person instead of failing silently."""
        with self._lock:
            self.data.update(kw)
            if not self.path:
                return None
            if self.problem and not self._kept:     # about to replace a file we could not read: keep what was in it
                self._kept = True
                try:
                    if self.path.is_file():
                        self.path.with_name(self.path.name + ".broken").write_bytes(self.path.read_bytes())
                except OSError:
                    pass
            try:
                _write_private(self.path, json.dumps(self.data, indent=2))
            except OSError as e:
                return f"{self.path}: {e.strerror or e}"
            return None


def open_default() -> tuple[Vault, Prefs]:
    d = config_dir()
    try:
        return Vault(d / "keys.json"), Prefs(d / "settings.json")
    except VaultError as e:
        raise SystemExit(f"{e}\nFix or delete that file and start again.")
# Updated 2026-10-28
