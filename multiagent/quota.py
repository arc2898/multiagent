"""Quota engine: tracks every (provider, key, model) combination independently.

Why per-model: e.g. Gemini free-tier quotas are per model *per key*, so key A can be
exhausted on model X and still fully available on model Y. A 429 therefore cools down
one slot, not the whole key. A 401/403 is different: that kills the key everywhere.
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

INF = float("inf")
LIMIT_FIELDS = ("rpm", "rpd", "tpm", "tpd", "concurrent")


def mask(key: str) -> str:
    """How a key is named in the monitors and in KeyEntry.label: first and last four characters. (store.hide() is a
    different thing: bullets, for the key list in Settings. The two never meet, so each stays as it is.)"""
    return key if len(key) <= 10 else f"{key[:4]}...{key[-4:]}"


def parse_duration(s) -> float | None:
    """'1m30.5s', '250ms', '12s', '2h3m' or plain seconds -> float seconds."""
    if s is None:
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        pass
    parts = re.findall(r"([\d.]+)\s*(ms|h|m|s)", str(s))
    if not parts:
        return None
    return sum(float(n) * {"ms": 0.001, "h": 3600, "m": 60, "s": 1}[u] for n, u in parts)


def fmt_wait(s: float) -> str:
    """12 -> '12s', 120 -> '2m', 7200 -> '2.0h': the one way a wait is written (monitors, Settings, dashboard).
    Rounded up like a countdown, so a 10 minute pause that was set a moment ago reads '10m', not '9m'."""
    if not math.isfinite(s):
        return "a long time"
    n = math.ceil(s)
    return f"{n}s" if n < 90 else (f"{n // 60}m" if n < 5400 else f"{n / 3600:.1f}h")


@dataclass
class Limits:
    rpm: int | None = None          # requests / minute
    rpd: int | None = None          # requests / day
    tpm: int | None = None          # tokens / minute
    tpd: int | None = None          # tokens / day
    concurrent: int | None = None   # simultaneous requests (queue-style providers)

    @classmethod
    def from_dict(cls, d: dict | None) -> "Limits":
        d = d or {}
        return cls(**{k: d.get(k) for k in LIMIT_FIELDS})

    def overlay(self, other: "Limits") -> "Limits":
        return Limits(**{k: (getattr(other, k) if getattr(other, k) is not None else getattr(self, k))
                         for k in LIMIT_FIELDS})


class DayClock:
    """Daily quotas reset at local midnight of a configurable timezone
    (e.g. America/Los_Angeles for Google). Falls back to UTC if tz data is missing."""

    def __init__(self, tz_name: str = "UTC"):
        try:
            self.tz = ZoneInfo(tz_name) if ZoneInfo else timezone.utc
        except Exception:
            self.tz = timezone.utc

    def day_id(self, now: float) -> str:
        return datetime.fromtimestamp(now, self.tz).strftime("%Y-%m-%d")

    def next_reset(self, now: float) -> float:
        dt = datetime.fromtimestamp(now, self.tz)
        nxt = (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return nxt.timestamp()


@dataclass
class KeyEntry:
    key: str
    dead: bool = False          # the provider rejected it (401 ...); revive from the Keys tab or Settings
    last_error: str = ""
    disabled: bool = False      # turned off by you in Settings (or /disable); never used until re-enabled
    hold_until: float = 0.0     # the provider wants credits (402): leave the key alone on every model until then

    @property
    def label(self) -> str:
        return mask(self.key)


class Slot:
    """Usage state of one key on one model."""

    def __init__(self, provider: str, entry: KeyEntry, model: str, limits: Limits, clock: DayClock,
                 parent: "Slot | None" = None):
        self.provider, self.entry, self.model = provider, entry, model
        self.limits, self.clock = limits, clock
        # Some providers count every model together (OpenRouter's free models share one 20 requests/minute and one
        # daily allowance; NVIDIA's 40/minute covers the whole account). That shared allowance is a Slot of its own
        # that every model slot of the key also counts against.
        self.parent = parent
        self.req: deque[float] = deque()          # request timestamps, last 60s
        self.tok: deque[list] = deque()           # [timestamp, tokens], last 60s
        self.day = clock.day_id(time.time())
        self.day_req = 0
        self.day_tok = 0
        self.cooldown_until = 0.0
        self.in_flight = 0
        self.last_used = 0.0
        self.last_error = ""
        self.total_req = 0
        self.total_tok = 0
        self.remote: dict = {}                    # values reported by response headers

    # -- bookkeeping -------------------------------------------------------
    def _roll(self, now: float) -> None:
        while self.req and self.req[0] <= now - 60:
            self.req.popleft()
        while self.tok and self.tok[0][0] <= now - 60:
            self.tok.popleft()
        d = self.clock.day_id(now)
        if d != self.day:
            self.day, self.day_req, self.day_tok = d, 0, 0
            self.remote = {}

    def _tok_window(self) -> int:
        return sum(t[1] for t in self.tok)

    def wait_time(self, now: float, est: int) -> float:
        """Seconds until this slot can take a request of ~est tokens (0 = usable now)."""
        if self.entry.dead or self.entry.disabled:
            return INF
        self._roll(now)
        L, w = self.limits, max(0.0, max(self.cooldown_until, self.entry.hold_until) - now)
        if L.concurrent and self.in_flight >= L.concurrent:
            w = max(w, 0.5)
        if L.rpm and len(self.req) >= L.rpm:
            w = max(w, self.req[0] + 60 - now)
        if L.tpm and self.tok and self._tok_window() + est > L.tpm:
            w = max(w, self.tok[0][0] + 60 - now)
        if L.rpd and self.day_req >= L.rpd:
            w = max(w, self.clock.next_reset(now) - now)
        if L.tpd and self.day_tok + est > L.tpd and self.day_tok > 0:
            w = max(w, self.clock.next_reset(now) - now)
        return max(w, self.parent.wait_time(now, est)) if self.parent else w

    def headroom(self, now: float) -> float:
        """0..1: the smallest fraction remaining across all configured limits."""
        self._roll(now)
        L, fr = self.limits, [1.0]
        if self.parent:
            fr.append(self.parent.headroom(now))
        if L.rpm:
            fr.append(1 - len(self.req) / L.rpm)
        if L.rpd:
            fr.append(1 - self.day_req / L.rpd)
        if L.tpm:
            fr.append(1 - self._tok_window() / L.tpm)
        if L.tpd:
            fr.append(1 - self.day_tok / L.tpd)
        if L.concurrent:
            fr.append(1 - self.in_flight / L.concurrent)
        return max(0.0, min(fr))

    def reserve(self, now: float, est: int) -> list:
        ticket = [now, est]
        self.req.append(now)
        self.tok.append(ticket)
        self.day_req += 1
        self.day_tok += est
        self.total_req += 1
        self.in_flight += 1
        self.last_used = now
        if self.parent:
            ticket.append(self.parent.reserve(now, est))      # the shared allowance's own ticket
        return ticket

    def release(self, ticket: list, actual: int | None) -> None:
        self.in_flight = max(0, self.in_flight - 1)
        if actual is not None:
            self.day_tok += actual - ticket[1]
            ticket[1] = actual
            self.total_tok += actual
        if self.parent and len(ticket) > 2:
            self.parent.release(ticket[2], actual)

    def cool(self, seconds: float, msg: str, now: float | None = None, shared: bool = False) -> None:
        """shared=True: the provider said the allowance is used up for the whole key (not just this model), so every
        model of the key waits too."""
        now = now or time.time()
        self.cooldown_until = max(self.cooldown_until, now + max(seconds, 1.0))
        self.last_error = msg[:200]
        if shared and self.parent:
            self.parent.cool(seconds, msg, now)

    def apply_headers(self, h: dict, now: float) -> None:
        """Learn real remaining quota from x-ratelimit-* headers (Groq and others send them)."""
        def as_int(v):
            try:
                return int(float(v))
            except (TypeError, ValueError):
                return None
        rr = as_int(h.get("x-ratelimit-remaining-requests"))
        rt = as_int(h.get("x-ratelimit-remaining-tokens"))
        if rr is not None:
            self.remote["remaining_requests"] = rr
        if rt is not None:
            self.remote["remaining_tokens"] = rt
        if rr == 0:
            self.cool(parse_duration(h.get("x-ratelimit-reset-requests")) or 60, "requests exhausted (header)", now)
        if rt == 0:
            self.cool(parse_duration(h.get("x-ratelimit-reset-tokens")) or 30, "tokens exhausted (header)", now)

    # -- display -----------------------------------------------------------
    def snapshot(self, now: float, off: bool = False, paused: float = 0.0) -> dict:
        """off=True: the whole provider is disabled; paused=seconds: the router paused this model (wrong id, ...).
        The manager knows both, the slot doesn't."""
        self._roll(now)
        L = self.limits
        wait = self.wait_time(now, 0)
        full = bool(L.concurrent and self.in_flight >= L.concurrent)
        if self.entry.dead:
            state = "dead"
        elif self.entry.disabled or off:
            state = "off"
        elif paused > 0:
            state = "paused"
        elif max(self.cooldown_until, self.entry.hold_until) > now:
            state = "cooling"
        elif wait > 0 and not (full and wait <= 0.5):       # (0.5 is wait_time's answer for "all concurrent slots in use")
            state = "limited"
        elif full:
            state = "busy"
        else:
            state = "ok"
        shown_wait = paused if state == "paused" else (0.0 if state in ("ok", "busy", "dead", "off") or wait == INF else wait)
        # When the provider counts all of a key's models together (NVIDIA, OpenRouter), the figure that matters is the
        # shared one: showing only this model's own (empty) limit would hide the allowance that actually runs out.
        par = self.parent
        if par is not None:
            par._roll(now)
        shared = False

        def show(own_used: int, own_cap, par_used: int, par_cap):
            nonlocal shared
            if par is None or not par_cap:
                return own_used, own_cap
            if not own_cap or par_cap - par_used < own_cap - own_used:     # the tighter of the two is the one shown
                shared = True
                return par_used, par_cap
            return own_used, own_cap
        P = par.limits if par is not None else L
        rpm_used, rpm = show(len(self.req), L.rpm, len(par.req) if par else 0, P.rpm)
        rpd_used, rpd = show(self.day_req, L.rpd, par.day_req if par else 0, P.rpd)
        tpm_used, tpm = show(self._tok_window(), L.tpm, par._tok_window() if par else 0, P.tpm)
        tpd_used, tpd = show(self.day_tok, L.tpd, par.day_tok if par else 0, P.tpd)
        return {"provider": self.provider, "key": self.entry.label, "model": self.model, "state": state,
                "rpm_used": rpm_used, "rpm": rpm, "rpd_used": rpd_used, "rpd": rpd,
                "tpm_used": tpm_used, "tpm": tpm, "tpd_used": tpd_used, "tpd": tpd, "shared": shared,
                "in_flight": self.in_flight, "concurrent": L.concurrent,
                "wait": shown_wait,
                "last_error": self.last_error, "total_req": self.total_req, "total_tok": self.total_tok,
                "remote": dict(self.remote)}


