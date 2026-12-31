"""Selection and recommendation are different facts: only the user selects a target."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from ..model_routes import InvalidModelSelector, resolve_catalog_selection, resolve_recommendation
from ..repositories.settings import get_custom_provider
from ..routing import choose_image_model, infer_media_type, infer_video_input_mode
from ..schemas import AssistantRequest
from ..providers.catalog.schema import ModelCatalogEntry
from ..providers.catalog.validation import CatalogOperationValidationError, image_operation_for_request
from ..video_models import agnes_video_profile


NO_MODEL_HINT = object()


def explicit_selection(req: AssistantRequest) -> str:
    value = (req.context or {}).get("selected_model")
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise InvalidModelSelector("Invalid selected_model; use an image or video model from the catalog.")
    return value.strip()


def plan_media_type(req: AssistantRequest, advised: Any = None) -> str:
    """An explicit model's media type precedes heuristics and LLM classification."""
    if req.media_type != "auto":
        return req.media_type
    selector = explicit_selection(req)
    if selector:
        if selector.startswith("custom:"):
            return "image"  # Verified against registered connections by image_selection below.
        kinds = [kind for kind in ("image", "video") if resolve_catalog_selection(selector, kind)]
        if len(kinds) != 1:
            raise InvalidModelSelector("Unknown or ambiguous selected_model; choose a catalog model and media type.")
        return kinds[0]
    if req.reference_context:
        return "video" if req.reference_context.operation.endswith("_video") else "image"
    return advised if advised in ("image", "video") else infer_media_type(req.prompt, "auto")


def reference_plan_payload(req: AssistantRequest) -> dict[str, Any]:
    """Send only bounded counts/roles, never URLs, file names or media bodies."""
    if req.reference_context:
        context = req.reference_context.model_dump(exclude_none=True)
        context["roles"] = {role: count for role, count in context["roles"].items() if count}
        return {"reference_context": context}
    return {
        "reference_count": len(req.images or []),
        "image_roles": [r["role"] for r in (req.image_roles or []) if r.get("role") in
                        {"first_frame", "last_frame", "reference", "subject", "mask"}][:32],
    }


def video_input_mode(req: AssistantRequest) -> str:
    if not req.reference_context:
        return infer_video_input_mode(req.prompt, req.images)
    roles = req.reference_context.roles
    mode = req.reference_context.mode
    if mode == "text" or (mode is None and req.reference_context.operation == "text_to_video"):
        return "t2v"
    if mode == "keyframe" or (mode is None and (roles.get("first_frame") or roles.get("last_frame"))):
        if roles.get("last_frame") and not roles.get("first_frame"):
            return "last_frame"
        return "first_last_frame" if roles.get("last_frame") else "first_frame"
    return "reference"


def _image_reference_match(entry: ModelCatalogEntry, operation: str, roles: dict[str, int]) -> bool:
    # Reuse canonical auto/edit/generate selection with placeholders only.
    # Format, storage and transport verification belong to actual admission.
    requested = {"image_edit": "edit", "text_to_image": "generate", "image_to_image": "auto"}[operation]
    metadata = {"operation": requested, **{role: ["placeholder"] * count for role, count in roles.items()}}
    try:
        effective = image_operation_for_request(metadata, entry)
    except CatalogOperationValidationError:
        return False
    if not entry.capabilities.get(effective) or (operation == "image_to_image" and effective == "text_to_image"):
        return False
    spec = entry.operations.get(effective)
    if not spec or not spec.supported:
        return not roles and effective == "text_to_image"
    supported = {role for ref in spec.refs for role in ref.roles}
    if roles.keys() - supported:
        return False
    if roles.get("image", 0) > 1 or ("mask" in roles and "markup" in roles):
        return False
    if roles.get("markup") and not roles.get("image"):
        return False
    for ref in spec.refs:
        count = sum(roles.get(role, 0) for role in ref.roles)
        if (ref.required and not count) or (ref.max_total is not None and count > ref.max_total):
            return False
    return True


def _video_reference_match(entry: ModelCatalogEntry, operation: str, roles: dict[str, int], mode: str) -> bool:
    if not entry.capabilities.get(operation):
        return False
    spec = entry.param_specs.get("mode")
    if spec and spec.enum_values and mode not in spec.enum_values:
        return False
    if mode == "text":
        return operation == "text_to_video" and not roles
    if operation != "image_to_video" or not roles:
        return False
    allowed = {"first_frame", "last_frame"} if mode == "keyframe" else {"images", "audios", "videos"}
    if roles.keys() - allowed or roles.keys() - set(entry.ref_input_spec.roles):
        return False
    if roles.get("first_frame", 0) > 1 or roles.get("last_frame", 0) > 1:
        return False
    # The queued Pollinations keyframe contract requires a first frame, even
    # though last_frame is declared as an optional role.
    if entry.provider == "pollinations" and mode == "keyframe" and not roles.get("first_frame"):
        return False
    profile = agnes_video_profile(entry.provider_model) if entry.provider == "agnes_video" else None
    if profile and mode == "reference" and any(
        roles.get(role, 0) > maximum for role, maximum in (
            ("images", profile.max_images), ("audios", profile.max_audios), ("videos", profile.max_videos))):
        return False
    limit = entry.ref_input_spec.max_total
    return limit is None or sum(roles.values()) <= limit


