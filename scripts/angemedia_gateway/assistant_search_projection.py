"""Public shape of one search observation, shared by retrieval and conversation history."""
from __future__ import annotations

from datetime import datetime
import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

from .assistant_sanitizer import sanitize_assistant_text

MAX_RESULTS = 5
MAX_SOURCE_URL_CHARS = 600
_STATUSES = {"ok", "no_results", "rate_limited", "timeout", "unavailable", "invalid_response",
             "already_reserved", "not_used", "query_blocked"}
_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")


def safe_source_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_SOURCE_URL_CHARS:
        return None
    try:
        if any(ch.isspace() or ord(ch) < 32 or ch in '\\<>"' for ch in value):
            return None
        url = urlsplit(value)
        if url.scheme not in {"https", "http"} or url.username is not None or url.password is not None:
            return None
        host = (url.hostname or "").rstrip(".").encode("idna").decode().lower()
        # Never emit syntactically private/ambiguous URL targets. No server-side
        # resolution or fetch of these user-visible search links is attempted.
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        if (not _HOST.fullmatch(host) or host.endswith((".local", ".lan", ".internal", ".invalid", ".test", ".example", ".localhost", ".arpa"))
                or url.port not in (None, 443 if url.scheme == "https" else 80)):
            return None
        if url.query or url.fragment:
            # Search provider links can carry tracking or signed credentials.
            # Do not rewrite into a potentially different resource; discard.
            return None
        cleaned = urlunsplit((url.scheme, host, url.path or "/", "", ""))
        return cleaned if sanitize_assistant_text(cleaned, limit=MAX_SOURCE_URL_CHARS) == cleaned else None
    except (UnicodeError, ValueError):
        return None


def observation(status: str, *, sources: list[dict] | None = None, fetched_at: str | None = None) -> dict:
    return {
        "status": status,
        "source_kind": "external_search_snippets",
        "fetched_at": fetched_at,
        "sources": sources or [],
        "full_pages_verified": False,
    }


def public_search_observation(value: object) -> dict | None:
    """Read old and new run output without exposing arbitrary saved fields."""
    if not isinstance(value, dict) or not isinstance(value.get("status"), str) or value["status"] not in _STATUSES:
        return None
    sources = []
    if value["status"] == "ok" and isinstance(value.get("sources"), list):
        for source in value["sources"][:MAX_RESULTS]:
            if not isinstance(source, dict) or not (url := safe_source_url(source.get("url"))):
                continue
            title, snippet = source.get("title"), source.get("snippet")
            sources.append({"url": url, "title": sanitize_assistant_text(
                title if isinstance(title, str) and title else urlsplit(url).hostname, limit=150),
                "snippet": sanitize_assistant_text(snippet, limit=500) if isinstance(snippet, str) else ""})
    fetched = value.get("fetched_at")
    try:
        if not isinstance(fetched, str) or len(fetched) > 40 or datetime.fromisoformat(fetched).tzinfo is None:
            fetched = None
    except ValueError:
        fetched = None
    return observation(value["status"], sources=sources, fetched_at=fetched)
