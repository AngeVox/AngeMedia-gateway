"""Ange 小助手规划逻辑。"""
from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any, Optional

import httpx

from . import config as C
from .services.prompt_constraints import MAX_MODEL_INPUT, clean_draft, for_plan
from .services.prompt_enhancer import enhance_prompt, english_directions, CJK_RE
from .model_routes import recommendation_catalog
from .outbound_http import outbound_client
from .providers.errors import BackendUnavailable
from .schemas import AssistantRequest, EnhanceRequest
from .repositories.assistant_plans import save_assistant_plan
from .repositories.settings import get_config
from .services.plan_selection import (NO_MODEL_HINT, explicit_selection, image_selection, matches_requested_references,
                                      plan_media_type, reference_plan_payload)
from .services.video_plan import video_plan_route
from .services.image_plan_size import image_plan_size, image_size_options


def assistant_enabled() -> bool:
    return get_config("ANGE_ASSISTANT_ENABLED", os.getenv("ANGE_ASSISTANT_ENABLED", "false")).lower() in {"1", "true", "yes", "on"}


def assistant_allow_paid() -> bool:
    return get_config("ANGE_ASSISTANT_ALLOW_PAID", os.getenv("ANGE_ASSISTANT_ALLOW_PAID", "false")).lower() in {"1", "true", "yes", "on"}


def assistant_allow_agnes() -> bool:
    return get_config("ANGE_ASSISTANT_ALLOW_AGNES", os.getenv("ANGE_ASSISTANT_ALLOW_AGNES", "true")).lower() in {"1", "true", "yes", "on"}


def assistant_model_options(media_type: str, req: AssistantRequest | None = None) -> list[dict[str, Any]]:
    """Public recommendation evidence, not ranking, entitlement or a user selection."""
    paid, agnes = assistant_allow_paid(), assistant_allow_agnes()
    options = []
    for kind in (("image", "video") if media_type == "auto" else (media_type,)):
        for entry in recommendation_catalog(kind):
            if (entry.provider == "openai_image" and not paid) or (entry.provider == "agnes_image" and not agnes):
                continue
            if "legacy" in entry.tags or (req is not None and not matches_requested_references(req, entry)):
                continue
            item = {"id": entry.id, "media_type": kind, "provider": entry.provider,
                    "operations": [op for op, supported in entry.capabilities.items() if supported]}
            if kind == "image" and req is not None:
                try:
                    size = image_size_options(entry, req)
                except ValueError:
                    size = None
                if size:
                    item["size_options"] = {"mode": size.mode,
                                            "presets": [option.value for option in size.presets]}
            if kind == "video":
                item["parameters"] = {key: list(spec.enum_values) for key, spec in entry.param_specs.items()
                                      if spec.enum_values}
            options.append(item)
    return options


def load_assistant_system_prompt() -> str:
    prompt_path = C.PROJECT_ROOT / "docs" / "ANGE_ASSISTANT_SYSTEM_PROMPT.md"
    if prompt_path.exists():
        return prompt_path.read_text(encoding="utf-8")
    return "你是 Ange，AngeMedia Gateway 的媒体生成规划助手。你只能输出 JSON。"


def normalize_llm_plan(raw_plan: dict[str, Any]) -> dict[str, Any]:
    """兼容不同 LLM 返回结构，把核心媒体计划拍平成可执行字段。"""
    plan = dict(raw_plan or {})
    if isinstance(plan.get("plan"), dict):
        inner = dict(plan["plan"])
        for key, value in plan.items():
            if key != "plan" and key not in inner:
                inner[key] = value
        plan = inner

    media = plan.get("media")
    if isinstance(media, dict):
        media_type = media.get("type") or media.get("media_type")
        if media_type and "media_type" not in plan:
            plan["media_type"] = media_type
        content = media.get("content") or media.get("prompt")
        if content:
            plan["prompt"] = content
        for key in ("size", "width", "height", "num_frames", "frame_rate", "input_mode", "mode"):
            if key in media and key not in plan:
                plan[key] = media[key]

    if "content" in plan and "prompt" not in plan:
        plan["prompt"] = plan["content"]
    if "message" in plan and "assistant_message" not in plan:
        plan["assistant_message"] = plan["message"]
    return plan


