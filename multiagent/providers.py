"""Provider adapters. Internal message format (provider-neutral):

  {"role": "system", "content": str}
  {"role": "user", "content": str | [parts]}            parts: see messages.py (text / image)
  {"role": "assistant", "content": str, "tool_calls": [{"id","name","arguments":dict}]}
  {"role": "tool", "tool_call_id": str, "name": str, "content": str}

complete() returns {"content", "tool_calls", "usage", "headers"} (headers lower-cased).
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from .choices import EFFORTS
from .messages import parts, text_of


class ProviderError(Exception):
    def __init__(self, message: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _retry_from_body(text: str) -> float | None:
    """Gemini: "retryDelay": "34s".  Others: "Please retry in 12.5s" / "try again in 1m3s"."""
    m = re.search(r'"retryDelay"\s*:\s*"([\d.]+)s"', text) or re.search(r"retry (?:in|after) ([\d.]+)\s*s", text, re.I)
    return float(m.group(1)) if m else None


def _retry_after(value, now: float | None = None) -> float | None:
    """Parse Retry-After as seconds or an HTTP date (RFC 7231)."""
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        target = parsedate_to_datetime(str(value))
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        current = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
        return max(0.0, (target.astimezone(timezone.utc) - current).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _raise_for(resp: requests.Response, hdrs: dict) -> None:
    if resp.status_code < 400:
        return
    ra = _retry_after(hdrs.get("retry-after"))
    if ra is None:
        ra = _retry_from_body(resp.text)
    raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:600]}", status=resp.status_code, retry_after=ra)


def _set_path(payload: dict, path: str, value) -> None:
    """_set_path(p, "reasoning.effort", "high") -> p["reasoning"]["effort"] = "high"."""
    *parents, last = path.split(".")
    node = payload
    for name in parents:
        node = node.setdefault(name, {})
    node[last] = value


def _price_is_zero(v) -> bool | None:
    try:
        return float(v) == 0
    except (TypeError, ValueError):
        return None


def parse_model_info(item: dict) -> dict:
    """One entry of a provider's /models list -> {id, free, tools, efforts, ctx}. Providers differ in what they
    tell us, so every field but id may be None (unknown). Gemini prefixes its ids with "models/"; we don't."""
    mid = str(item["id"])
    mid = mid[len("models/"):] if mid.startswith("models/") else mid
    free = None
    pricing = item.get("pricing")                       # OpenRouter: {"prompt": "0", "completion": "0", ...}
    if isinstance(pricing, dict):
        a, b = _price_is_zero(pricing.get("prompt")), _price_is_zero(pricing.get("completion"))
        if a is not None and b is not None:
            free = a and b
    if free is None and mid.endswith(":free"):
        free = True
    sp = item.get("supported_parameters")
    tools = ("tools" in sp) if isinstance(sp, list) else None
    reasoning = item.get("reasoning")                   # OpenRouter: {"supported_efforts": ["high", "medium", ...]}
    seen = reasoning.get("supported_efforts") if isinstance(reasoning, dict) else None
    efforts = [e for e in EFFORTS if isinstance(seen, list) and e in seen] or None
    ctx = item.get("context_length")
    return {"id": mid, "free": free, "tools": tools, "efforts": efforts,
            "ctx": ctx if isinstance(ctx, int) else None}


def network_message(e: Exception, url: str) -> str:
    """One plain sentence for a request that never got an answer. What `requests` says is several lines of
    connection-pool internals that bury the one thing a person needs: which host, and why."""
    host = urlsplit(url).hostname or url
    if isinstance(e, requests.exceptions.Timeout):
        return f"network error: {host} did not answer in time"
    if isinstance(e, requests.exceptions.SSLError):
        return f"network error: no secure connection to {host} (a proxy or antivirus that replaces certificates?)"
    if isinstance(e, requests.exceptions.ProxyError):
        return f"network error: the proxy would not connect to {host}"
    if isinstance(e, requests.exceptions.ConnectionError):
        return f"network error: can't reach {host} - no internet, a proxy or a firewall?"
    return f"network error: {e}"