# What can be wrong with a provider as a whole - one list, read by the router's error messages, the Settings page
# and the slash commands, so they always agree.
def describe_state(provider: str, state: str) -> str:
    return {"off": f"{provider} is disabled (Settings > API keys, or /enable {provider})",
            "nokeys": f"{provider} has no API key",
            "disabled": f"every {provider} key is disabled (Settings > API keys, or /enable {provider})",
            "dead": f"every enabled {provider} key was rejected by the provider (replace it, or revive it in Settings)",
            }.get(state, f"{provider} is ready")


STATE_SHORT = {"off": "disabled - enable it under API keys", "nokeys": "no key yet - add one under API keys",
               "disabled": "all its keys are disabled", "dead": "every key was rejected by the provider"}


class QuotaManager:
    """Owns all keys and slots; picks the best (provider, key, model) for each request."""

    def __init__(self, provider_cfgs: dict[str, dict]):
        self.lock = threading.RLock()
        self.cfgs = provider_cfgs
        self.keys = {p: [KeyEntry(k) for k in dict.fromkeys(c["keys"])] for p, c in provider_cfgs.items()}
        self.clocks = {p: DayClock(c.get("reset_tz", "UTC")) for p, c in provider_cfgs.items()}
        self.slots: dict[tuple, Slot] = {}
        self.shared: dict[tuple, Slot] = {}          # (provider, key) -> the allowance all that key's models share
        self.paused: dict[tuple, float] = {}         # (provider, model) -> until: the router paused a model that errors out
        self.pause_why: dict[tuple, str] = {}
        self.events: deque = deque(maxlen=300)
        self.listeners: list = []
        self.off_providers: set[str] = set()  # providers you disabled (Settings / /disable)
        self.order: dict[tuple, int] = {}   # (provider, model) -> position in your chain (for display order)
        self.key_order = "balance"          # "balance": most headroom first | "ordered": first key in your list

    # -- events ------------------------------------------------------------
    def emit(self, kind: str, text: str) -> None:
        ev = (time.time(), kind, text)
        self.events.append(ev)
        for fn in list(self.listeners):
            try:
                fn(kind, text)
            except Exception:
                pass

    # -- slots -------------------------------------------------------------
    def limits_for(self, provider: str, model: str) -> Limits:
        lim = self.cfgs[provider].get("limits", {})
        base = Limits.from_dict(lim.get("default"))
        return base.overlay(Limits.from_dict(lim.get("per_model", {}).get(model)))

    def shared_slot(self, provider: str, entry: KeyEntry) -> Slot | None:
        """The allowance every model of this key shares ("shared_limits" in the provider's config), if it has one."""
        lim = Limits.from_dict(self.cfgs[provider].get("shared_limits"))
        if lim == Limits():
            return None
        k = (provider, entry.key)
        if k not in self.shared:
            self.shared[k] = Slot(provider, entry, "*", lim, self.clocks[provider])
        return self.shared[k]

    def slot(self, provider: str, entry: KeyEntry, model: str) -> Slot:
        k = (provider, entry.key, model)
        if k not in self.slots:
            self.slots[k] = Slot(provider, entry, model, self.limits_for(provider, model), self.clocks[provider],
                                 self.shared_slot(provider, entry))
        return self.slots[k]

    def set_keys(self, provider: str, keys: list[str]) -> None:
        """Replace a provider's key list (in the given order). Keys that stay keep their usage and state."""
        with self.lock:
            old = {e.key: e for e in self.keys.get(provider, [])}
            self.keys[provider] = [old.get(k) or KeyEntry(k) for k in dict.fromkeys(keys)]
            live = {e.key for e in self.keys[provider]}
            for sk in [k for k in self.slots if k[0] == provider and k[1] not in live]:
                del self.slots[sk]
            for sk in [k for k in self.shared if k[0] == provider and k[1] not in live]:
                del self.shared[sk]

    def release(self, slot: Slot, ticket: list, actual: int | None) -> None:
        """Reconcile a completed request while holding the same lock used by reservations."""
        with self.lock:
            slot.release(ticket, actual)

    def status(self, provider: str, model: str, est: int = 1) -> tuple[bool, float, float]:
        """(ready, headroom, wait) for one model: ready if some key can take a request right now; headroom is that
        key's free capacity (0..1, the best one if several); wait is the shortest delay otherwise (INF: never)."""
        now = time.time()
        with self.lock:
            left = self.paused.get((provider, model), 0) - now
            if provider in self.off_providers:
                return False, 0.0, INF
            if left > 0:
                return False, 0.0, left
            best, wait = None, INF
            for e in self.keys.get(provider, []):
                if e.dead or e.disabled:
                    continue
                s = self.slot(provider, e, model)
                w = s.wait_time(now, est)
                if w <= 0:
                    h = s.headroom(now)
                    best = h if best is None else max(best, h)
                else:
                    wait = min(wait, w)
            return (True, best, 0.0) if best is not None else (False, 0.0, wait)

    def prime(self, chain: list[tuple[str, str]]) -> None:
        """Create slots up front so monitors show every key x model at zero usage."""
        with self.lock:
            self.order = {t: i for i, t in enumerate(chain)}
            for p, m in chain:
                for e in self.keys.get(p, []):
                    self.slot(p, e, m)

    # -- selection ---------------------------------------------------------
    def pick(self, chain, est: int, mode: str = "priority", exclude: set | None = None):
        """Returns (slot, ticket, wait). slot None => nothing usable now; wait = shortest delay
        (INF if every key is dead)."""
        now = time.time()
        exclude = exclude or set()
        min_wait = INF
        best = None
        with self.lock:
            for idx, (p, m) in enumerate(chain):
                if (p, m) in exclude or self.paused.get((p, m), 0) > now or p in self.off_providers:
                    continue
                cands = []
                for e in self.keys.get(p, []):
                    if e.dead or e.disabled:
                        continue
                    s = self.slot(p, e, m)
                    w = s.wait_time(now, est)
                    if w <= 0:
                        cands.append(s)
                    else:
                        min_wait = min(min_wait, w)
                if not cands:
                    continue
                s = cands[0] if self.key_order == "ordered" else max(cands, key=lambda c: (c.headroom(now), -c.last_used))
                if mode == "priority":
                    return s, s.reserve(now, est), 0.0
                cand = (s.headroom(now), -idx, s)
                if best is None or cand[:2] > best[:2]:
                    best = cand
            if best:
                s = best[2]
                return s, s.reserve(now, est), 0.0
        return None, None, min_wait

    # -- failure handling ----------------------------------------------------
    def kill_key(self, provider: str, entry: KeyEntry, msg: str) -> None:
        with self.lock:
            entry.dead, entry.last_error = True, msg[:200]
        self.emit("key", f"{provider} key {entry.label} rejected - disabled on all models")

    def hold_key(self, provider: str, entry: KeyEntry, seconds: float, why: str) -> None:
        """Leave a key alone on EVERY model for a while (it needs credits, ...). Unlike a dead key it comes back by itself."""
        with self.lock:
            entry.hold_until, entry.last_error = time.time() + seconds, why[:200]
            for s in self.slots.values():
                if s.provider == provider and s.entry is entry:
                    s.last_error = why[:200]

    def pause_model(self, provider: str, model: str, seconds: float, why: str) -> None:
        with self.lock:
            self.paused[(provider, model)] = time.time() + seconds
            self.pause_why[(provider, model)] = why[:100]
        self.emit("model", f"{provider}/{model} paused for {fmt_wait(seconds)}: {why[:100]}")

    def revive(self, provider: str, label: str | None = None, key: str | None = None) -> int:
        """Re-enable keys that were marked dead (e.g. after you fixed or replaced them): all of the provider's, or
        only the one with this masked label (monitors) / this exact key (Settings)."""
        n = 0
        with self.lock:
            now = time.time()
            for e in self.keys.get(provider, []):
                if (e.dead or e.hold_until > now) and (label is None or e.label == label) and (key is None or e.key == key):
                    e.dead, e.hold_until, e.last_error = False, 0.0, ""
                    n += 1
        if n:
            self.emit("key", f"{provider}: revived {n} key(s)")
        return n

    def snapshot(self) -> list[dict]:
        now = time.time()
        with self.lock:
            def pos(s):
                keys = [e.key for e in self.keys.get(s.provider, [])]
                return (self.order.get((s.provider, s.model), 10 ** 6),
                        keys.index(s.entry.key) if s.entry.key in keys else 10 ** 6)
            return [s.snapshot(now, s.provider in self.off_providers, max(0.0, self.paused.get((s.provider, s.model), 0) - now))
                    for s in sorted(self.slots.values(), key=pos)]

    def provider_state(self, provider: str) -> str:
        """'off' (you disabled it) | 'nokeys' | 'disabled' (every key switched off) | 'dead' (every enabled key was
        rejected) | 'ok'. The one place that decides it."""
        with self.lock:
            ks = self.keys.get(provider, [])
            if provider in self.off_providers:
                return "off"
            if not ks:
                return "nokeys"
            if all(e.disabled for e in ks):
                return "disabled"
            if all(e.dead or e.disabled for e in ks):
                return "dead"
            return "ok"

    def explain(self, chain) -> list[str]:
        """Why nothing in `chain` can be used right now (shown when every key/provider is unusable)."""
        out: list[str] = []
        now = time.time()
        with self.lock:
            for p in dict.fromkeys(p for p, _ in chain):
                state = self.provider_state(p)
                if state != "ok":
                    out.append(describe_state(p, state))
            for p, m in chain:
                left = self.paused.get((p, m), 0) - now
                if left > 0:
                    out.append(f"{p}/{m} is paused for {fmt_wait(left)} ({self.pause_why.get((p, m), 'it kept failing')})")
        return out
# Updated 2026-10-28
