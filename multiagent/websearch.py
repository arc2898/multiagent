"""web_search + fetch_url. No API key needed (DuckDuckGo HTML by default; SearXNG optional)."""
from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.parse
from html.parser import HTMLParser

import requests

from . import __version__

UA = f"Mozilla/5.0 (compatible; multiagent/{__version__}; +local coding agent)"
MAX_BYTES = 1_500_000
SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "template", "iframe", "nav", "footer"}
BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section", "article", "table"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self.skip:
            self.skip -= 1
        elif tag in BLOCK_TAGS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(page: str) -> str:
    p = _Text()
    try:
        p.feed(page)
    except Exception:
        pass
    text = "".join(p.out)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def ddg_parse(page: str) -> list[tuple[str, str, str]]:
    """-> [(title, url, snippet)] from html.duckduckgo.com result markup."""
    links = re.findall(r'(<a\b[^>]*class="[^"]*result__a[^"]*"[^>]*>)(.*?)</a>', page, re.S)
    snippets = re.findall(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>', page, re.S)
    out = []
    for i, (tag, title) in enumerate(links):
        m = re.search(r'href="([^"]+)"', tag)
        if not m:
            continue
        url = html.unescape(m.group(1))
        if url.startswith("//"):
            url = "https:" + url
        q = urllib.parse.urlparse(url)
        if "duckduckgo.com" in q.netloc and q.path.startswith("/l/"):
            real = urllib.parse.parse_qs(q.query).get("uddg")
            if real:
                url = real[0]
        if "duckduckgo.com/y.js" in url:            # ads
            continue
        out.append((_strip_tags(title), url, _strip_tags(snippets[i]) if i < len(snippets) else ""))
    return out


def web_search(query: str, n: int = 6, cfg: dict | None = None) -> str:
    cfg = cfg or {}
    n = max(1, min(int(n), 10))
    try:
        if cfg.get("engine") == "searxng":
            r = requests.get(cfg["url"].rstrip("/") + "/search", params={"q": query, "format": "json"},
                             headers={"User-Agent": UA}, timeout=20)
            r.raise_for_status()
            rows = [(x.get("title", ""), x.get("url", ""), x.get("content", "")) for x in r.json().get("results", [])]
        else:
            r = requests.post("https://html.duckduckgo.com/html/", data={"q": query},
                              headers={"User-Agent": UA}, timeout=20)
            r.raise_for_status()
            rows = ddg_parse(r.text)
    except Exception as e:
        return f"error: search failed: {e}"
    if not rows:
        return "no results (the search engine may be rate-limiting; try rephrasing or wait a bit)"
    return "\n\n".join(f"{i}. {t}\n   {u}\n   {s}" for i, (t, u, s) in enumerate(rows[:n], 1))


def is_private_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        # Fail closed: an address we cannot verify must not be fetched.
        return True
    if not infos:
        return True
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError, TypeError):
            return True
        if not ip.is_global:
            return True
    return False


def fetch_url(url: str, max_chars: int = 8000, start: int = 0, allow_private: bool = False) -> str:
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return "error: only http(s) URLs are supported"
    if not allow_private and is_private_host(u.hostname):
        return "error: refusing to fetch a private/local address (set search.allow_private to allow)"
    try:
        current_url = url
        r = None
        for redirect_count in range(6):
            current = urllib.parse.urlparse(current_url)
            if current.scheme not in ("http", "https") or not current.hostname:
                return "error: refusing redirect to an unsupported URL"
            if not allow_private and is_private_host(current.hostname):
                return "error: refusing redirect to a private/local address"
            r = requests.get(current_url,
                             headers={"User-Agent": UA, "Accept": "text/html,text/plain,application/json,*/*;q=0.5"},
                             timeout=20, stream=True, allow_redirects=False)
            if r.is_redirect or r.is_permanent_redirect:
                location = r.headers.get("Location")
                r.close()
                if not location:
                    return "error: redirect response did not include a location"
                if redirect_count == 5:
                    return "error: too many redirects"
                current_url = urllib.parse.urljoin(current_url, location)
                continue
            r.raise_for_status()
            break
        if r is None:
            return "error: fetch failed"
        raw = b""
        for chunk in r.iter_content(65536):
            raw += chunk
            if len(raw) > MAX_BYTES:
                break
    except Exception as e:
        return f"error: fetch failed: {e}"
    finally:
        if r is not None:
            r.close()
    ctype = r.headers.get("content-type", "").lower()
    if not any(t in ctype for t in ("html", "text", "json", "xml", "javascript")) and ctype:
        return f"error: unsupported content-type '{ctype}'"
    page = raw.decode(r.encoding or "utf-8", errors="replace")
    text = html_to_text(page) if "html" in ctype or page.lstrip()[:15].lower().startswith(("<!doctype", "<html")) else page
    total = len(text)
    chunk = text[start:start + max_chars]
    tail = f"\n...[{total - start - max_chars} more chars; call again with start={start + max_chars}]" \
        if total > start + max_chars else ""
    return f"{chunk}{tail}" if chunk else "(empty page)"
# Updated 2026-10-28
