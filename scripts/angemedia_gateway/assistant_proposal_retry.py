"""Bound consecutive rejected proposal attempts; reconstructed from current-run typed messages."""
from __future__ import annotations

import json
import re

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from .assistant_action_contract import (
    BUILTIN_IMAGE_MODEL_ONLY, IMAGE_OPERATION_FIELD_ERROR, safe_proposal_error_detail,
)
from .providers.catalog.validation import IMAGE_REFERENCE_REQUEST_FIELDS
from .services.assistant_image_options import normalized_image_route

# These errors are definite proposal rejections, not uncertain dispatch outcomes.
REJECTED_CODES = frozenset({
    "invalid_tool_arguments", "invalid_action_request", "action_provider_unavailable",
    "model_selection_required", BUILTIN_IMAGE_MODEL_ONLY, IMAGE_OPERATION_FIELD_ERROR,
})
MAX_CONSECUTIVE_REJECTIONS = 4


def _error(content):
    if content == "invalid_tool_arguments":
        return content, None
    try:
        envelope = json.loads(content)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(envelope, dict) or envelope.get("status") != "error":
        return None, None
    code = envelope.get("code")
    return (code, safe_proposal_error_detail(envelope)) if isinstance(code, str) else (None, None)


def _fields(args):
    value = args.get("request", args.get("changes"))
    return value if isinstance(value, dict) else {}


def _signature(args, code):
    if code == BUILTIN_IMAGE_MODEL_ONLY:
        fields = _fields(args)
        if fields.get("provider_model") is not None:
            # Unrelated prompt and creative settings cannot fix a routing override.
            args = [args.get("action_id"), args.get("version"), fields.get("model"), fields["provider_model"]]
    return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _present(value):
    # Presence agrees with catalog operation validation, including false and zero.
    return bool(value.strip()) if isinstance(value, str) else (bool(value) if isinstance(value, list) else value is not None)


def _same_field_error(prior, args, detail):
    # Revisions to another action/version are independent decisions.
    if any(prior.get(key) != args.get(key) for key in ("action_id", "version")):
        return False
    old, new = _fields(prior), _fields(args)
    # A newly omitted selector on an unbound auto proposal may select a different
    # route. Do not decide the route on behalf of preparation.
    if old.get("model") and not new.get("model"):
        return False
    # Revisions are patches. Without changing any route-determining fields, their
    # canonical operation comes from the last trusted preparation error.
    route_fields = {"model", "operation"} | IMAGE_REFERENCE_REQUEST_FIELDS
    if prior.get("action_id") is not None and not route_fields.intersection(old.keys() | new.keys()):
        route = detail["model_id"], detail["operation"]
    else:
        # Omitting a previously modified route field in a revision can restore
        # the original, not observed request. Let the preparer decide.
        if prior.get("action_id") is not None and any(k in old and k not in new for k in route_fields):
            return False
        route = normalized_image_route(new, fallback_model_id=detail["model_id"])
    if route != (detail["model_id"], detail["operation"]):
        return False
    field, reason = detail["field"], detail["reason"]
    if prior.get("action_id") is not None and field in old and field not in new:
        return False  # An omitted change restores the original reviewed value.
    if reason == "unsupported":
        return _present(new.get(field))
    if reason == "required":
        return not _present(new.get(field))
    # A genuinely changed invalid value needs to go through the validator again.
    return field in old and field in new and _signature(old[field], "") == _signature(new[field], "")


def _same_rejection(previous, proposal, code, detail):
    if previous["name"] != proposal["name"]:
        return False
    prior, args = previous["args"], proposal["args"]
    if code == IMAGE_OPERATION_FIELD_ERROR and detail is not None:
        return _same_field_error(prior, args, detail)
    return _signature(prior, code) == _signature(args, code)


def stop_repeated_proposal(messages, planned, write_tools, language):
    """Allow genuine corrections and read-only batches; never infer failure from prose."""
    proposals = [c for msg in planned for c in msg.tool_calls if c["name"] in write_tools]
    if not proposals:
        return planned
    calls, rejected, question = {}, [], ""
    for msg in messages:
        if isinstance(msg, HumanMessage):
            question = msg.content if isinstance(msg.content, str) else ""
            calls.clear()
            rejected.clear()
        elif isinstance(msg, AIMessage):
            calls.update((c["id"], c) for c in msg.tool_calls if c["name"] in write_tools)
        elif isinstance(msg, ToolMessage) and (call := calls.pop(msg.tool_call_id, None)) is not None:
            if msg.status == "success":
                rejected.clear()
            else:
                code, detail = _error(msg.content)
                if code in REJECTED_CODES:
                    rejected.append((call, code, detail))
    if len(rejected) < MAX_CONSECUTIVE_REJECTIONS and not any(
        _same_rejection(call, candidate, code, detail)
        for candidate in proposals for call, code, detail in rejected
    ):
        return planned
    # Stop the model-authored batch upstream of all writes. Earlier committed
    # drafts remain available; no claim of submission or further processing.
    use_zh = language == "zh" or (language is None and re.search(r"[\u3400-\u9fff]", question))
    answer = ("我已停止重复尝试这些设置。这次没有保存新方案，也没有提交生成任务。请选择支持所需设置的型号，或核对设置后再试。"
              if use_zh else "I stopped retrying these settings. This attempt didn't save a new proposal or submit a generation. "
                             "Choose a model that supports these settings, or review the settings and try again.")
    return [AIMessage(content=answer)]