def parse_llm_json_content(content: str) -> dict[str, Any]:
    """从兼容接口返回的文本中提取 JSON 对象，兼容 ```json 代码块。"""
    text = str(content or "").strip()
    if not text:
        raise ValueError("空内容")

    candidates = [text]
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
    candidates = fenced + candidates
    decoder = json.JSONDecoder()
    for candidate in candidates:
        body = candidate.strip()
        if not body:
            continue
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass

        start = body.find("{")
        while start >= 0:
            try:
                data, _ = decoder.raw_decode(body[start:])
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                start = body.find("{", start + 1)
                continue
            break
    raise ValueError("未找到 JSON 对象")


def sanitize_assistant_plan(plan: dict[str, Any], req: AssistantRequest) -> dict[str, Any]:
    plan = normalize_llm_plan(plan)
    media_type = plan_media_type(req, plan.get("media_type"))
    plan["media_type"] = media_type
    if media_type == "image":
        return _sanitize_image_plan(plan, req)
    return _sanitize_video_plan(plan, req)


def image_plan_selection(req: AssistantRequest, suggested: Any = NO_MODEL_HINT) -> dict[str, Any]:
    return image_selection(req, suggested, allow_paid=assistant_allow_paid(), allow_agnes=assistant_allow_agnes())


def _draft_fields(raw):
    return {key: clean_draft(raw[key], limit=limit) for key, limit in
            (("prompt", 32000), ("negative_prompt", 1000), ("size", 80), ("user_display_prompt_zh", 4000))
            if isinstance(raw.get(key), str)}


def _sanitize_image_plan(plan: dict[str, Any], req: AssistantRequest) -> dict[str, Any]:
    route = image_plan_selection(req, plan.get("model", NO_MODEL_HINT))
    # The planner can supply creative text, not target identity, execution flags or
    # freeform claims about the chosen model, billing and account entitlements.
    plan = _draft_fields(plan)
    plan.update(media_type="image", **route)

    plan["size"], size_warnings = image_plan_size(req, route, plan.get("size"))
    plan["warnings"] = [*route.get("warnings", []), *size_warnings]
    plan["response_format"] = "url"
    return plan


def _sanitize_video_plan(plan: dict[str, Any], req: AssistantRequest) -> dict[str, Any]:
    route = video_plan_route(req, plan)
    plan = _draft_fields(plan)
    plan.pop("size", None)
    plan.update(route)
    plan["wait_for_completion"] = False
    if req.images:
        # Recommendation-only; don't guess roles or truncate reference inputs in the saved plan.
        plan["images"] = list(req.images)
    return plan


async def call_llm_for_plan(req: AssistantRequest) -> Optional[dict[str, Any]]:
    if not assistant_enabled():
        return None
    api_key = get_config("ANGE_LLM_API_KEY", os.getenv("ANGE_LLM_API_KEY", "")).strip()
    base_url = get_config("ANGE_LLM_BASE_URL", os.getenv("ANGE_LLM_BASE_URL", "")).rstrip("/")
    model = get_config("ANGE_LLM_MODEL", os.getenv("ANGE_LLM_MODEL", "")).strip()
    if not api_key or not base_url or not model:
        return None
    try:
        timeout = float(get_config("ANGE_LLM_TIMEOUT", os.getenv("ANGE_LLM_TIMEOUT", "60")))
        temperature = float(get_config("ANGE_LLM_TEMPERATURE", os.getenv("ANGE_LLM_TEMPERATURE", "0.35")))
    except ValueError:
        timeout, temperature = 60, 0.35

    constraints = for_plan(req)
    if constraints.blocked or constraints.literal_edit is not None:
        return None
    user_payload = {
        "prompt": constraints.brief,
        "negative_prompt": constraints.negative,
        "media_type": req.media_type,
        "language": req.language,
        **reference_plan_payload(req),
        "model_options": assistant_model_options(plan_media_type(req) if explicit_selection(req) else req.media_type, req),
        "size": req.size,
        "selected_model": explicit_selection(req) or None,
        "allow_paid": assistant_allow_paid(),
        "allow_agnes": assistant_allow_agnes(),
    }
    if constraints.original:
        user_payload["current_prompt"] = constraints.original
        # This is a literal aid, not a proof that other semantic changes
        # were authorized. The same contract is enforced after the response.
        if constraints.has_literals:
            user_payload["artwork_copy"] = {"required": sorted(constraints.required_copy),
                                             "retired": sorted(constraints.retired_copy)}
    try:
        async with outbound_client(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": load_assistant_system_prompt()},
                        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                    ],
                },
            )
    except httpx.RequestError:
        raise BackendUnavailable("Ange assistant upstream connection failed") from None
    if resp.status_code >= 400:
        raise BackendUnavailable(f"Ange assistant upstream request failed (HTTP {resp.status_code})")
    try:
        data = resp.json()
    except ValueError as exc:
        raise BackendUnavailable("Ange assistant upstream returned invalid JSON") from exc
    try:
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("expected a text plan")
        plan = normalize_llm_plan(parse_llm_json_content(content))
        if (not isinstance(plan.get("prompt"), str) or not plan["prompt"].strip()) and not (
                constraints.original and isinstance(plan.get("edits"), list)):
            raise ValueError("missing draft")
        return plan
    except (IndexError, KeyError, TypeError, ValueError):
        raise BackendUnavailable("Ange assistant did not return a valid JSON plan") from None


