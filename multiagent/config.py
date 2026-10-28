"""Config loading.

With no config file MultiAgent uses the built-in provider setup (defaults.py) and the API keys you enter in
Settings (stored by store.py). A config file (multiagent.json) replaces the built-in setup and may also hold keys.

Per provider you may combine any of:
  "keys":       ["AIza...", "${GEMINI_KEY_2}"]       inline or ${ENV}
  "keys_env":   "GEMINI_API_KEYS"                    one env var, comma/newline separated
  "key_env_prefix": "GEMINI_API_KEY"                 GEMINI_API_KEY, GEMINI_API_KEY_1, _2, ...
  "limits": {"default": {"rpm":..,"rpd":..,"tpm":..,"tpd":..,"concurrent":..},
             "per_model": {"model-id": {...}}}       limits apply to EACH key on EACH model
  "shared_limits": {"rpm": 20, "rpd": 50}            one allowance that all of a key's models share (OpenRouter, NVIDIA)
  "reset_tz":   "America/Los_Angeles"                when daily quotas reset
  "models":     [...]                                models to start with ("provider/*" in agent.models means all of them)
  "discover":   true | {"free_only": true, "max": 20, "authoritative": true, "exclude": ["*preview*"]}
                                                     ask the provider which models it offers right now (GET /models)
  "efforts":    ["low","medium","high"]              thinking levels its models take (or {"model-pattern": [...]})
  "effort_param": "reasoning_effort" | "reasoning.effort" | null    how a thinking level is sent
  "vision_models": ["gemini-*", "llama-4*"]          which models accept images (default: name heuristic)
  "image_format": "openai" | "nim_inline"            how images are embedded (nim_inline for some NVIDIA VLMs)

Top-level optional sections:  "media" (stt + custom media tools), "search" (web search engine), "web" (dashboard),
"dispatcher" (which Gemini model chooses the model for each task; see dispatch.py).
There is no order of providers or models: agent.models only says which ones may be used ("*" = all).
"""
from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import time
from pathlib import Path

from .catalog import efforts_of, profile
from .choices import BASE_EFFORTS, EFFORTS, KEY_ORDERS, parse_key_order
from .providers import ProviderError, build_provider
from .defaults import DEFAULT_CONFIG
from .quota import QuotaManager, describe_state
from .store import Prefs, Vault, VaultError, config_dir, fingerprint, hide, open_default, split_keys

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

VISION_HINT = re.compile(
    r"(vision|(^|[-_/])vl([-_:.]|$)|gemini|gpt-4o|gpt-4\.1|gpt-5|llava|llama-?4|pixtral|gemma-?3|claude|qwen.*vl|"
    r"kimi-vl|minicpm-v|paligemma|phi-3.*vision|phi-4-multimodal)", re.I)


# What the keys of a few well-known providers look like - only used to warn about a key pasted under the wrong provider.
KEY_HINTS = {"gemini": re.compile(r"AIza[\w-]{10,}"), "groq": re.compile(r"gsk_"), "nvidia": re.compile(r"nvapi-"),
             "openrouter": re.compile(r"sk-or-"), "huggingface": re.compile(r"hf_"), "cerebras": re.compile(r"csk-")}
NOTE_MARK = "(note:"            # add_keys() puts this in front of a warning; the Settings page shows such messages in yellow

# Models that are not for chat (so useless to an agent): left out of what discovery finds.
NOT_CHAT = re.compile(r"embed|whisper|tts\b|orpheus|guard|moderat|rerank|image|dall|diffusion|flux|transcri|speech|"
                      r"audio|ocr|safeguard|imagen|veo|lyria|banana|nv-|parse|retriev|clip|siglip|reward|live", re.I)
DISPATCHER_DEFAULTS = {"enabled": True, "rewrite": True, "provider": "gemini",
                       "models": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash"]}
CACHE_FRESH = 12 * 3600          # a model list younger than this is not asked for again at start-up
CACHE_MAX_AGE = 14 * 86400       # an older one is ignored


def _expand(v: str) -> str:
    return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), v).strip()