def matches_requested_references(req: AssistantRequest, entry: ModelCatalogEntry) -> bool:
    """Declared capability check for both the advertised options and returned hints."""
    context = req.reference_context
    if context is None:
        # Preserve the original API shape; old video calls infer roles from text.
        if entry.media_type == "image" and req.images:
            # Historical reference lists are unbounded in the old API. Avoid
            # making an equally large placeholder list during planning.
            return len(req.images) <= 32 and _image_reference_match(
                entry, "image_to_image", {"reference_images": len(req.images)})
        return True
    roles = {role: count for role, count in context.roles.items() if count}
    if entry.media_type == "video":
        if not context.operation.endswith("_video"):
            return False
        mode = {"t2v": "text", "first_frame": "keyframe", "first_last_frame": "keyframe",
                "last_frame": "keyframe", "reference": "reference"}[video_input_mode(req)]
        return _video_reference_match(entry, context.operation, roles, mode)
    if context.operation.endswith("_video"):
        return False
    return _image_reference_match(entry, context.operation, roles)


def reference_warning(req: AssistantRequest) -> str:
    zh = req.language == "zh" or (req.language == "auto" and any("\u4e00" <= c <= "\u9fff" for c in req.prompt))
    return ("当前型号与所选操作、素材角色或数量不完全匹配，请检查参考素材或自行选择兼容型号；未替你切换。"
            if zh else "The selected model does not match the current operation or reference roles/counts. Review the inputs or select a compatible model; no switch was made.")


def image_selection(req: AssistantRequest, suggested: Any, *, allow_paid: bool, allow_agnes: bool) -> dict[str, Any]:
    def permitted(provider: str) -> bool:
        return (provider != "openai_image" or allow_paid) and (provider != "agnes_image" or allow_agnes)

    selected = explicit_selection(req)
    provider = None
    warnings = []
    if selected.startswith("custom:"):
        try:
            connection = get_custom_provider(selected.removeprefix("custom:"), include_secret=False)
        except (ValueError, HTTPException):
            connection = None
        if not connection:
            raise InvalidModelSelector("Unknown custom image connection; check the selection.")
        selected = f"custom:{connection['id']}"
        provider = selected
        if req.reference_context:
            zh = req.language == "zh" or (req.language == "auto" and any("\u4e00" <= c <= "\u9fff" for c in req.prompt))
            warnings.append("自定义渠道的参考素材能力未通过内置模型目录核验，请核对当前操作和素材。" if zh
                            else "The custom connection's reference capabilities are not verified by the built-in catalog; review the operation and inputs.")
    elif selected:
        entry = resolve_catalog_selection(selected, "image")
        if not entry:
            raise InvalidModelSelector("Unknown or ambiguous image selection; choose a catalog ID or provider::model.")
        provider = entry.provider
        if not matches_requested_references(req, entry):
            warnings.append(reference_warning(req))
    if provider and not permitted(provider):
        raise InvalidModelSelector("This image selection is disabled by the assistant policy; no substitute was selected.")

    hint = choose_image_model(req.prompt) if suggested is NO_MODEL_HINT else suggested
    entry = resolve_recommendation(hint, "image") if isinstance(hint, str) else None
    if entry and (not permitted(entry.provider) or "legacy" in entry.tags or
                  not matches_requested_references(req, entry)):
        entry = None
        if not selected and req.reference_context:
            warnings.append("未找到与当前素材及操作匹配的建议型号，请核对后手动选择。" if req.language == "zh" or
                            (req.language == "auto" and any("\u4e00" <= c <= "\u9fff" for c in req.prompt))
                            else "No suggested model matches the current operation and inputs. Review and choose a compatible model manually.")
    advice = {"model": entry.id, "provider": entry.provider} if entry else None
    # Keep the user's exact accepted selector, including scoped aliases. Without one the
    # legacy route fields continue to describe a suggestion, never a submitted generation.
    return {
        "model": selected or (advice["model"] if advice else None),
        "provider": provider or (advice["provider"] if advice else None),
        "selection_source": "user" if selected else "recommendation" if advice else "default_chain",
        "recommendation": advice,
        "warnings": warnings,
    }
