"""Rich renderers for the quota snapshot (TUI tables, plain-mode /limits, and row builders for DataTables)."""
from __future__ import annotations

from rich.table import Table
from rich.text import Text

from .quota import fmt_wait
from .themes import DEFAULT_THEME, paint

# The words and colours for every state, once. The terminal tables and the web dashboard both read these.
STATE_STYLE = {"ok": "green", "busy": "cyan", "limited": "yellow", "cooling": "yellow", "paused": "yellow", "dead": "red",
               "off": "grey50"}
STATE_LABEL = {"off": "disabled"}          # what the person sees for a key / provider they switched off
TONE = {"ok": "ok", "busy": "ok", "limited": "warn", "cooling": "warn", "paused": "warn", "dead": "bad", "off": "dim"}
TONE_STYLE = {"ok": "green", "warn": "yellow", "bad": "red", "dim": "grey50"}
# how a saved key is described in Settings and /providers: status -> (word, colour)
KEY_STATUS = {"ready": ("ready", "green"), "dead": ("dead", "red"), "disabled": ("disabled", "yellow"),
              "off": ("provider off", "grey50")}
# What a provider's own documentation promises for API use today (the "plan" of its entry): word and tone
PLAN_LABEL = {"free": ("free", "ok"), "trial": ("free trial", "warn"), "credits": ("needs credits", "warn"),
              "app": ("app only", "bad")}
SEP = "\x1f"


def plan_text(defn: dict) -> str:
    """'[free] Google AI Studio free tier ...' - what a provider offers, in one line (/providers, Settings, dashboard)."""
    word = PLAN_LABEL.get(defn.get("plan"), ("", ""))[0]
    return " ".join(x for x in (f"[{word}]" if word else "", defn.get("note") or "") if x)


