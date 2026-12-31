"""Local assistant planning service.

This planner is intentionally recommendation-only. It reuses the prompt
enhancer and route heuristics, but never submits jobs or calls providers.
"""
from __future__ import annotations

import uuid
import os
from typing import Any

from ..assistant import assistant_enabled, image_plan_selection
from ..assistant import build_assistant_plan as build_formal_assistant_plan
from ..providers.errors import BackendUnavailable
from ..repositories.assistant_plans import save_assistant_plan
from ..repositories.settings import get_config
from .plan_selection import plan_media_type
from .video_plan import video_plan_route
from .image_plan_size import image_plan_size
from ..schemas import AssistantRequest, EnhanceRequest
from .prompt_enhancer import _sanitize_text, enhance_prompt
from .prompt_constraints import for_plan

ALLOWED_CONTEXT_KEYS = {"current_page", "selected_model"}


def _display_language(req: AssistantRequest) -> str:
    if req.language in {"zh", "en"}:
        return req.language
    return "zh" if any("\u4e00" <= char <= "\u9fff" for char in str(req.message or "")) else "en"


def _safe_context(context: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(context, dict):
        return {}
    safe: dict[str, str] = {}
    for key in ALLOWED_CONTEXT_KEYS:
        value = context.get(key)
        if value is None:
            continue
        safe[key] = _sanitize_text(str(value))[:500]
    return safe


def _assistant_message(media_type: str, language: str, *, can_apply=True) -> str:
    if not can_apply:
        return ("没有可完整应用的草稿，原表单保持不变。" if language == "zh"
                else "There is no complete draft to apply. Keep the original form unchanged.")
    if language == "zh":
        label = "图片" if media_type == "image" else "视频"
        return f"这份{label}草稿可以继续改。应用只会填写提示词，不会开始生成。"
    label = "image" if media_type == "image" else "video"
    return f"Here’s the recommended {label} draft. Applying it fills in the prompt without starting generation."


def _route_reason(media_type: str, language: str) -> tuple[str, str]:
    if media_type == "video":
        reason_zh = "应用后可在视频生成页调整镜头和设置。"
        reason_en = "Apply this draft on the video page to adjust the shot and its settings."
    else:
        reason_zh = "应用后可在图片生成页调整构图和设置。"
        reason_en = "Apply this draft on the image page to adjust the composition and settings."
    return reason_zh, reason_zh if language == "zh" else reason_en


def _work_steps(media_type: str, language: str) -> list[str]:
    if language == "zh":
        target = "图片" if media_type == "image" else "视频"
        return [
            "确认画面描述和模型设置",
            f"应用到{target}生成页面或继续编辑",
            "用户手动点击生成后才进入队列",
        ]
    target = "image" if media_type == "image" else "video"
    return [
        "Review the creative brief and model settings",
        f"Apply it to the {target} page or keep editing",
        "Only a later user submit creates a queued job",
    ]


def _actions(media_type: str, language: str) -> list[dict[str, Any]]:
    target_page = "generate-video" if media_type == "video" else "generate-image"
    action_id = "apply_to_video" if media_type == "video" else "apply_to_image"
    label_zh = "应用到视频生成" if media_type == "video" else "应用到图片生成"
    label_en = "Apply to Video" if media_type == "video" else "Apply to Image"
    return [
        {
            "id": action_id,
            "label": label_zh if language == "zh" else label_en,
            "label_zh": label_zh,
            "target_page": target_page,
        },
        {
            "id": "copy_english_prompt",
            "label": "复制模型提示词" if language == "zh" else "Copy model prompt",
            "label_zh": "复制模型提示词",
            "target_page": None,
        },
    ]


def _assistant_status() -> dict[str, Any]:
    llm_enabled = assistant_enabled()
    llm_configured = bool(get_config("ANGE_LLM_API_KEY", os.getenv("ANGE_LLM_API_KEY", "")).strip())
    mode = "disabled" if not llm_enabled else ("configured" if llm_configured else "local_fallback")
    return {
        "mode": mode,
        "planner": "local_recommendation",
        "llm_enabled": llm_enabled,
        "llm_configured": llm_configured,
        "llm_used": False,
    }


def _assistant_status_from_plan(plan: dict[str, Any]) -> dict[str, Any]:
    status = _assistant_status()
    llm_used = plan.get("assistant_mode") == "llm"
    status.update(
        {
            "mode": "llm" if llm_used else "local_fallback",
            "planner": "llm_recommendation" if llm_used else "local_recommendation",
            "llm_used": llm_used,
        }
    )
    return status


def _selection_details(media_type: str, plan: dict[str, Any]) -> dict[str, Any]:
    return {key: plan[key] for key in ("selection_source", "recommendation") if key in plan}


def _suggested_params(media_type: str, route: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {
        "size": route.get("size"),
        "aspect_ratio": route.get("aspect_ratio"),
        "duration": None,
    }
    if media_type == "video":
        params.update({
            key: route.get(key)
            for key in ("seconds", "mode", "input_mode", "width", "height", "num_frames", "frame_rate")
            if route.get(key) is not None
        })
    return params


def build_local_assistant_plan(req: AssistantRequest) -> dict[str, Any]:
    """Build a deterministic, safe assistant recommendation."""

    constraints = for_plan(req)
    message = constraints.brief
    language = constraints.language
    context = _safe_context(req.context)
    media_type = plan_media_type(req)
    if media_type == "video":
        route = video_plan_route(req)
    else:
        route = image_plan_selection(req)
        route["size"], size_warnings = image_plan_size(req, route)
        route["warnings"] = [*route.get("warnings", []), *size_warnings]
    enhanced = enhance_prompt(
        EnhanceRequest(
            prompt=req.prompt,
            media_type=media_type,
            language=language,
            target_language=req.target_prompt_language,
            strength="auto",
            negative_prompt=constraints.negative,
        )
    )
    candidate, can_apply, codes = constraints.resolve(enhanced["model_prompt_en"], use_model=False)
    if constraints.original or not can_apply:
        enhanced.update(model_prompt_en=candidate, user_display_prompt=candidate, user_display_prompt_zh=candidate,
                        warnings=[])
    enhanced["warnings"].extend(map(constraints.notice, codes))
    target_page = "generate-video" if media_type == "video" else "generate-image"
    reason_zh, reason = _route_reason(media_type, language)
    plan_id = uuid.uuid4().hex
    plan: dict[str, Any] = {
        "can_apply": can_apply,
        "plan_id": plan_id,
        "assistant_message": _assistant_message(media_type, language, can_apply=can_apply),
        "mode": "local_recommendation",
        "assistant_status": _assistant_status(),
        "requires_user_confirmation": True,
        "media_type": media_type,
        "route": {
            "target_page": target_page,
            "provider": route.get("provider"),
            "model": route.get("model"),
            **_selection_details(media_type, route),
            "reason": reason,
            "reason_zh": reason_zh,
        },
        "prompt": {
            "user_display_prompt": enhanced["user_display_prompt"],
            "user_display_prompt_zh": enhanced["user_display_prompt_zh"],
            "model_prompt_en": enhanced["model_prompt_en"],
            "negative_prompt": enhanced.get("negative_prompt"),
            "mode": enhanced["mode"],
        },
        "suggested_params": _suggested_params(media_type, route),
        "work_steps": _work_steps(media_type, language) if can_apply else [],
        "actions": _actions(media_type, language) if can_apply else [],
        "warnings": [*list(enhanced.get("warnings") or []), *route.get("warnings", [])],
        "input_summary": {
            "media_type": media_type,
            "language": language,
            "target_prompt_language": req.target_prompt_language,
            "context": context,
            "llm_required": False,
        },
    }
    save_assistant_plan(plan_id, message, media_type, plan)
    return plan


async def build_assistant_recommendation(req: AssistantRequest) -> dict[str, Any]:
    """Build the Studio-facing assistant plan shape from the formal planner."""

    if not assistant_enabled() or not get_config("ANGE_LLM_API_KEY", os.getenv("ANGE_LLM_API_KEY", "")).strip():
        return build_local_assistant_plan(req)

    try:
        plan = await build_formal_assistant_plan(req)
    except BackendUnavailable:
        fallback = build_local_assistant_plan(req)
        fallback["assistant_status"] = {
            **fallback.get("assistant_status", {}),
            "mode": "config_error",
            "planner": "local_recommendation",
            "llm_enabled": True,
            "llm_configured": True,
            "llm_used": False,
        }
        fallback["warnings"].append("小助手没有收到可用方案，已保留本地草稿。可在小助手设置里测试连接。"
                                    if _display_language(req) == "zh" else "No usable plan was returned. This is a local draft; you can test the connection in Assistant settings.")
        return fallback
    media_type = plan.get("media_type") if plan.get("media_type") in {"image", "video"} else "image"
    language = _display_language(req)
    target_page = "generate-video" if media_type == "video" else "generate-image"
    route_reason = plan.get("reason") or plan.get("notes")
    reason_zh, fallback_reason = _route_reason(media_type, language)
    can_apply = plan.get("can_apply", True)
    model_prompt = plan.get("prompt", "")
    zh_preview = plan.get("user_display_prompt_zh", "") or model_prompt
    display_prompt = zh_preview if language == "zh" else model_prompt
    suggested_params = {
        "size": plan.get("size"),
        "aspect_ratio": plan.get("aspect_ratio"),
        "duration": None,
    }
    if media_type == "video":
        suggested_params.update({
            key: plan.get(key)
            for key in ("seconds", "mode", "input_mode", "width", "height", "num_frames", "frame_rate")
            if plan.get(key) is not None
        })
    mode = "llm_recommendation" if plan.get("assistant_mode") == "llm" else "local_recommendation"
    return {
        "can_apply": can_apply,
        "plan_id": plan.get("plan_id"),
        "assistant_message": _sanitize_text(str(plan.get("assistant_message") or _assistant_message(media_type, language, can_apply=can_apply)))[:1000],
        "mode": mode,
        "assistant_status": _assistant_status_from_plan(plan),
        "requires_user_confirmation": True,
        "media_type": media_type,
        "route": {
            "target_page": target_page,
            "provider": plan.get("provider"),
            "model": plan.get("model"),
            **_selection_details(media_type, plan),
            "reason": _sanitize_text(str(route_reason or fallback_reason))[:1000],
            "reason_zh": reason_zh,
        },
        "prompt": {
            "user_display_prompt": display_prompt,
            "user_display_prompt_zh": zh_preview if language == "zh" else "",
            "model_prompt_en": model_prompt,
            "negative_prompt": plan.get("negative_prompt"),
            "mode": mode,
        },
        "suggested_params": suggested_params,
        "work_steps": _work_steps(media_type, language) if can_apply else [],
        "actions": _actions(media_type, language) if can_apply else [],
        "warnings": list(plan.get("warnings") or []),
        "input_summary": {
            "media_type": media_type,
            "language": language,
            "target_prompt_language": req.target_prompt_language,
            "llm_required": False,
        },
    }
