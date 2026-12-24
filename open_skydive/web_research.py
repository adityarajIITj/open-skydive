"""Live web search and safe documentation fetcher for zero-shot unfamiliar app control.

No API key required (uses DuckDuckGo HTML lite endpoint) and includes basic SSRF guards
blocking non-HTTP schemes, localhost, and private IP ranges.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

_USER_AGENT = "open-skydive-v2/0.2"
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")
_DDG_LINK_RE = re.compile(
    r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_DDG_SNIP_RE = re.compile(
    r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)

FetchFn = Callable[[str, float], str]


@dataclass(frozen=True, slots=True)
class SearchResult:
    title: str
    url: str
    snippet: str = ""


def _strip_html(raw: str) -> str:
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw)
    cleaned = _TAG_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", html.unescape(cleaned)).strip()


def is_safe_public_url(url: str) -> bool:
    """Allow only public http(s) URLs (blocks file://, localhost, and private/loopback IPs)."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)
    except ValueError:
        # Hostname: best-effort DNS check to block obvious loopback resolutions.
        try:
            resolved = socket.gethostbyname(host)
            ip = ipaddress.ip_address(resolved)
            return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)
        except OSError:
            return True


def _default_fetch(url: str, timeout_s: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read(512_000)
        return raw.decode("utf-8", errors="ignore")


def parse_ddg_html(page_html: str, max_results: int = 5) -> list[SearchResult]:
    """Parse DuckDuckGo HTML search results into clean structured records."""
    links = _DDG_LINK_RE.findall(page_html)
    snips = _DDG_SNIP_RE.findall(page_html)
    results: list[SearchResult] = []
    for idx, (href, raw_title) in enumerate(links[: max(1, max_results)]):
        url = html.unescape(href)
        # Unwrap DDG redirect URLs (`//duckduckgo.com/l/?uddg=...`).
        if "uddg=" in url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if qs.get("uddg"):
                url = qs["uddg"][0]
        title = _strip_html(raw_title)
        snippet = _strip_html(snips[idx]) if idx < len(snips) else ""
        if title and url:
            results.append(SearchResult(title=title, url=url, snippet=snippet))
    return results


def web_search(
    query: str,
    *,
    max_results: int = 5,
    timeout_s: float = 10.0,
    fetch: FetchFn | None = None,
) -> list[SearchResult]:
    """Search the live web for shortcuts, docs, or workflows on unfamiliar software."""
    q = query.strip()
    if not q:
        return []
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(q)}"
    fetcher = fetch if fetch is not None else _default_fetch
    page = fetcher(url, timeout_s)
    return parse_ddg_html(page, max_results=max_results)


def fetch_doc_text(
    url: str,
    *,
    max_chars: int = 4000,
    timeout_s: float = 10.0,
    fetch: FetchFn | None = None,
) -> str:
    """Fetch a public documentation webpage and return clean stripped text."""
    if not is_safe_public_url(url):
        raise ValueError(f"Blocked unsafe or non-public URL: {url!r}")
    fetcher = fetch if fetch is not None else _default_fetch
    body = fetcher(url, timeout_s)
    return _strip_html(body)[: max(100, max_chars)]