def compact(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return str(n)


def bar(used, cap, width=3, theme: str = DEFAULT_THEME) -> Text:
    if not cap:
        return Text(compact(used) if used else "-", style="dim")
    frac = min(1.0, used / cap)
    n = round(frac * width)
    color = "green" if frac < 0.6 else ("yellow" if frac < 0.9 else "red")
    t = Text("█" * n, style=paint(theme, color))
    t.append("░" * (width - n), style=paint(theme, "grey37"))
    t.append(f" {compact(used)}/{compact(cap)}", style=paint(theme, "white"))
    return t


def shorten(name: str, n: int = 28) -> str:
    """provider/very/long/model-name -> provider/…ong/model-name (keeps the provider and the model's tail)."""
    if len(name) <= n:
        return name
    prov, _, m = name.partition("/")
    keep = n - len(prov) - 2
    return f"{prov}/…{m[-keep:]}" if keep > 4 else name[: n - 1] + "…"


def slot_label(s: dict) -> str:
    """'ok', 'disabled', 'cooling 12s' ... for one key on one model."""
    return STATE_LABEL.get(s["state"], s["state"]) + (f" {fmt_wait(s['wait'])}" if s["wait"] else "")


def with_labels(snap: list[dict]) -> list[dict]:
    """Slots as the web dashboard gets them: the very words and colours the terminal shows."""
    return [dict(s, label=slot_label(s), tone=TONE[s["state"]]) for s in snap]


def group_state(r: dict) -> tuple[str, str]:
    """(text, tone) for one model, summed over its keys."""
    if r["off"] == r["keys"]:
        return "disabled", "dim"
    if r["dead"] + r["off"] == r["keys"]:
        return ("all dead" if not r["off"] else "no key usable"), "bad"
    if r["ready"]:
        return f"{r['ready']}/{r['keys'] - r['off']} ok" + (f" ·{r['in_flight']}" if r["in_flight"] else ""), "ok"
    return ("paused " if r["paused"] else "wait ") + fmt_wait(r["next"]), "warn"


def group_rows(snap: list[dict]) -> list[dict]:
    groups: dict = {}
    for s in snap:
        groups.setdefault((s["provider"], s["model"]), []).append(s)
    rows = []
    for (p, m), ss in groups.items():
        def tot(f):
            return sum(x[f] or 0 for x in ss)

        def caps(f):
            return tot(f) if any(x[f] for x in ss) else None
        alive = [x for x in ss if x["state"] not in ("dead", "off")]
        ready = [x for x in ss if x["state"] in ("ok", "busy")]
        waits = [x["wait"] for x in alive if x["state"] in ("cooling", "limited", "paused")]
        row = {"provider": p, "model": m, "keys": len(ss), "ready": len(ready),
               "dead": sum(1 for x in ss if x["state"] == "dead"),
               "off": sum(1 for x in ss if x["state"] == "off"),
               "paused": sum(1 for x in ss if x["state"] == "paused"),
               "rpm_used": tot("rpm_used"), "rpm": caps("rpm"), "rpd_used": tot("rpd_used"), "rpd": caps("rpd"),
               "tpm_used": tot("tpm_used"), "tpm": caps("tpm"), "in_flight": tot("in_flight"),
               "next": min(waits) if waits and not ready else 0, "total_req": tot("total_req"),
               "total_tok": tot("total_tok")}
        row["usable"] = row["keys"] - row["dead"] - row["off"]
        row["label"], row["tone"] = group_state(row)
        rows.append(row)
    return rows


def _group_state(r: dict, theme: str = DEFAULT_THEME) -> Text:
    text, tone = group_state(r)
    return Text(text, style=paint(theme, TONE_STYLE[tone]))


def quota_rows(snap: list[dict], pinned: str | None = None, theme: str = DEFAULT_THEME) -> list[tuple[str, list]]:
    """[(row_key, cells)] grouped per provider/model (one line per model, summed across its keys)."""
    out = []
    for r in group_rows(snap):
        name = f"{r['provider']}/{r['model']}"
        label = Text(("▶ " if name == pinned else "") + shorten(name, 24),
                     style=paint(theme, "bold cyan") if name == pinned else "")
        out.append((name, [label, _group_state(r, theme), bar(r["rpm_used"], r["rpm"], theme=theme),
                           bar(r["rpd_used"], r["rpd"], theme=theme), bar(r["tpm_used"], r["tpm"], theme=theme)]))
    return out


def key_rows(snap: list[dict], theme: str = DEFAULT_THEME) -> list[tuple[str, list]]:
    order = {"ok": 0, "busy": 1, "limited": 2, "cooling": 3, "paused": 4, "dead": 5, "off": 6}
    where = {t: i for i, t in enumerate(dict.fromkeys((x["provider"], x["model"]) for x in snap))}    # listing order
    out, seen = [], {}
    # usable keys first within a model; ties keep the order you arranged the keys in (the sort is stable)
    for s in sorted(snap, key=lambda x: (where[(x["provider"], x["model"])], order[x["state"]])):
        state = Text(slot_label(s), style=paint(theme, STATE_STYLE[s["state"]]))
        rid = f"{s['provider']}{SEP}{s['model']}{SEP}{s['key']}"
        seen[rid] = seen.get(rid, 0) + 1
        if seen[rid] > 1:                      # two keys that look the same once masked must still be two rows
            rid += f"{SEP}{seen[rid]}"
        out.append((rid, [shorten(f"{s['provider']}/{s['model']}", 26), s["key"], state,
                          bar(s["rpm_used"], s["rpm"], theme=theme), bar(s["rpd_used"], s["rpd"], theme=theme),
                          bar(s["tpm_used"], s["tpm"], theme=theme)]))
    return out


# (label, width) - widths keep the important columns visible in a narrow side panel
QUOTA_COLS = (("model", 26), ("state", 11), ("RPM", 9), ("RPD", 11), ("TPM", 12))
KEY_COLS = (("model", 26), ("key", 12), ("state", 11), ("RPM", 9), ("RPD", 11), ("TPM", 12))


def quota_table(snap: list[dict], pinned: str | None = None, detail: bool = False) -> Table:
    t = Table(box=None, pad_edge=False, expand=True, show_header=True, header_style="bold")
    cols, rows = (KEY_COLS, key_rows(snap)) if detail else (QUOTA_COLS, quota_rows(snap, pinned))
    for label, _w in cols:
        t.add_column(label, no_wrap=True, overflow="ellipsis")
    for _, cells in rows:
        t.add_row(*cells)
    return t
# Updated 2026-10-28
