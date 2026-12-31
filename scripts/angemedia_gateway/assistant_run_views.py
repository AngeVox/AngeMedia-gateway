"""运行与持久事件的公开投影；不输出输入、请求键或执行租约。"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid5

from .assistant_runtime_contract import UNLIMITED_CALLS
from .assistant_sanitizer import runtime_payload, sanitize_assistant_answer
from .assistant_search_projection import public_search_observation
from .assistant_search_answer import search_answer_components, search_interpretation

RUN_FIELDS = (
    "id", "session_id", "status", "created_at", "updated_at", "started_at", "completed_at",
    "event_seq", "timeout_ms", "deadline_ms", "max_model_calls", "model_calls", "max_tool_calls", "tool_calls",
)


def public_run(run: dict[str, Any], answer: str | None) -> dict[str, Any]:
    result = {key: run[key] for key in RUN_FIELDS}
    for key in ("max_model_calls", "max_tool_calls"):
        if result[key] == UNLIMITED_CALLS:
            result[key] = None
    output = json.loads(runtime_payload(json.loads(run["output_json"])))
    if isinstance(output, dict) and (card := public_search_observation(output.get("web_search"))):
        candidate = output.pop("search_interpretation", None)
        if output.get("search_answer_version") != 2 and answer is not None:
            request = json.loads(run["input_json"])
            answer, _ = search_answer_components(card, "", request.get("language"), request.get("web_search_query") or "")
        elif projected := search_interpretation(candidate, card):
            output["search_interpretation"] = projected
    return {**result,
            "user_message_id": uuid5(UUID(run['id']), 'user').hex,
            "assistant_message_id": uuid5(UUID(run['id']), 'assistant').hex,
            "output": output,
            "answer": sanitize_assistant_answer(answer) if answer is not None else None}


def public_event(row) -> dict[str, Any]:
    return {"run_id": row["run_id"], "sequence": row["sequence"], "event_type": row["event_type"],
            "payload": json.loads(runtime_payload(json.loads(row["payload_json"]))), "created_at": row["created_at"]}