def _post(url: str, headers: dict, payload: dict, timeout: float, session=None):
    try:
        client = session or requests
        resp = client.post(url, headers=headers, json=payload, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(network_message(e, url), status=None) from e
    hdrs = {k.lower(): v for k, v in resp.headers.items()}
    _raise_for(resp, hdrs)
    try:
        return resp.json(), hdrs
    except ValueError as e:
        raise ProviderError(f"invalid JSON from provider: {resp.text[:200]}") from e


class Provider:
    def __init__(self, name: str, base_url: str, timeout: float = 120, extra_headers: dict | None = None,
                 effort_param: str | None = "reasoning_effort", image_format: str = "openai",
                 send_tool_name: bool | None = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.extra_headers = extra_headers or {}
        self.effort_param = effort_param
        self.image_format = image_format          # "openai" | "nim_inline"
        # Gemini's OpenAI endpoint wants a name on tool results; strict servers may reject the extra field.
        self.send_tool_name = ("generativelanguage.googleapis.com" in self.base_url) if send_tool_name is None \
            else send_tool_name
        # requests.Session is not safe to share across threads. A small pool per worker keeps
        # keep-alive connections reusable without introducing cross-thread mutable state.
        self._local = threading.local()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=0)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            self._local.session = session
        return session

    def complete(self, api_key, model, messages, tools, max_tokens=4096, effort=None, extra=None) -> dict:
        raise NotImplementedError

    def list_models(self, api_key: str) -> list[dict]:
        """The models the provider offers right now, as parse_model_info() dicts. [] if it can't say."""
        return []

    def raw_post(self, api_key: str, url: str, payload: dict) -> tuple[dict, dict]:
        """Generic authenticated JSON POST (used for configurable media endpoints, e.g. NVIDIA genai)."""
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                   "Accept": "application/json", **self.extra_headers}
        return _post(url, headers, payload, self.timeout, self._session())

    def transcribe(self, api_key, model, audio: bytes, language: str | None = None) -> str:
        raise ProviderError(f"provider '{self.name}' does not support transcription", status=400)


