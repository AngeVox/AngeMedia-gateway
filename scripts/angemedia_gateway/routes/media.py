"""媒体生成、模型列表路由。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from .catalog_context import prefetch_catalog
from ..model_routes import InvalidModelSelector
from ..providers.errors import BackendUnavailable, RateLimited
from ..routing import image_aliases, build_route_response
from ..schemas import EnhanceRequest, ImageRequest, RouteRequest, VideoRequest
from ..security import redact_secret_text
from ..error_diagnostics import classify_provider_error
from ..services.media_service import (
    CustomProviderNotFound,
    ImageProvidersFailed,
    MediaService,
    NoImageProviderAvailable,
    InvalidVideoReference,
    VideoProviderDisabled,
)
from ..services.image_generation import InvalidImageRequest
from ..services.image_dispatch import ImageDispatchFailure, image_failure_diagnostic
from ..services.public_image_submission import generate_public_image_once
from ..services.video_job_refresh import VideoJobRefreshError
from ..repositories.jobs import AmbiguousExternalTaskIdError
from ..services.prompt_enhancer import enhance_prompt
from ..repositories.settings import public_model_configuration
from ..runtime import require_auth

log = logging.getLogger("angemedia-gateway")
router = APIRouter()
media_service = MediaService()
_VIDEO_FAILURE_MESSAGE = 'Agnes AI 视频生成失败'



async def _create_image_response(req: ImageRequest) -> dict[str, Any]:
    try:
        return await media_service.create_image(req)
    except InvalidImageRequest as exc:
        raise HTTPException(status_code=400, detail={"message": str(exc), "code": "invalid_image_request"}) from None
    except CustomProviderNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except NoImageProviderAvailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except RateLimited as exc:
        diagnostic = image_failure_diagnostic(exc)
        raise HTTPException(status_code=429, detail={"message": str(exc), **diagnostic} if diagnostic else str(exc)) from None
    except ImageProvidersFailed as exc:
        diagnostic = image_failure_diagnostic(exc) or classify_provider_error("; ".join(exc.errors))
        raise HTTPException(status_code=502, detail={"message": "all image providers failed", **diagnostic}) from None
    except ImageDispatchFailure as exc:
        detail = {'code': exc.code, 'message': str(exc), **exc.diagnostic}
        if exc.job_id:
            detail['job_id'] = exc.job_id
        raise HTTPException(status_code=502, detail=detail) from None
    except BackendUnavailable as exc:
        if diagnostic := image_failure_diagnostic(exc):
            raise HTTPException(status_code=502, detail={"message": "provider unavailable", **diagnostic}) from None
        error_msg = redact_secret_text(str(exc))[:500]
        classification = classify_provider_error(error_msg)
        raise HTTPException(
            status_code=502,
            detail={
                "message": "provider unavailable",
                "error_category": classification["error_category"],
                "human_hint": classification["human_hint"],
                "retryable": classification["retryable"],
                "gateway_stage": classification["gateway_stage"],
            }
        ) from None


async def _create_video_response(req: VideoRequest) -> dict[str, Any]:
    try:
        return await media_service.create_video(req)
    except VideoJobRefreshError as exc:
        detail = {'message': _VIDEO_FAILURE_MESSAGE, **exc.detail} if isinstance(exc.detail, dict) else exc.detail
        raise HTTPException(status_code=exc.status_code, detail=detail) from None
    except InvalidVideoReference as exc:
        raise HTTPException(
            status_code=400,
            detail={"message": str(exc), "code": "invalid_video_reference"},
        ) from None
    except VideoProviderDisabled as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except Exception as exc:
        log.warning("Agnes AI 视频生成失败: error_type=%s", type(exc).__name__)
        classification = classify_provider_error(redact_secret_text(str(exc))[:500])
        raise HTTPException(
            status_code=502,
            detail={
                "message": _VIDEO_FAILURE_MESSAGE,
                "error_category": classification["error_category"],
                "human_hint": classification["human_hint"],
                "retryable": classification["retryable"],
                "gateway_stage": classification["gateway_stage"],
            },
        ) from None


async def _get_video_response(task_id: str) -> dict[str, Any]:
    try:
        return await media_service.get_video(task_id)
    except VideoJobRefreshError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
    except AmbiguousExternalTaskIdError:
        raise HTTPException(status_code=409, detail={'code': 'video_task_identity_ambiguous'}) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:
        log.warning("Agnes AI 视频任务查询失败: error_type=%s", type(exc).__name__)
        classification = classify_provider_error(redact_secret_text(str(exc))[:500])
        raise HTTPException(
            status_code=502,
            detail={
                "message": "Agnes AI 视频任务查询失败",
                "error_category": classification["error_category"],
                "human_hint": classification["human_hint"],
                "retryable": classification["retryable"],
                "gateway_stage": classification["gateway_stage"],
            },
        ) from None


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/v1/models", dependencies=[Depends(require_auth), Depends(prefetch_catalog)])
def list_models() -> dict[str, Any]:
    aliases = image_aliases()
    enabled, custom = public_model_configuration({target.provider for target in aliases.values()})
    data = [
        {"id": name, "object": "model", "owned_by": target.provider, "enabled": True}
        for name, target in aliases.items()
        if target.provider in enabled and target.provider != "pollinations"
    ]
    for provider in custom:
        data.append({
            "id": f"custom:{provider['id']}", "object": "model", "owned_by": "custom_provider",
            "display_name": provider["name"], "default_model": provider["default_model"],
        })
    return {"object": "list", "data": data}


@router.post("/v1/media/route", dependencies=[Depends(require_auth), Depends(prefetch_catalog)])
async def route_media(req: RouteRequest) -> dict[str, Any]:
    try:
        return build_route_response(req)
    except InvalidModelSelector as exc:
        raise HTTPException(status_code=400, detail={"message": str(exc), "code": "invalid_model_selector"}) from None


@router.post("/v1/prompt/enhance", dependencies=[Depends(require_auth)])
async def enhance_media_prompt(req: EnhanceRequest) -> dict[str, Any]:
    return enhance_prompt(req)


@router.post("/v1/images/generations", dependencies=[Depends(require_auth), Depends(prefetch_catalog)])
async def create_image(req: ImageRequest, request: Request) -> dict[str, Any]:
    keys = request.headers.getlist("Idempotency-Key")
    if not keys:
        return await _create_image_response(req)
    if len(keys) != 1:
        raise HTTPException(status_code=400, detail={'code': 'invalid_image_idempotency_key'})
    return await generate_public_image_once(req, principal=getattr(request.state, 'gateway_principal', None),
                                            raw_key=keys[0], generate=_create_image_response)


@router.post("/v1/videos", dependencies=[Depends(require_auth), Depends(prefetch_catalog)])
async def create_video(req: VideoRequest) -> dict[str, Any]:
    return await _create_video_response(req)


@router.get("/v1/videos/{task_id}", dependencies=[Depends(require_auth)])
async def get_video(task_id: str) -> dict[str, Any]:
    return await _get_video_response(task_id)
