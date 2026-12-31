"""Opt-in, one-query web search. Never fetch a result URL or reuse a provider client."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import ipaddress
import json
import os
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..assistant_sanitizer import sanitize_assistant_text
from ..assistant_search_projection import MAX_RESULTS, observation, safe_source_url

MAX_QUERY_CHARS = 300
MAX_BODY_BYTES = 512 * 1024
SEARCH_TIMEOUT = 8.0
BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"

# A deliberately conservative public-query boundary. Neither an arbitrary URL
# nor credential, log, task identifier, or private address is a search topic.
_PRIVATE_QUERY = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|\\\\|(?<![a-z0-9._-])/[\w./-]+|[a-z]:\\"
    r"|\b(?:localhost|[\w.-]+\.(?:local|lan|internal|home\.arpa))\b"
    r"|\d{1,3}(?:\.\d{1,3}){3}"
    r"|\b[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\b"
    r"|\b[a-z0-9_-]{28,}\b"
    r"|\b(?:bearer\s+|sk-|akia)[\w-]+"
    r"|(?:\btraceback\b|\bexception at\b|\b(?:debug|info|warning|error)\s+\d{4}-\d\d-\d\d)"
    r")", re.I | re.ASCII,
)
# Explicit field assignments are private even when the value is short or uses
# a non-Latin alphabet. Screen the normalized copy, including Unicode spaces.
# Merely discussing passwords, tokens or task identifiers remains a public topic.
_PRIVATE_ASSIGNMENT = re.compile(
    r"(?:"
    r"(?<![a-z0-9_])(?:password|passwd|api[\s_-]*key|authorization|cookie|secret|token|"
    r"(?:job|task|request)[\s_-]*id|contraseña|senha|passwort|mot\s+de\s+passe)"
    r"|密\s*[码碼钥鑰]|口\s*令|金\s*鑰|令\s*牌|權\s*杖|凭\s*证|憑\s*證"
    r"|(?:授\s*[权權]|验\s*证|驗\s*證)\s*[码碼]"
    r"|(?:任\s*[务務]|作\s*[业業]|工\s*[单單]|请\s*求|請\s*求)\s*[_-]?\s*(?:id|[编編]\s*[号號]|[标標]\s*[识識]|[号號])"
    r"|パスワード|秘密鍵|アクセストークン|(?:タスク|ジョブ)\s*id"
    r"|비밀\s*번호|암호|api\s*키|접근\s*토큰|작업\s*id"
    r")\s*[\"'”’」』]?\s*(?P<separator>[:=]|[为為是]|等\s*[于於]|\b(?:is|equals)\b)",
    re.I,
)
# Only a complete, short question about the field is exempt, not a question
# prefix followed by an arbitrary value. Assignment with "=" is never exempt.
_FIELD_QUESTION = re.compile(
    r"(?:(?:如何|怎[样樣么麼]|什[么麼]|啥|[为為]何|[为為]什[么麼]|多少|哪[里裡]|何[时時]|能否|是否)"
    r"[\u3400-\u9fff\s]{0,48}"
    r"|what(?:\s+is\s+it)?"
    r"|how\s+(?:to|do\s+i|can\s+i)\s+(?:reset|change|recover|find|store|protect)"
    r"(?:\s+(?:it|(?:my|the|a)\s+password|task\s+id))?)\s*\??",
    re.I,
)
# Natural-language connectors are ambiguous until a plausible value follows.
# Detect a quoted value, a token containing a word/number, or a symbol-only
# token. Bare punctuation such as "密码是?" is not evidence of assignment.
_NATURAL_VALUE = re.compile(r"""(?:["'`“‘「『]\s*\S|(?=[^\s,;。]*\w)[^\s,;。]+|[~!@#$%^&*+\-=_]{2,})""")

# Internationalized mailbox names can start directly after non-Latin prose.
_EMAIL = re.compile(r"[\w.%+\-]+@[\w-]+(?:\.[\w-]+)+")
_TAGS = re.compile(r"<[^>]*>")


class PublicSearchQueryError(ValueError):
    """The approved query is not suitable for external search."""


@dataclass(frozen=True)
class WebSearchConfig:
    backend: str
    endpoint: str
    key: str = field(default="", repr=False)


def search_secret() -> str:
    # Independent of both chat and media credentials and the generic settings UI.
    return os.getenv("ANGE_WEB_SEARCH_BRAVE_API_KEY", "").strip()


def search_config() -> WebSearchConfig | None:
    backend = os.getenv("ANGE_WEB_SEARCH_BACKEND", "disabled").strip().lower()
    if backend == "brave":
        key = search_secret()
        if key and not any(ch.isspace() or ord(ch) < 32 for ch in key):
            return WebSearchConfig(backend, BRAVE_ENDPOINT, key)
    if backend == "searxng":
        # An operator-configured search service may intentionally live on the LAN.
        # No URL from the model, the query, or a response can change this endpoint.
        value = os.getenv("ANGE_WEB_SEARCH_SEARXNG_URL", "").strip()
        try:
            url = urlsplit(value)
            port = url.port
            if (url.scheme in {"http", "https"} and url.hostname and url.username is None
                    and url.password is None and url.path in {"", "/", "/search"}
                    and not url.query and not url.fragment and (port is None or 1 <= port <= 65535)
                    and not any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in value)):
                return WebSearchConfig(backend, urlunsplit((url.scheme, url.netloc, "/search", "", "")))
        except ValueError:
            pass
    return None