class OpenAICompatProvider(Provider):
    """Gemini (OpenAI endpoint), NVIDIA NIM, Groq, Cerebras, OpenRouter, Hugging Face, Mistral, OpenCode, and any
    OpenAI-style server (vLLM, LM Studio, ...) - anything speaking /chat/completions."""

    def _convert(self, messages: list[dict]) -> list[dict]:
        out = []
        for m in messages:
            r = m["role"]
            if r == "assistant" and m.get("tool_calls"):
                out.append({"role": "assistant", "content": m.get("content") or None,
                            "tool_calls": [{"id": tc["id"], "type": "function",
                                            "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}
                                           for tc in m["tool_calls"]]})
            elif r == "tool":
                msg = {"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]}
                if self.send_tool_name and m.get("name"):
                    msg["name"] = m["name"]
                out.append(msg)
            elif r == "user" and not isinstance(m["content"], str):
                out.append({"role": "user", "content": self._user_parts(m["content"])})
            else:
                out.append({"role": r, "content": m["content"]})
        return out

    def _user_parts(self, content):
        if self.image_format == "nim_inline":      # NVIDIA VLMs that want <img src="data:..."> inside the text
            txt = text_of(content)
            imgs = "".join(f'<img src="data:{p["mime"]};base64,{p["data"]}" />'
                           for p in parts(content) if p["type"] == "image")
            return f"{txt}\n{imgs}".strip()
        out = []
        for p in parts(content):
            if p["type"] == "text":
                out.append({"type": "text", "text": p["text"]})
            elif p["type"] == "image":
                out.append({"type": "image_url", "image_url": {"url": f"data:{p['mime']};base64,{p['data']}"}})
        return out

    def complete(self, api_key, model, messages, tools, max_tokens=4096, effort=None, extra=None):
        payload = {"model": model, "messages": self._convert(messages), "max_tokens": max_tokens}
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
        if effort and self.effort_param:
            _set_path(payload, self.effort_param, effort)       # "reasoning_effort", or "reasoning.effort" (OpenRouter)
        if extra:
            payload.update(extra)
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **self.extra_headers}
        data, hdrs = _post(f"{self.base_url}/chat/completions", headers, payload, self.timeout, self._session())
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(f"unexpected response shape: {str(data)[:300]}") from e
        calls = []
        for tc in msg.get("tool_calls") or []:
            raw = tc["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                args = {"_raw": raw}
            calls.append({"id": tc.get("id") or f"call_{len(calls)}", "name": tc["function"]["name"], "arguments": args})
        return {"content": msg.get("content") or "", "tool_calls": calls,
                "usage": data.get("usage") or {}, "headers": hdrs}

    def list_models(self, api_key: str) -> list[dict]:
        headers = {"Authorization": f"Bearer {api_key}", **self.extra_headers}
        try:
            resp = self._session().get(f"{self.base_url}/models", headers=headers, timeout=min(self.timeout, 25))
        except requests.RequestException as e:
            raise ProviderError(network_message(e, self.base_url)) from e
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        _raise_for(resp, hdrs)
        try:
            data = resp.json()
        except ValueError as e:
            raise ProviderError(f"invalid JSON from the model list: {resp.text[:120]}") from e
        items = data.get("data") if isinstance(data, dict) else data          # OpenAI: {"data": [...]}
        out = []
        for it in items if isinstance(items, list) else []:
            it = {"id": it} if isinstance(it, str) else it
            if isinstance(it, dict) and isinstance(it.get("id"), str) and it["id"]:
                out.append(parse_model_info(it))
        return out

    def transcribe(self, api_key, model, audio: bytes, language: str | None = None) -> str:
        """OpenAI-style /audio/transcriptions (Groq whisper, OpenAI, local whisper servers)."""
        form = {"model": model, "response_format": "json"}
        if language:
            form["language"] = language
        headers = {"Authorization": f"Bearer {api_key}", **self.extra_headers}
        try:
            resp = self._session().post(f"{self.base_url}/audio/transcriptions", headers=headers, data=form,
                                        files={"file": ("audio.wav", audio, "audio/wav")}, timeout=self.timeout)
        except requests.RequestException as e:
            raise ProviderError(network_message(e, self.base_url)) from e
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        _raise_for(resp, hdrs)
        try:
            return (resp.json().get("text") or "").strip()
        except ValueError as e:
            raise ProviderError(f"invalid JSON from transcription: {resp.text[:200]}") from e


class AnthropicProvider(Provider):
    VERSION = "2023-06-01"

    @staticmethod
    def _convert(messages: list[dict]) -> tuple[str, list[dict]]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        out: list[dict] = []

        def add(role, blocks):
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        for m in messages:
            r = m["role"]
            if r == "user":
                blocks = []
                for p in parts(m["content"]):
                    if p["type"] == "text":
                        blocks.append({"type": "text", "text": p["text"]})
                    elif p["type"] == "image":
                        blocks.append({"type": "image", "source": {"type": "base64", "media_type": p["mime"],
                                                                   "data": p["data"]}})
                if blocks:
                    add("user", blocks)
            elif r == "assistant":
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]})
                if blocks:
                    add("assistant", blocks)
            elif r == "tool":
                add("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}])
        return system, out

    def complete(self, api_key, model, messages, tools, max_tokens=4096, effort=None, extra=None):
        system, msgs = self._convert(messages)
        payload = {"model": model, "messages": msgs, "max_tokens": max_tokens}
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                                for t in tools]
        if extra:
            payload.update(extra)
        headers = {"x-api-key": api_key, "anthropic-version": self.VERSION, "content-type": "application/json",
                   **self.extra_headers}
        data, hdrs = _post(f"{self.base_url}/v1/messages", headers, payload, self.timeout, self._session())
        text, calls = [], []
        for b in data.get("content", []):
            if b.get("type") == "text":
                text.append(b["text"])
            elif b.get("type") == "tool_use":
                calls.append({"id": b["id"], "name": b["name"], "arguments": b.get("input") or {}})
        u = data.get("usage") or {}
        u["total_tokens"] = u.get("input_tokens", 0) + u.get("output_tokens", 0)
        return {"content": "".join(text), "tool_calls": calls, "usage": u, "headers": hdrs}


KINDS = {"openai": OpenAICompatProvider, "anthropic": AnthropicProvider}
DEFAULT_BASE_URLS = {"openai": "https://api.openai.com/v1", "anthropic": "https://api.anthropic.com"}


def build_provider(name: str, cfg: dict) -> Provider:
    kind = cfg.get("type", "openai")
    if kind not in KINDS:
        raise ValueError(f"provider '{name}': unknown type '{kind}' (use one of {list(KINDS)})")
    base = cfg.get("base_url") or DEFAULT_BASE_URLS.get(kind)
    if not base:
        raise ValueError(f"provider '{name}': base_url is required")
    return KINDS[kind](name, base, timeout=cfg.get("timeout", 120), extra_headers=cfg.get("headers"),
                       effort_param=cfg.get("effort_param", "reasoning_effort") or None,
                       image_format=cfg.get("image_format", "openai"), send_tool_name=cfg.get("send_tool_name"))
# Updated 2026-10-28
