"""Assistant-backed prompt copilot with safe local fallback."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from ..outbound_http import outbound_client
from ..assistant import assistant_enabled, assistant_model_options, parse_llm_json_content
from ..repositories.settings import get_config
from ..model_routes import resolve_recommendation, resolve_catalog_selection
from ..routing import infer_media_type
from ..schemas import EnhanceRequest, AssistantRequest
from ..security import redact_secret_text
from .assistant_config_service import resolve_assistant_runtime
from .assistant_skills import AssistantSkill, safe_tool_event, select_prompt_skill, skill_event
from .prompt_enhancer import enhance_prompt, english_directions
from .prompt_constraints import CreativeConstraints, MAX_MODEL_INPUT, MAX_NEGATIVE, clean_draft
from .image_plan_size import image_plan_size
from .plan_selection import reference_plan_payload

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class PromptCopilotError(Exception):
    """Raised when the LLM prompt copilot path cannot be used."""


def _display_language(req: EnhanceRequest, source_prompt: str) -> str:
    if req.language in {"zh", "en"}:
        return req.language
    return "zh" if CJK_RE.search(source_prompt or "") else "en"


def _safe_list(value: Any, *, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = redact_secret_text(str(item or ""))
        text = " ".join(text.split())
        if text:
            result.append(text[:240])
        if len(result) >= limit:
            break
    return result


def _safe_text(value: Any, *, limit: int = 1200) -> str:
    text = redact_secret_text(str(value or ""))
    return " ".join(text.split())[:limit]


def _plan_context(req: EnhanceRequest, media: str) -> AssistantRequest:
    # Only model IDs that resolve in the public catalog leave the service.
    # Custom connection labels/URLs are not needed to draft creative text.
    selected = resolve_catalog_selection(req.selected_model, media) if req.selected_model else None
    return AssistantRequest(prompt=req.prompt, media_type=media, language=req.language,
                            reference_context=req.reference_context,
                            context={"selected_model": selected.id} if selected else {})


def _route_summary(req: EnhanceRequest, result: dict[str, Any], raw: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = raw or {}
    media = (result.get("input_summary") or {}).get("media_type") or infer_media_type(req.prompt, req.media_type)
    selector = raw.get("model_hint") or raw.get("recommended_model") or raw.get("model") or raw.get("route_model")
    context = _plan_context(req, media)
    options = assistant_model_options(media, context)
    eligible = {item["id"] for item in options}
    # An explicitly chosen model is never substituted, including when the
    # selected custom connection or incompatible model cannot be recommended.
    hint = context.context.get("selected_model") if req.selected_model else selector
    model = resolve_recommendation(hint, media) if isinstance(hint, str) else None
    if model and model.id not in eligible:
        model = None
    size = None
    if model:
        proposed = str(raw.get("size") or raw.get("recommended_size") or "").strip()
        if media == "image":
            size, warnings = image_plan_size(context, {"model": model.id}, proposed)
            result.setdefault("warnings", []).extend(warnings)
        else:
            spec = model.param_specs.get("size")
            sizes = (*model.size_presets, *(spec.enum_values if spec else ()))
            size = next((str(value) for value in sizes if str(value).casefold() == proposed.casefold()), None)
    return {
        "target_page": "generate-video" if media == "video" else "generate-image",
        "provider": model.provider if model else None,
        "model": (model.provider_model if media == "video" else model.id) if model else None,
        "catalog_id": model.id if model else None,
        "display_name": model.display_name if model else None,
        "size": size,
        "uses_default_chain": False,
        "reference_context_checked": bool(req.reference_context and model),
        "suggested_params": {"size": size} if size else {},
    }


def _llm_configured() -> bool:
    runtime = resolve_assistant_runtime()
    return bool(runtime.base_url and runtime.model and runtime.api_key)


def _event(language: str, tool: str, zh: str, en: str, *, status: str = "done") -> dict[str, str]:
    return safe_tool_event(tool, zh if language == "zh" else en, status=status)


def _normalize_llm_result(raw: dict[str, Any], fallback: dict[str, Any], req: EnhanceRequest) -> dict[str, Any]:
    mode = str(raw.get("mode") or fallback.get("mode") or "expand")
    if mode not in {"expand", "polish", "translate", "no_change"}:
        mode = str(fallback.get("mode") or "expand")
    constraints = CreativeConstraints.prepare(req.prompt, negative=req.negative_prompt, language=_display_language(req, req.prompt))
    draft = raw.get("model_prompt_en") or raw.get("english_prompt") or raw.get("prompt")
    model_prompt, can_apply, codes = constraints.resolve(draft, use_model=True)
    if not can_apply or not english_directions(model_prompt) and not constraints.has_literals:
        # A draft with failed literal checks is not an AI enhancement.
        return {**fallback, "can_apply": False, "model_prompt_en": constraints.brief,
                "user_display_prompt": constraints.brief, "user_display_prompt_zh": constraints.brief,
                "changed": False, "notes": [], "notes_zh": [],
                "warnings": [constraints.notice(code) for code in (codes or ["missing"])],
                "negative_prompt": constraints.negative_value(None)}
    display_zh = clean_draft(raw.get("user_display_prompt_zh") or raw.get("zh_preview"), limit=MAX_MODEL_INPUT) or model_prompt
    # A preview must not look like the source when it actually applies different
    # lettering or exclusions. Show the real working draft instead when in doubt.
    if constraints.has_literals and constraints.missing(display_zh):
        display_zh = model_prompt
    user_display = display_zh if constraints.language == "zh" else (clean_draft(
        raw.get("user_display_prompt") or raw.get("display_prompt"), limit=MAX_MODEL_INPUT) or model_prompt)
    if constraints.has_literals and constraints.missing(user_display):
        user_display = model_prompt
    notes_zh = _safe_list(raw.get("notes_zh") or raw.get("notes"), limit=6)
    notes = notes_zh if _display_language(req, req.prompt) == "zh" else _safe_list(raw.get("notes"), limit=6)
    result = {
        **fallback,
        "can_apply": True,
        "mode": mode,
        "changed": model_prompt != constraints.brief,
        "user_display_prompt": user_display,
        "user_display_prompt_zh": display_zh,
        "model_prompt_en": model_prompt,
        "negative_prompt": constraints.negative_value(raw.get("negative_prompt")),
        "negative_prompt_source": "user" if req.negative_prompt is not None else "suggestion",
        "notes": notes,
        "notes_zh": notes_zh,
        "warnings": [*map(constraints.notice, codes or (["review"] if model_prompt != constraints.brief else [])),
                     *_safe_list(raw.get("warnings"), limit=6)],
    }
    route = _route_summary(req, result, raw)
    result["route"] = {key: value for key, value in route.items() if key != "suggested_params"}
    result["suggested_params"] = route["suggested_params"]
    return result


def _messages(req: EnhanceRequest, skill: AssistantSkill, fallback: dict[str, Any]) -> list[dict[str, str]]:
    media = fallback.get("input_summary", {}).get("media_type") or req.media_type
    context = _plan_context(req, media)
    payload = {
        "prompt": clean_draft(req.prompt, limit=MAX_MODEL_INPUT),
        "negative_prompt": clean_draft(req.negative_prompt, limit=MAX_NEGATIVE) if req.negative_prompt is not None else None,
        "media_type": media,
        "style": clean_draft(req.style, limit=200) or None,
        "strength": req.strength,
        **reference_plan_payload(context),
        "selected_model": context.context.get("selected_model"),
        "display_language": _display_language(req, req.prompt),
        "target_prompt_language": "en",
        "skill": skill.summary(),
        "model_options": assistant_model_options(media, context),
    }
    system = (
        "You are AngeMedia Prompt Copilot. Return JSON only. "
        "Provide model_prompt_en with English stage directions; keep requested lettering verbatim, even in another language. "
        "Return a readable user_display_prompt in display_language and user_display_prompt_zh for a Chinese preview. "
        "When notes are useful, describe actual visual changes in notes or notes_zh rather than listing generic strengths. "
        "Use the user's brief as the source, not the local draft. Keep what is fixed separate from what may change; "
        "respect the requested style and strength. Light means minimal edits, medium or standard means selective detail, "
        "strong means useful expansion only where the user left choices open. Auto means preserve a detailed brief. "
        "A selected model is fixed, never substitute it. Reference metadata describes role and count only; you cannot see images. "
        "For editing, target changed regions and preserve other content; for keyframes, keep start/end distinct from appearance references. "
        "Keep explicit exclusion clauses verbatim in the working "
        "prompt, with punctuation boundaries; do not treat excluded things as positives. The user-supplied negative_prompt "
        "is separate and authoritative, not a suggestion to rewrite. Respect references and shot scale. "
        "Suggest an ID from model_options only when its declared operations suit the brief; omit the hint when uncertain. "
        "Never submit jobs or claim a draft has been generated, paid for or delivered. "
        "Do not include secrets, raw provider payloads, request hashes, signed URLs, data URLs, or local paths.\n\n"
        f"Skill:\n{skill.body}"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


async def call_llm_for_prompt_copilot(req: EnhanceRequest, skill: AssistantSkill, fallback: dict[str, Any]) -> dict[str, Any]:
    runtime = resolve_assistant_runtime()
    if not runtime.base_url or not runtime.model or not runtime.api_key:
        raise PromptCopilotError("LLM prompt copilot is not configured")
    try:
        timeout = float(get_config("ANGE_LLM_TIMEOUT", os.getenv("ANGE_LLM_TIMEOUT", "60")))
        temperature = float(get_config("ANGE_LLM_TEMPERATURE", os.getenv("ANGE_LLM_TEMPERATURE", "0.35")))
    except ValueError:
        timeout, temperature = 60.0, 0.35
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {runtime.api_key}"}
    started = time.perf_counter()
    async with outbound_client(timeout=timeout) as client:
        resp = await client.post(
            f"{runtime.base_url}/chat/completions",
            headers=headers,
            json={
                "model": runtime.model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": _messages(req, skill, fallback),
            },
        )
    if resp.status_code >= 400:
        raise PromptCopilotError(f"LLM prompt copilot failed: HTTP {resp.status_code}")
    try:
        data = resp.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        parsed = parse_llm_json_content(content)
    except Exception as exc:
        raise PromptCopilotError("LLM prompt copilot returned invalid JSON") from exc
    parsed["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    return parsed


def _with_common_shape(result: dict[str, Any], req: EnhanceRequest, skill: AssistantSkill, timeline: list[dict[str, str]]) -> dict[str, Any]:
    input_summary = dict(result.get("input_summary") or {})
    input_summary["display_language"] = _display_language(req, req.prompt)
    input_summary["media_type"] = input_summary.get("media_type") or infer_media_type(req.prompt, req.media_type)
    if "route" not in result or "suggested_params" not in result:
        route = _route_summary(req, {**result, "input_summary": input_summary})
        result["route"] = {key: value for key, value in route.items() if key != "suggested_params"}
        result["suggested_params"] = route["suggested_params"]
    return {
        **result,
        "input_summary": input_summary,
        "skill": skill.summary(),
        "timeline": timeline,
    }


async def build_prompt_copilot(req: EnhanceRequest) -> dict[str, Any]:
    local = enhance_prompt(req)
    media_type = str(local.get("input_summary", {}).get("media_type") or infer_media_type(req.prompt, req.media_type))
    language = _display_language(req, req.prompt)
    skill = select_prompt_skill(media_type)
    timeline = [
        skill_event(skill),
        _event(language, "local_prompt_enhancer", f"已准备 {media_type} 的本地安全回退建议", f"prepared safe fallback for {media_type}"),
    ]
    if not local["can_apply"] or not assistant_enabled() or not _llm_configured():
        local["assistant_status"] = {"mode": "local_fallback", "llm_used": False}
        return _with_common_shape(local, req, skill, timeline)
    try:
        raw = await call_llm_for_prompt_copilot(req, skill, local)
        llm_result = _normalize_llm_result(raw, local, req)
        if not llm_result["can_apply"]:
            timeline.append(safe_tool_event("llm_prompt_copilot", llm_result["warnings"][0], status="fallback"))
            llm_result["assistant_status"] = {"mode": "llm_fallback", "llm_used": False}
            return _with_common_shape(llm_result, req, skill, timeline)
        elapsed = raw.get("elapsed_ms")
        summary = "LLM 已生成提示词建议" if language == "zh" else "LLM generated prompt suggestion"
        if elapsed is not None:
            summary = f"{summary}，耗时 {int(elapsed)}ms" if language == "zh" else f"{summary} in {int(elapsed)}ms"
        timeline.append(safe_tool_event("llm_prompt_copilot", summary))
        llm_result["assistant_status"] = {"mode": "llm", "llm_used": True}
        return _with_common_shape(llm_result, req, skill, timeline)
    except Exception:
        summary = ("没有收到保留原意的可用模型提示词，已改用本地草稿。可在小助手设置里测试连接。"
                   if language == "zh" else "No usable prompt was returned. Review this local draft or test the connection in Assistant settings.")
        local["warnings"] = [*local["warnings"], summary]
        timeline.append(safe_tool_event("llm_prompt_copilot", summary, status="fallback"))
        local["assistant_status"] = {"mode": "llm_fallback", "llm_used": False}
        return _with_common_shape(local, req, skill, timeline)
