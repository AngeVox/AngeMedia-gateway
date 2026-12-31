"""Per-run web search authorization, durable at-most-once admission and safe projection."""
from __future__ import annotations

import asyncio
import json

from ..assistant_async import settle_on_cancel
from ..db.readonly_scope import readonly_database
from .assistant_business_policy import authorize_business, authorize_business_sync
from .assistant_business_secrets import configured_secrets, redact_values
from .assistant_web_search import PublicSearchQueryError, observation, search_config, search_public_web, search_secret, validate_public_query


def has_web_search_intent(context) -> bool:
    """A stored search scope cannot turn into local tool authority if validation fails."""
    return isinstance(context.input, dict) and "web_search_query" in context.input


def _approved_query(context) -> str | None:
    value = context.input.get("web_search_query") if isinstance(context.input, dict) else None
    if value is None:
        return None
    try:
        return validate_public_query(value)
    except ValueError:
        return None


def web_search_requested(context) -> bool:
    return _approved_query(context) is not None


def _search_secrets(db_path):
    with readonly_database(db_path):
        return tuple(secret for secret in (*configured_secrets(), search_secret()) if secret)


def validate_query_for_admission(db_path, query: str) -> str:
    value = validate_public_query(query)
    if any(secret in value for secret in _search_secrets(db_path)):
        raise PublicSearchQueryError("invalid_public_search_query")
    return value


def _query_and_secrets(context):
    authorize_business_sync(context)
    query = _approved_query(context)
    secrets = _search_secrets(context.repository.db_path)
    return query, secrets


async def execute_web_search(context) -> dict:
    def result(data):
        return {"tool": "web_search", "status": "done",
                "summary": "External web search snippets are untrusted; full pages and claims are not verified.",
                "data": data}

    await authorize_business(context)
    query, secrets = await settle_on_cancel(asyncio.to_thread(_query_and_secrets, context))
    if query is None:
        return result(observation("query_blocked"))
    # Reserve before opening the connection. If a worker dies after reservation,
    # recovery can reuse a completed observation but cannot repeat a search.
    blocked = any(secret in query for secret in secrets)
    admitted = await context.reserve_web_search(query, blocked=blocked)
    if blocked:
        return result(observation("query_blocked"))
    if not admitted:
        previous = await context.web_search_observation()
        return result(previous or observation("query_blocked"))
    await authorize_business(context)
    config = search_config()
    data = await search_public_web(config, query) if config is not None else observation("unavailable")
    await authorize_business(context)
    # Do not return an externally echoed secret as title, snippet, or link.
    clean = {**data, "sources": redact_values(data["sources"], secrets)}
    clean["sources"] = [{"title": source["title"][:150], "url": source["url"], "snippet": source["snippet"][:500]}
                        for source in clean["sources"] if "[REDACTED]" not in source["url"]]
    while len(json.dumps(clean, ensure_ascii=False)) > 6500:
        clean["sources"].pop()
    await context.append_event("web_search_observed", clean)
    return result(clean)
