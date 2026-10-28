"""Provider-neutral message content helpers.

A message's `content` is either a plain string or a list of parts:
  {"type": "text",  "text": str}
  {"type": "image", "mime": "image/png", "data": <base64 str>}
"""
from __future__ import annotations

import json

IMAGE_TOKENS = 1500   # rough per-image cost used for quota estimates


def parts(content) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return content


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in parts(content) if p.get("type") == "text")


def n_images(content) -> int:
    if content is None or isinstance(content, str):
        return 0
    return sum(1 for p in content if p.get("type") == "image")


def has_images(messages) -> bool:
    return any(n_images(m.get("content")) for m in messages)


def estimate_tokens(messages, max_tokens: int) -> int:
    chars = imgs = 0
    for m in messages:
        c = m.get("content")
        chars += len(text_of(c))
        imgs += n_images(c)
        for tc in m.get("tool_calls") or []:
            chars += len(tc["name"]) + len(json.dumps(tc["arguments"]))
    return chars // 4 + imgs * IMAGE_TOKENS + max_tokens // 4


def strip_old_images(messages: list[dict], keep: int = 2) -> None:
    """Images are huge; keep only the most recent `keep` image-bearing messages."""
    idx = [i for i, m in enumerate(messages) if n_images(m.get("content"))]
    for i in idx[:-keep] if keep else idx:
        m = messages[i]
        t = text_of(m["content"])
        m["content"] = (t + "\n" if t else "") + "[earlier image omitted]"


def content_chars(content) -> int:
    return len(text_of(content))
# Updated 2026-10-28