def _has_private_assignment(text: str) -> bool:
    for match in _PRIVATE_ASSIGNMENT.finditer(text):
        separator = match.group("separator")
        value = text[match.end():].lstrip()
        if separator == "=":
            return True
        if _FIELD_QUESTION.fullmatch(value):
            continue
        if separator == ":":
            return True
        # Natural connectors can themselves be followed by punctuation.
        if _NATURAL_VALUE.match(re.sub(r"^(?:[:=]\s*)+", "", value)):
            return True
    return False


def validate_public_query(value: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= MAX_QUERY_CHARS:
        raise PublicSearchQueryError("invalid_public_search_query")
    text = value.strip()
    # Screen a compatibility-normalized copy (e.g. fullwidth punctuation).
    # Only the original, approved string may cross the transport boundary.
    screened = unicodedata.normalize("NFKC", text)
    # Refuse rather than silently changing what the user approved.
    if (any(unicodedata.category(ch).startswith("C") for ch in text)
            or _PRIVATE_QUERY.search(screened) or _has_private_assignment(screened) or _EMAIL.search(screened)
            or sanitize_assistant_text(text, limit=MAX_QUERY_CHARS) != text
            or "[redacted" in text.lower() or "***redacted" in text.lower()):
        raise PublicSearchQueryError("invalid_public_search_query")
    # Treat non-ASCII adjacent letters/punctuation as delimiters; validate the
    # token rather than treating every colon (e.g. times and model tags) as an IP.
    for candidate in re.findall(r"[0-9a-fA-F:.]+", screened):
        if ":" not in candidate:
            continue
        # A colon in surrounding prose can touch the literal after NFKC.
        # Try the token and its punctuation-trimmed forms, without stripping
        # the address's own leading or trailing double-colon.
        token = candidate.strip(".")
        for literal in (token, token.removeprefix(":"), token.removesuffix(":"),
                        token.removeprefix(":").removesuffix(":")):
            try:
                ipaddress.IPv6Address(literal)
            except ValueError:
                continue
            raise PublicSearchQueryError("invalid_public_search_query")
    return text


def _plain_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = _TAGS.sub(" ", html.unescape(value))
    text = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)
    text = " ".join(text.split())
    return sanitize_assistant_text(text, limit=limit)


def _extract_sources(payload, backend: str) -> list[dict]:
    if not isinstance(payload, dict):
        raise ValueError("invalid_search_response")
    if backend == "brave":
        web = payload.get("web", {})
        rows = web.get("results", []) if isinstance(web, dict) else None
    else:
        rows = payload.get("results")
    if not isinstance(rows, list):
        raise ValueError("invalid_search_response")
    sources: list[dict] = []
    seen: set[str] = set()
    for row in rows[:50]:
        if not isinstance(row, dict):
            continue
        url = safe_source_url(row.get("url"))
        title = _plain_text(row.get("title"), 150)
        snippet = _plain_text(row.get("description" if backend == "brave" else "content"), 500)
        if not url or not title or url in seen:
            continue
        seen.add(url)
        sources.append({"title": title, "url": url, "snippet": snippet})
        if len(sources) == MAX_RESULTS:
            break
    return sources


async def _request(config: WebSearchConfig, query: str, *, transport=None) -> dict:
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if config.backend == "brave":
        headers["X-Subscription-Token"] = config.key
        params = {"q": query, "count": MAX_RESULTS}
        kwargs = {"json": params}
    else:
        kwargs = {"data": {"q": query, "format": "json", "categories": "general", "pageno": "1"}}
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(SEARCH_TIMEOUT, connect=3.0, pool=1.0),
        trust_env=False, follow_redirects=False, transport=transport,
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
        headers=headers,
    ) as client:
        # POST avoids embedding user-approved search terms in URL/access logs.
        async with client.stream("POST", config.endpoint, **kwargs) as response:
            if response.status_code == 429:
                return observation("rate_limited")
            if not 200 <= response.status_code < 300:
                return observation("unavailable")
            # Cap the bytes *before* decoding JSON. Reject compressed bodies
            # rather than letting an unbounded decoder allocate memory.
            if response.headers.get("content-encoding", "").lower().strip() not in {"", "identity"}:
                return observation("invalid_response")
            if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                return observation("invalid_response")
            length = response.headers.get("content-length")
            if length is not None and (not length.isdecimal() or int(length) > MAX_BODY_BYTES):
                return observation("invalid_response")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    return observation("invalid_response")
                body.extend(chunk)
            sources = _extract_sources(json.loads(body), config.backend)
    return observation("ok" if sources else "no_results", sources=sources,
                       fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


async def search_public_web(config: WebSearchConfig, query: str, *, transport=None) -> dict:
    try:
        query = validate_public_query(query)
    except PublicSearchQueryError:
        return observation("query_blocked")
    if config.key and config.key in query:
        return observation("query_blocked")
    if config.backend not in {"searxng", "brave"} or (config.backend == "brave" and config.endpoint != BRAVE_ENDPOINT):
        return observation("unavailable")
    try:
        return await asyncio.wait_for(_request(config, query, transport=transport), SEARCH_TIMEOUT)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return observation("timeout")
    except (ValueError, UnicodeError, RecursionError):
        return observation("invalid_response")
    except httpx.HTTPError:
        return observation("unavailable")
