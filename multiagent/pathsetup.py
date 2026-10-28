"""Put MultiAgent's `bin` folder on your Windows *user* PATH, so `multiagent` works in any new terminal.

Used by add-to-path.cmd:   python -m multiagent --add-to-path   |   python -m multiagent --remove-from-path

Only your user PATH (HKEY_CURRENT_USER\\Environment) is changed, never the system PATH. The old value is saved to
a backup file first, other entries are left exactly as they were (including %VARIABLES% in them), and running it
twice changes nothing. Standard library only, so it works before the other packages are installed.
"""
from __future__ import annotations

import ntpath
import os
import subprocess
import sys
import time
from pathlib import Path

from .store import config_dir

MAX_PATH_VALUE = 32000          # Windows environment values are limited to 32,767 characters


def bin_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "bin"


def _norm(entry: str) -> str:
    """PATH entry -> comparable form: variables expanded, quotes / trailing backslash / case / slashes ignored."""
    entry = entry.strip().strip('"')
    return ntpath.normcase(ntpath.normpath(ntpath.expandvars(entry))) if entry else ""


def _holds_multiagent(entry: str) -> bool:
    """True if this PATH entry is the `bin` folder of another extracted MultiAgent copy.

    That means `...\\bin\\multiagent.cmd` sitting next to `...\\multiagent\\__main__.py`. A shared tools folder that merely
    contains a file called multiagent.cmd does not count, so it is never taken off your PATH.
    """
    try:
        d = ntpath.expandvars(entry.strip().strip('"'))
        return (os.path.isfile(os.path.join(d, "multiagent.cmd"))
                and os.path.isfile(os.path.join(d, os.pardir, "multiagent", "__main__.py")))
    except (OSError, ValueError):
        return False


def _read_path(reg) -> str:
    with reg.OpenKey(reg.HKEY_CURRENT_USER, "Environment", 0, reg.KEY_READ) as key:
        try:
            value, _kind = reg.QueryValueEx(key, "Path")      # raw: %VARIABLES% stay unexpanded
        except FileNotFoundError:
            return ""
    return value if isinstance(value, str) else ""


def _write_path(reg, value: str) -> None:
    with reg.OpenKey(reg.HKEY_CURRENT_USER, "Environment", 0, reg.KEY_SET_VALUE) as key:
        reg.SetValueEx(key, "Path", 0, reg.REG_EXPAND_SZ, value)


def _broadcast_env_change() -> None:
    """Tell running programs (Explorer, new terminals) that the environment changed. Best effort."""
    try:
        import ctypes
        result = ctypes.c_long()
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))
    except Exception:
        pass


def _backup(old: str, backup_dir: Path | None) -> Path | None:
    try:
        d = backup_dir or config_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / "path-backup.txt"
        p.write_text(f"User PATH before MultiAgent changed it ({time.strftime('%Y-%m-%d %H:%M:%S')}):\n{old}\n",
                     encoding="utf-8")
        return p
    except OSError:
        return None


def add_to_path(folder: Path, reg, say=print, backup_dir: Path | None = None, notify=_broadcast_env_change) -> int:
    """0 = done (or already there), 1 = problem. `reg` is the winreg module (or a stand-in for tests)."""
    folder = Path(folder)
    if not (folder / "multiagent.cmd").is_file():
        say(f"multiagent.cmd was not found in {folder}.\nExtract the whole zip first and run this from the extracted folder.")
        return 1
    mine = _norm(str(folder))
    try:
        old = _read_path(reg)
        keep: list[str] = []
        found, changed, replaced = False, False, []
        for part in old.split(";"):
            if not part.strip():
                changed = changed or bool(part)           # a stray empty / blank entry is tidied away
                continue
            if _norm(part) == mine:
                if found:
                    changed = True                          # duplicate of ours
                    continue
                found = True
                keep.append(part)
            elif _holds_multiagent(part):
                replaced.append(part)                       # an older MultiAgent copy would shadow this one
                changed = True
            else:
                keep.append(part)
        if not found:
            keep.append(str(folder))
            changed = True
        new = ";".join(keep)
        if not changed:
            say(f"Already on your PATH: {folder}\nOpen a new terminal and type: multiagent")
            return 0
        if len(new) > MAX_PATH_VALUE:
            say("Your PATH is too long to add another entry safely. Nothing was changed.")
            return 1
        saved = _backup(old, backup_dir)
        _write_path(reg, new)
    except OSError as e:
        say(f"Could not change your PATH: {e}")
        return 1
    notify()
    say(f"Added to your user PATH: {folder}")
    for r in replaced:
        say(f"Replaced an older MultiAgent entry: {r}")
    say("Open a NEW Command Prompt or PowerShell window (windows that are already open keep the old PATH) and type:\n"
        "    multiagent\n"
        "or, to work in a project folder:  multiagent -w C:\\path\\to\\project")
    if saved:
        say(f"(Your PATH before the change was saved in {saved})")
    return 0


def remove_from_path(folder: Path, reg, say=print, backup_dir: Path | None = None, notify=_broadcast_env_change) -> int:
    mine = _norm(str(Path(folder)))
    try:
        old = _read_path(reg)
        parts = [p for p in old.split(";") if p.strip()]
        keep = [p for p in parts if _norm(p) != mine]
        if len(keep) == len(parts):
            say(f"{folder} was not on your PATH. Nothing changed.")
            return 0
        _backup(old, backup_dir)
        _write_path(reg, ";".join(keep))
    except OSError as e:
        say(f"Could not change your PATH: {e}")
        return 1
    notify()
    say(f"Removed from your user PATH: {folder}\nOpen a new terminal for it to take effect.")
    return 0


def _offer_packages(quiet: bool) -> None:
    """After a successful install: make sure this Python has the packages MultiAgent needs; offer to install them."""
    import importlib.util
    from .checks import textual_too_old
    missing = [m for m in ("requests", "rich", "textual", "PIL") if importlib.util.find_spec(m) is None]
    if "textual" not in missing and (old := textual_too_old()):
        missing.append(f"a newer textual (found {old})")
    if not missing:
        return
    req = bin_dir().parent / "requirements.txt"
    cmd = [sys.executable, "-m", "pip", "install", "-r", str(req)]
    shown = subprocess.list2cmdline(cmd)
    print(f"\nThis Python ({sys.executable}) is missing: {', '.join(missing)}")
    if quiet or not sys.stdin or not sys.stdin.isatty():
        print(f"Install them with:\n  {shown}")
        return
    try:
        answer = input("Install them now? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    if answer in ("", "y", "yes"):
        from .shells import child_env
        rc = subprocess.call(cmd, env=child_env())
        print("Packages installed." if rc == 0 else f"pip exited with code {rc}. Run this yourself:\n  {shown}")
    else:
        print(f"Skipped. Install them later with:\n  {shown}")


def main(remove: bool = False, quiet: bool = False) -> int:
    folder = bin_dir()
    if os.name != "nt":                      # Linux / macOS / WSL: the shell script does the same job there
        script = folder.parent / "add-to-path.sh"
        if not script.is_file():
            print(f"add-to-path.sh was not found in {folder.parent}. Extract the whole zip first.")
            return 1
        from .shells import child_env
        return subprocess.call(["sh", str(script)] + (["remove"] if remove else []) + (["-q"] if quiet else []),
                               env=child_env())
    import winreg
    rc = (remove_from_path if remove else add_to_path)(folder, winreg)
    if rc == 0 and not remove:
        _offer_packages(quiet)
    return rc
# Updated 2026-10-28
