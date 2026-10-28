"""The fixed choices MultiAgent offers. Slash commands, the Settings page, the top bar, the web dashboard and the
command-line options all read them from here, so one screen can never offer something another one refuses."""
from __future__ import annotations

# Thinking levels, weakest to strongest. A model takes the ones it supports: asking for more than it has gives it its
# highest (see clamp_effort), so "max" is always safe to choose.
EFFORTS = ("low", "medium", "high", "xhigh", "max")
BASE_EFFORTS = ("low", "medium", "high")  # what a plain OpenAI-style reasoning_effort accepts
EFFORT_AUTO = "auto"                      # the dispatcher (or the local rules) pick the level for each task
EFFORT_CHOICES = (EFFORT_AUTO, "off", *EFFORTS)   # everything the effort picker offers; "off" sends no level at all
MODES = ("code", "ask", "chat")           # modes you can switch between (/plan and /research run in their own modes)
MODE_HELP = {"code": "full tools: read, edit, run, web, screen", "ask": "read-only questions about the code",
             "chat": "plain conversation, no tools"}
KEY_ORDERS = ("balance", "ordered")       # how the keys of one provider are rotated
EFFORT_LABELS = {EFFORT_AUTO: "auto", "off": "off (none sent)", **{e: e for e in EFFORTS}}


def parse_effort(value) -> str | None:
    """auto | low | medium | high | xhigh | max -> itself; None, "", "off", "none" -> None (send no level at all).
    Anything else raises ValueError (message ready to show)."""
    text = ("" if value is None else str(value)).strip().lower()
    if text in ("", "off", "none"):
        return None
    if text == EFFORT_AUTO or text in EFFORTS:
        return text
    raise ValueError(f"effort must be {', '.join(EFFORT_CHOICES)}")


def effort_name(value: str | None) -> str:
    """How a stored effort reads on screen (None is 'off')."""
    return value or "off"


def describe_efforts(levels) -> str:
    """The thinking levels a model takes, as one short phrase: 'low..high', 'max', 'low, high' or 'no thinking levels'."""
    have = [e for e in EFFORTS if e in (levels or ())]
    if not have:
        return "no thinking levels"
    if len(have) == 1:
        return have[0]
    idx = [EFFORTS.index(e) for e in have]
    return f"{have[0]}..{have[-1]}" if idx == list(range(idx[0], idx[-1] + 1)) else ", ".join(have)


def clamp_effort(level: str | None, supported) -> str | None:
    """The level a model will actually get: `level` if it has it, else its highest level below that (its lowest, if
    even that is above what was asked). A model without thinking levels gets None, i.e. nothing is sent."""
    have = [e for e in EFFORTS if e in (supported or ())]
    if not have or level not in EFFORTS:
        return None
    if level in have:
        return level
    below = [e for e in have if EFFORTS.index(e) <= EFFORTS.index(level)]
    return below[-1] if below else have[0]


def resolve_effort(setting: str | None, suggested: str | None, supported) -> str | None:
    """What to send to one model. `setting` is what you chose (None = off, "auto", or a level); `suggested` is the
    level the dispatcher picked for this task (used only when the setting is "auto")."""
    if setting is None:
        return None
    level = suggested if setting == EFFORT_AUTO else setting
    return clamp_effort(level, supported) if level else None


def parse_mode(value) -> str:
    text = ("" if value is None else str(value)).strip().lower()
    if text in MODES:
        return text
    raise ValueError(f"mode must be {', '.join(MODES)}")


def parse_key_order(value) -> str:
    text = ("" if value is None else str(value)).strip().lower()
    if text in KEY_ORDERS:
        return text
    raise ValueError(f"key rotation must be {' or '.join(KEY_ORDERS)}")
# Updated 2026-10-28
