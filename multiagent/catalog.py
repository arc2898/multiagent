"""What a model's name tells us: roughly how big and strong it is, whether it is built for code or for thinking, and
which thinking levels its family accepts. The local model picker and the Gemini dispatcher both use this to choose
between models. It is a hint, never a promise: when a provider answers differently the router believes the provider.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .choices import BASE_EFFORTS


@dataclass(frozen=True)
class Profile:
    size: float      # billions of parameters in total (0 = the name doesn't say)
    tier: int        # 1 small / fast, 2 mid, 3 large / strong
    code: bool       # built for programming
    think: bool      # a reasoning ("thinking") model


# 70b, 27B, 1t ... but not the active-parameter part of a mixture-of-experts name ("a22b") or "e4b"
_SIZE = re.compile(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*([bt])(?![a-z])", re.I)
_BIG = re.compile(r"ultra|(?<![a-z])max\b|large|(?<![a-z])pro(?![a-z])|opus|maverick|405b|giant", re.I)
_SMALL = re.compile(r"(?<![a-z])(?:lite|nano|tiny|small|bolt|lightning|mini|haiku|instant)(?![a-z])|\be[24]b\b|\bxs\b",
                    re.I)             # whole words only: "gemini" is not "mini", "minimax" is not "max"
_MID = re.compile(r"flash|sonnet|medium", re.I)
_CODE = re.compile(r"coder|codestral|devstral|starcoder|codex|(?<![a-z])code(?![a-z])|laguna|swe-", re.I)
_THINK = re.compile(r"(?<![a-z0-9])r1(?![a-z0-9])|reason|think|gpt-oss|magistral|qwq|kimi|glm-[3-9]|deepseek|gemini-[2-9]|qwen3|nemotron|"
                    r"(?<![a-z])o[134](?![a-z0-9.])|inkling|big-pickle", re.I)

# Families whose reasoning_effort we know. () = known to have no levels; a family that is not listed is unknown.
_EFFORTS = (
    (re.compile(r"gpt-oss", re.I), BASE_EFFORTS),
    (re.compile(r"gemini-[2-9]", re.I), BASE_EFFORTS),
    (re.compile(r"gemma|llama|phi-|starcoder|ministral|pixtral|codestral|mistral-(?:small|medium|large|nemo)|qwen3|"
                r"qwen-3|deepseek", re.I), ()),
)


def profile(model: str) -> Profile:
    name = model.rsplit("/", 1)[-1]
    size = 0.0
    for num, unit in _SIZE.findall(name):
        size = max(size, float(num) * (1000 if unit.lower() == "t" else 1))
    if _SMALL.search(name):
        tier = 1
    elif _BIG.search(name):
        tier = 3
    elif _MID.search(name):
        tier = 2
    elif size:
        tier = 1 if size < 15 else 2 if size < 70 else 3
    else:
        tier = 2
    return Profile(size, tier, bool(_CODE.search(name)), bool(_THINK.search(name)))


def efforts_of(model: str):
    """The thinking levels the model's family is known to accept (a tuple, possibly empty), or None if unknown."""
    for rx, levels in _EFFORTS:
        if rx.search(model):
            return levels
    return None


TIER_WORD = {1: "small/fast", 2: "mid", 3: "large/strong"}


def traits(model: str, vision: bool = False) -> str:
    p = profile(model)
    bits = [TIER_WORD[p.tier]] + (["thinking"] if p.think else []) + (["code"] if p.code else []) \
        + (["vision"] if vision else [])
    return ", ".join(bits)
# Updated 2026-10-28