def collect_keys(cfg: dict) -> list[str]:
    keys = [_expand(k) for k in cfg.get("keys", [])]
    if cfg.get("keys_env"):
        keys += [p.strip() for p in re.split(r"[,\n]", os.environ.get(cfg["keys_env"], ""))]
    prefix = cfg.get("key_env_prefix")
    if prefix:
        for name, val in sorted(os.environ.items()):
            if name == prefix or re.fullmatch(re.escape(prefix) + r"_\d+", name):
                keys.append(val.strip())
    return [k for k in keys if k]


class Config:
    def __init__(self, data: dict, log=print, vault: Vault | None = None, prefs: Prefs | None = None):
        self.data = copy.deepcopy(data)
        self.agent = self.data.setdefault("agent", {})
        self.media, self.search, self.web = (self.data.get(k, {}) for k in ("media", "search", "web"))
        self.log = log
        self.vault, self.prefs = vault or Vault(None), prefs or Prefs(None)
        if self.prefs.problem:
            log(f"[settings] {self.prefs.problem}")
        self.defs: dict = self.data.get("providers", {})            # every provider you can add keys for
        self.config_keys = {n: collect_keys(p) for n, p in self.defs.items()}      # keys from the file / env vars
        for spec in self.prefs.get("models_added", []):            # models added in Settings
            try:
                self._add_model(spec, remember=False)
            except VaultError as e:                                # its provider is gone from the config, or you listed it yourself since
                log(f"[settings] saved model '{spec}' ignored: {e}")
        self.providers: dict = {}                                  # built providers (only those that have keys)
        self.manager = QuotaManager({n: {"keys": [], "limits": p.get("limits", {}),
                                         "shared_limits": p.get("shared_limits"), "reset_tz": p.get("reset_tz", "UTC")}
                                     for n, p in self.defs.items()})
        order = self.prefs.get("key_order") or self.agent.get("key_order", "balance")
        self.manager.key_order = order if order in KEY_ORDERS else "balance"
        dcfg = self.data.get("dispatcher")
        self.dispatcher: dict = {**DISPATCHER_DEFAULTS, **(dcfg if isinstance(dcfg, dict) else {})}
        self.pool: list[tuple[str, str]] = []              # the models that can run right now (no order of use)
        self.discovered: dict[str, dict[str, dict]] = {}   # provider -> {model id: info} asked from the provider
        self.gone: dict[str, set] = {}                     # declared models an authoritative provider no longer lists
        self.discovered_at = 0.0
        self._load_cache()
        self.declared: list[tuple[str, str]] = self._declared(log)
        self.refresh_keys()

    # ------------------------------------------------------------------ keys ---------------------------
    def provider_keys(self, provider: str) -> list[str]:
        """File/env keys first, then the keys saved in Settings, in the order you arranged them."""
        return list(dict.fromkeys(self.config_keys.get(provider, []) + self.vault.keys(provider)))

    def refresh_keys(self) -> None:
        """Apply the current keys (file + env + vault), the disabled providers / keys and the models to the
        running router. Safe to call any time."""
        off_keys = self.prefs.get("disabled_keys", {})
        self.manager.off_providers = {p for p in self.prefs.get("disabled_providers", []) if p in self.defs}
        for name, pcfg in self.defs.items():
            keys = self.provider_keys(name)
            self.manager.set_keys(name, keys)
            fps = set(off_keys.get(name, []))
            for e in self.manager.keys[name]:
                e.disabled = fingerprint(name, e.key) in fps
            if keys and name not in self.providers:
                self.providers[name] = build_provider(name, pcfg)
            elif not keys:
                self.providers.pop(name, None)
        self.declared = self._declared(lambda s: None)
        shown = [t for t in self.declared if self.manager.keys.get(t[0])]          # has keys (maybe disabled)
        self.manager.prime(shown)                                                  # monitors list disabled ones too
        self.pool = [t for t in shown if self.provider_usable(t[0])]

    # What is switched on or off is kept in ONE place - the quota manager, which the router actually obeys.
    # settings.json only remembers it for the next run (refresh_keys() copies it back into the manager).
    def provider_usable(self, provider: str) -> bool:
        """The provider is switched on and has at least one key that is switched on."""
        return self.manager.provider_state(provider) in ("ok", "dead")

    def provider_enabled(self, provider: str) -> bool:
        return provider not in self.manager.off_providers

    def key_enabled(self, provider: str, key: str) -> bool:
        return not any(e.disabled for e in self.manager.keys.get(provider, []) if e.key == key)

    def _store(self, **values) -> str:
        """Remember settings for the next run. Returns "" - or a note to append to the message you show: the change
        itself already applies, only remembering it failed (read-only folder, ...)."""
        err = self.prefs.update(**values)
        return f"   {NOTE_MARK} not remembered for next time - {err})" if err else ""

    def why_unavailable(self, text: str) -> str | None:
        """You named a model that is not in the list of models that can run right now. If it is one you have set
        up, say why its provider can't be used (switched off, no key, every key off or rejected); else None."""
        t = text.strip().lower()
        for prov, model in self.declared:
            full = f"{prov}/{model}".lower()
            if t and (t == prov.lower() or t in full):
                state = self.manager.provider_state(prov)
                if state != "ok":
                    return describe_state(prov, state)
        return None

    def set_provider_enabled(self, provider: str, enabled: bool) -> str:
        if provider not in self.defs:
            raise VaultError(f"unknown provider '{provider}' (providers: {', '.join(self.defs)})")
        off = [p for p in self.prefs.get("disabled_providers", []) if p != provider]
        if not enabled:
            off.append(provider)
        note = self._store(disabled_providers=off)
        self.refresh_keys()
        return f"{provider} {'enabled' if enabled else 'disabled - none of its keys or models will be used'}" + note

    def set_key_enabled(self, provider: str, key: str, enabled: bool) -> str:
        if provider not in self.defs or key not in self.provider_keys(provider):
            raise VaultError("no such key")
        note = self._flag_key(provider, key, not enabled)
        self.refresh_keys()
        return ("key enabled" if enabled else "key disabled - it won't be used until you enable it again") + note

    def _flag_key(self, provider: str, key: str, off: bool) -> str:
        """Remember a key as switched off (or on again). Returns the note from _store()."""
        fp, allk = fingerprint(provider, key), dict(self.prefs.get("disabled_keys", {}))
        cur = [f for f in allk.get(provider, []) if f != fp] + ([fp] if off else [])
        if cur:
            allk[provider] = cur
        else:
            allk.pop(provider, None)
        return self._store(disabled_keys=allk)

    def no_models_reason(self) -> str:
        """Why no model can run (used in error messages)."""
        if not any(self.manager.keys.get(p) for p in self.defs):
            return ("no API keys yet - add one in Settings (F10 > API keys, in the full-screen app), "
                    "or set an environment variable such as GEMINI_API_KEY")
        why = "; ".join(self.manager.explain(self.declared)) or "nothing is available"
        return (f"every provider / key is disabled or unusable ({why}) - re-enable one with /enable <provider>, "
                "or in Settings (F10 > API keys)")

    def key_rows(self, provider: str) -> list[dict]:
        """One dict per key, in the order they are tried: src ('config' = file / environment, 'saved' = Settings),
        idx (position among the saved keys, None for config keys), key, dead (rejected by the provider),
        disabled (turned off by you), status ('off' provider switched off | 'disabled' | 'dead' | 'ready' - the
        keys of render.KEY_STATUS, so every screen words it the same way)."""
        dead = {e.key for e in self.manager.keys.get(provider, []) if e.dead}
        provider_off = not self.provider_enabled(provider)

        def row(src, idx, k):
            off = not self.key_enabled(provider, k)
            return {"src": src, "idx": idx, "key": k, "dead": k in dead, "disabled": off,
                    "status": "off" if provider_off else "disabled" if off else "dead" if k in dead else "ready"}
        rows = [row("config", None, k) for k in self.config_keys.get(provider, [])]
        have = {r["key"] for r in rows}
        rows += [row("saved", i, k) for i, k in enumerate(self.vault.keys(provider)) if k not in have]
        return rows

    def add_keys(self, provider: str, text: str) -> str:
        keys = split_keys(text)
        if not keys:
            raise VaultError("paste an API key first")
        have, added, dup = set(self.provider_keys(provider)), 0, 0
        for k in keys:
            if k in have:
                dup += 1
                continue
            self.vault.add(provider, k)
            have.add(k)
            added += 1
        self.refresh_keys()
        if not added:
            return "already present"
        msg = f"added {added} key(s)" + (f", {dup} already present" if dup else "")
        for k in keys:                                  # soft warning, never blocks: Groq key pasted under Gemini, ...
            owner = next((p for p, rx in KEY_HINTS.items() if rx.match(k)), None)
            if owner and owner != provider and owner in self.defs:
                msg += f"   {NOTE_MARK} {hide(k)} looks like a {owner} key, not a {provider} key - check the provider on the left)"
                break
        return msg

    def replace_key(self, provider: str, index: int, text: str) -> str:
        keys = split_keys(text)
        if len(keys) != 1:
            raise VaultError("paste exactly one key to replace with")
        if keys[0] in self.config_keys.get(provider, []):
            raise VaultError("that key already comes from your config / environment")
        old = self.vault.keys(provider)[index] if 0 <= index < len(self.vault.keys(provider)) else None
        self.vault.replace(provider, index, keys[0])
        note = self._flag_key(provider, old, False) if old else ""       # the new key starts enabled
        self.refresh_keys()
        return "key replaced" + note

    def remove_key(self, provider: str, index: int) -> str:
        key = self.vault.remove(provider, index)
        note = self._flag_key(provider, key, False)     # forget its disabled flag too
        self.refresh_keys()
        return "key removed" + note

    def move_key(self, provider: str, index: int, delta: int) -> int:
        new = self.vault.move(provider, index, delta)
        self.refresh_keys()
        return new

    def needs_keys(self) -> bool:
        """True when no remote provider has a key yet (an entry that points at your own machine doesn't count)."""
        def local(n):
            u = self.defs[n].get("base_url", "")
            return "localhost" in u or "127.0.0.1" in u
        return not any(self.manager.keys.get(n) and not local(n) for n in self.defs)

    def set_key_order(self, mode: str) -> str:
        """'balance' or 'ordered' (anything else raises ValueError). Returns "" or a note, like the other setters."""
        self.manager.key_order = parse_key_order(mode)
        return self._store(key_order=self.manager.key_order)

    # ------------------------------------------------------------------ models -------------------------
    def _add_model(self, spec: str, remember: bool = True) -> str:
        prov, _, model = spec.strip().partition("/")
        if prov not in self.defs or not model or model == "*":
            raise VaultError("use the form provider/model-id, e.g. gemini/gemini-2.0-flash  "
                             f"(providers: {', '.join(self.defs)})")
        models = self.defs[prov].setdefault("models", [])
        if model in models:
            raise VaultError(f"{spec} is already listed")
        models.append(model)
        specs = self.agent.setdefault("models", ["*"])
        if "*" not in specs and f"{prov}/*" not in specs and spec not in specs:
            specs.append(spec)
        note = ""
        if remember:
            note = self._store(models_added=list(dict.fromkeys(self.prefs.get("models_added", []) + [spec])))
        return f"added {spec}" + note

    def add_model(self, spec: str) -> str:
        out = self._add_model(spec)
        self.refresh_keys()
        return out

    def remove_model(self, spec: str) -> str:
        added = self.prefs.get("models_added", [])
        if spec not in added:
            raise VaultError("only models you added yourself can be removed here")
        prov, _, model = spec.partition("/")
        if model in self.defs.get(prov, {}).get("models", []):
            self.defs[prov]["models"].remove(model)
        self.agent["models"] = [m for m in self.agent.get("models", []) if m != spec]
        note = self._store(models_added=[m for m in added if m != spec])
        self.refresh_keys()
        return f"removed {spec}" + note

    def is_vision(self, provider: str, model: str) -> bool:
        lst = self.defs.get(provider, {}).get("vision_models")
        if lst is not None:
            return any(fnmatch.fnmatch(model, pat) for pat in lst)
        return bool(VISION_HINT.search(model))

    def models_of(self, provider: str) -> list[str]:
        """Every model of a provider: the ones in its config (and the ones you added), then those it told us about -
        minus the declared ones an authoritative provider no longer lists."""
        own = [m for m in self.defs.get(provider, {}).get("models", []) if m not in self.gone.get(provider, ())]
        return own + [m for m in self.discovered.get(provider, {}) if m not in own]

    def _declared(self, log) -> list[tuple[str, str]]:
        """Every model you allow (agent.models; "*" = all), whether or not its provider has a key yet. The order is
        only the order things are listed in - nothing is tried in this order."""
        out: list[tuple[str, str]] = []
        for spec in self.agent.get("models", ["*"]):
            prov, _, model = spec.partition("/")
            if prov == "*" or spec == "*":
                provs, model = list(self.defs), "*"
            elif prov in self.defs:
                provs = [prov]
            else:
                log(f"[config] '{spec}': provider '{prov}' not configured - skipped")
                continue
            for p in provs:
                for m in (self.models_of(p) if model in ("*", "") else [model]):
                    if (p, m) not in out:
                        out.append((p, m))
        return out

    def efforts_for(self, provider: str, model: str) -> tuple[str, ...]:
        """The thinking levels this model takes, weakest first (empty: none, so no level is ever sent to it)."""
        pc = self.defs.get(provider, {})
        want = pc.get("efforts")
        if isinstance(want, dict):
            for pat, levels in want.items():
                if fnmatch.fnmatch(model, pat):
                    return tuple(e for e in EFFORTS if e in levels)
        elif isinstance(want, list):
            return tuple(e for e in EFFORTS if e in want)
        if not pc.get("effort_param", "reasoning_effort"):
            return ()                                # this provider has no way to send a level, whatever the model's name says
        seen = (self.discovered.get(provider, {}).get(model) or {}).get("efforts")
        if seen:
            return tuple(e for e in EFFORTS if e in seen)
        known = efforts_of(model)
        if known is not None:
            return known
        return BASE_EFFORTS

    # ------------------------------------------------------------------ discovery ------------------------
    def _cache_file(self) -> Path:
        return config_dir() / "models-cache.json"

    def _load_cache(self) -> None:
        """Model lists found by an earlier run, so the app starts with them (and without waiting for the network)."""
        try:
            data = json.loads(self._cache_file().read_text(encoding="utf-8"))
            saved = float(data["saved"])
            if time.time() - saved > CACHE_MAX_AGE:
                return
            for name, entry in data["providers"].items():
                if name in self.defs and entry.get("base_url") == self.defs[name].get("base_url") \
                        and isinstance(entry.get("models"), dict):
                    self.discovered[name] = {k: v for k, v in entry["models"].items() if isinstance(v, dict)}
                    self.gone[name] = {m for m in entry.get("gone", []) if isinstance(m, str)}
            self.discovered_at = saved
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass                                # no cache, or an unusable one: just ask again

    def _save_cache(self) -> None:
        data = {"saved": self.discovered_at,
                "providers": {n: {"base_url": self.defs[n].get("base_url"), "models": m,
                                  "gone": sorted(self.gone.get(n, ()))}
                              for n, m in self.discovered.items() if n in self.defs}}
        try:
            f = self._cache_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass                                # losing the cache costs one extra request next time, nothing more

    def discoverable(self) -> list[str]:
        """Providers that can be asked for their models now: 'discover' is on and they have a usable key."""
        return [n for n, p in self.defs.items() if p.get("discover") and n in self.providers and self.provider_usable(n)]

    def discovery_due(self) -> bool:
        """Some provider that can be asked has no list yet (first run, a new key, a cache that was not usable), or the
        lists are older than CACHE_FRESH."""
        names = self.discoverable()
        return bool(names) and (time.time() - self.discovered_at > CACHE_FRESH or any(n not in self.discovered for n in names))

    def discover(self, names: list[str] | None = None) -> list[str]:
        """Ask providers which models they offer right now. Returns one line per provider ("nvidia: 16 models",
        "groq: couldn't list models (...)"). Blocks on the network: call it from a thread."""
        notes: list[str] = []
        for name in names or self.discoverable():
            prov, pc = self.providers.get(name), self.defs.get(name, {})
            if prov is None:
                continue
            opts = pc.get("discover") if isinstance(pc.get("discover"), dict) else {}
            infos, err = None, "no usable key"
            for e in self.manager.keys.get(name, []):
                if e.dead or e.disabled:
                    continue
                try:
                    infos = prov.list_models(e.key)
                    break
                except ProviderError as ex:
                    err = str(ex)[:120]
            if infos is None:
                notes.append(f"{name}: couldn't list models ({err})")
                continue
            by_hand = {s.partition("/")[2] for s in self.prefs.get("models_added", []) if s.partition("/")[0] == name}
            mine = set(pc.get("models", [])) - by_hand                  # models you added yourself are never hidden
            ids = {i["id"] for i in infos}
            self.gone[name] = (mine - ids) if opts.get("authoritative") and ids else set()
            keep = [i for i in infos if self._wanted(i, opts) and i["id"] not in pc.get("models", [])]
            keep.sort(key=lambda i: -profile(i["id"]).tier)
            self.discovered[name] = {i["id"]: i for i in keep[:int(opts.get("max", 20))]}
            notes.append(f"{name}: {len(infos)} models offered, {len(self.discovered[name])} added")
        self.discovered_at = time.time()
        self._save_cache()
        self.refresh_keys()
        return notes

    @staticmethod
    def _wanted(info: dict, opts: dict) -> bool:
        mid = info["id"]
        if NOT_CHAT.search(mid) or any(fnmatch.fnmatch(mid, pat) for pat in opts.get("exclude", [])):
            return False
        if opts.get("free_only") and info.get("free") is not True:
            return False
        return info.get("tools") is not False          # a model known to lack tool calls is no use to an agent


def config_paths(path: str | None) -> list[str]:
    if path:
        return [path]
    return ["multiagent.json", str(config_dir() / "config.json")]


def load_config(path: str | None, log=print, vault: Vault | None = None, prefs: Prefs | None = None) -> Config:
    """Config file if there is one, otherwise the built-in providers. Keys come from the file, environment
    variables and the vault (Settings -> API keys)."""
    if vault is None and prefs is None:
        vault, prefs = open_default()
    for c in config_paths(path):
        if Path(c).is_file():
            try:
                data = json.loads(Path(c).read_text(encoding="utf-8"))
            except ValueError as e:
                raise SystemExit(f"{c} is not valid JSON: {e}")
            return Config(data, log, vault, prefs)
    if path:
        raise SystemExit(f"Config file not found: {path}")
    return Config(DEFAULT_CONFIG, log, vault, prefs)
# Updated 2026-10-28
