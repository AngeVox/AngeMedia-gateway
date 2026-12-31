"""Recommendation-only video planning; provider catalogs remain authoritative."""
from typing import Any

from ..model_routes import resolve_catalog_selection, resolve_recommendation
from ..routing import build_route_response
from ..video_route_params import video_image_limit, video_route_mode, video_route_params
from .plan_selection import explicit_selection, matches_requested_references, reference_warning, video_input_mode
from ..schemas import AssistantRequest, RouteRequest
from ..video_models import AGNES_VIDEO_V20_MODEL, agnes_video_profile


def video_plan_route(req: AssistantRequest, advice: dict[str, Any] | None = None) -> dict[str, Any]:
    advice = advice or {}
    zh = req.language == "zh" or (req.language == "auto" and any("\u4e00" <= c <= "\u9fff" for c in req.prompt))
    explicit = explicit_selection(req)
    candidate = advice.get("model")
    suggestion = resolve_recommendation(candidate, "video") if isinstance(candidate, str) else None
    if suggestion and not matches_requested_references(req, suggestion):
        suggestion = None
    entry = resolve_catalog_selection(explicit, "video") if explicit else suggestion
    input_mode = video_input_mode(req)
    result: dict[str, Any] = {
        "media_type": "video", "model": entry.provider_model if entry else None,
        "provider": entry.provider if entry else None, "input_mode": input_mode, "warnings": [],
    }
    if req.reference_context:
        result["selection_source"] = "user" if explicit else "recommendation" if suggestion else "default_chain"
        result["recommendation"] = {"model": suggestion.id, "provider": suggestion.provider} if suggestion else None
    if entry is None:
        if explicit:
            result["warnings"].append("所选型号不在可识别目录中，请手动确认；未切换型号。" if zh
                                      else "Unknown model selection; verify it manually. No substitution.")
        return result
    incompatible = bool(explicit and req.reference_context and not matches_requested_references(req, entry))
    if incompatible:
        result["warnings"].append(reference_warning(req))
        return result
    if entry.provider_model == AGNES_VIDEO_V20_MODEL and entry.provider == "agnes_video":
        # The legacy route defaults are only relevant for an explicit legacy selection.
        result.update(build_route_response(RouteRequest(prompt=req.prompt, media_type="video",
                      images=req.images, requested_model=entry.provider_model, size=req.size)))
        return result

    profile = agnes_video_profile(entry.provider_model) if entry.provider == "agnes_video" else None
    mode = video_route_mode(input_mode, profile, explicit_roles=bool(req.reference_context))
    allowed_refs = video_image_limit(entry, profile, mode)
    if req.reference_context is None and allowed_refs is not None and len(req.images or []) > allowed_refs:
        result["warnings"].append(
            f"所选型号最多支持 {allowed_refs} 张参考图；请调整参考，不会自动丢弃或改用其他型号。" if zh
            else f"At most {allowed_refs} reference images; review your references without dropping images or changing model.")
    params, unsupported_size = video_route_params(entry, size=req.size, mode=mode, advice=advice)
    result.update(params)
    if unsupported_size:
        result["warnings"].append("所选尺寸不受该型号支持；请自行选择。" if zh
                                  else "Selected size is unsupported; choose a supported size.")
    return result