async def build_assistant_plan(req: AssistantRequest) -> dict[str, Any]:
    media_type = plan_media_type(req)
    if media_type == "image" and explicit_selection(req):
        image_plan_selection(req)  # Reject invalid choices before any external planner call or plan write.
    constraints = for_plan(req)
    llm_plan = None if constraints.blocked or constraints.literal_edit is not None else await call_llm_for_plan(req)
    llm_used = llm_plan is not None
    if llm_plan is None:
        route = video_plan_route(req) if media_type == "video" else {"media_type": "image"}
        enhanced = enhance_prompt(EnhanceRequest(prompt=req.prompt, media_type=route["media_type"],
                                  language=constraints.language, negative_prompt=constraints.negative))
        llm_plan = {**route, "prompt": enhanced["model_prompt_en"], "negative_prompt": enhanced["negative_prompt"],
                    "user_display_prompt_zh": enhanced["user_display_prompt_zh"]}
    edits = llm_plan.get("edits") if llm_used else None
    plan = sanitize_assistant_plan(llm_plan, req)
    candidate = plan.get("prompt", "")
    if edits is not None:
        # For local wording changes, use exact spans instead of letting the
        # model's accompanying freeform draft discard untouched text.
        candidate = constraints.patch_original(edits) or ""
    raw_candidate = candidate
    normalization_warnings = []
    if llm_used and edits is None and not constraints.has_literals and CJK_RE.search(candidate) and not english_directions(candidate) and len(candidate) <= MAX_MODEL_INPUT:
        enhanced = enhance_prompt(EnhanceRequest(prompt=candidate, media_type=plan["media_type"],
                                                language=constraints.language))
        candidate = enhanced["model_prompt_en"]
        normalization_warnings = enhanced["warnings"]
    patch_failed = edits is not None and not candidate
    candidate, can_apply, codes = constraints.resolve(candidate, use_model=llm_used)
    if patch_failed:
        codes = ["edit"]
    plan["prompt"] = candidate
    plan["negative_prompt"] = constraints.negative_value(plan.get("negative_prompt"))
    preview = plan.get("user_display_prompt_zh")
    if (not can_apply or constraints.literal_edit is not None or edits is not None or
            constraints.has_literals and (not preview or constraints.missing(preview))):
        preview = candidate
    plan["user_display_prompt_zh"] = preview or raw_candidate or candidate
    plan["can_apply"] = can_apply
    if llm_used and can_apply and preview and preview != candidate and not codes:
        codes = ["review"]
    plan["warnings"] = [*plan.get("warnings", []), *normalization_warnings, *map(constraints.notice, codes)]
    plan["prompt_changed"] = can_apply and candidate != constraints.source
    plan["assistant_mode"] = "llm" if llm_used and can_apply else "rule_fallback"
    plan_id = uuid.uuid4().hex
    save_assistant_plan(plan_id, constraints.brief, plan["media_type"], plan)
    plan["plan_id"] = plan_id
    return plan
