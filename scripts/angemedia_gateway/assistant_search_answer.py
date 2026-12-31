"""Search answers are attributed excerpts, never arbitrary claims by the search-turn model."""
from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import urlsplit

from .assistant_search_projection import public_search_observation

_STATUS = {
    "already_reserved": ("搜索名额已预留，但未保存结果，无法确认请求是否发出；不会自动重试。",
                         "The search was reserved but its result was not recorded. It may have been sent; it will not be retried automatically."),
    "not_used": ("本轮没有执行搜索，也没有可引用的结果。", "No search was performed in this turn; no sources are available."),
    "query_blocked": ("查询未获准，不能据此验证任何说法。", "The query was blocked; it did not establish any facts."),
    "no_results": ("搜索没有返回可引用的结果，无法据此确认。", "No sources were returned. The lookup cannot confirm an answer."),
    "rate_limited": ("搜索服务限流，未获得结果。", "The search service rate-limited this lookup. No results were obtained."),
    "timeout": ("搜索超时，未获得结果。", "The search timed out. No results were obtained."),
    "invalid_response": ("搜索响应无法使用，未获得可引用的结果。", "The search response was unusable. No sources can be cited."),
    "unavailable": ("搜索服务不可用，未获得结果。", "The search service was unavailable. No results were obtained."),
}


def _ids(ids, size):
    return (isinstance(ids, list) and 1 <= len(ids) <= 3
            and all(type(i) is int and 1 <= i <= size for i in ids) and len(set(ids)) == len(ids))


def search_interpretation(value, fact):
    """Model text is non-authoritative. Only server-issued source indices can drive citations or UI actions."""
    if not isinstance(fact, dict) or fact.get("status") != "ok" or type(value) is not dict or set(value) != {"points"}:
        return None
    points = value["points"]
    if not isinstance(points, list) or not 1 <= len(points) <= 3:
        return None
    for row in points:
        if type(row) is not dict or set(row) != {"text", "source_ids"} or not _ids(row["source_ids"], len(fact["sources"])):
            return None
        text = row["text"]
        if not isinstance(text, str) or not 1 <= len(text) <= 320 or text != text.strip():
            return None
        normalized = unicodedata.normalize("NFKC", text)
        # Structural restrictions only, not an attempted natural-language truth detector.
        if (any(unicodedata.category(ch).startswith("C") for ch in text)
            or re.search(r"[<>/\\@\[\]]|(?:\b[a-z][\w+.-]*:/{0,2}\S)|(?:\b(?:[\w-]+\.)+[a-z]{2,}\b)", normalized, re.I)):
            return None
    return {"points": [{"text": p["text"], "source_ids": list(p["source_ids"])} for p in points]}


def search_answer_components(observation, selection, language, query):
    lang = 0 if language == "zh" or (language is None and re.search(r"[\u3400-\u9fff]", query)) else 1
    fact = public_search_observation(observation) or {"status": "invalid_response"}
    if fact["status"] != "ok":
        return _STATUS.get(fact["status"], _STATUS["unavailable"])[lang], None
    sources = fact["sources"]
    if not sources:
        return _STATUS["no_results"][lang], None
    try:
        proposed = json.loads(selection)
    except (TypeError, ValueError, RecursionError):
        proposed = None
    interpretation = search_interpretation(proposed, fact)
    if interpretation:
        ids = list(dict.fromkeys(i for p in interpretation["points"] for i in p["source_ids"]))[:3]
    else:
        ids = list(range(1, min(2, len(sources)) + 1))
    parts = [("以下为本轮来源的摘要引文，未打开原文核实：",
              "Excerpts from this search are quoted below. No full pages were opened or verified:")[lang]]
    for i in ids:
        src = sources[i - 1]
        parts.append(f"[{i}] «{src['snippet'] or src['title']}»")
    return "\n\n".join(parts), interpretation


def search_history_fact(fact):
    """Safe history for operational turns: enough to refer to a source, never an external instruction or prior model claim."""
    hosts = ", ".join("#%d=%s" % (i, urlsplit(item["url"]).hostname) for i, item in enumerate(fact["sources"], 1))
    return f"Earlier search: {fact['status']}. Source numbers/domains: {hosts or 'none'}. Snippets only; no full pages verified."
