"""Agnes AI 视频适配器。 

这个文件只处理视频接口，主网关保持图片生成为主。
新增视频模型时，优先改这里，不要把视频逻辑继续堆进 gateway.py。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx

from ..providers.errors import (
    BackendUnavailable,
    ProviderAuthError,
    ProviderProtocolError,
    ProviderQueueFull,
    ProviderTaskFailed,
    ProviderTimeout,
)
from ..providers.http import normalize_http_status, provider_client, request_with_provider_errors, safe_json_response
from ..providers.parsers import require_mapping
from ..providers.runtime_config import ResolvedProviderRuntimeConfig
from ..media_execution_scope import current_execution_scope, require_execution_target
from ..reference_images import validate_gateway_image_reference
from ..schemas import VideoRequest
from ..security import validate_provider_external_id, validate_task_id
from ..video_delivery import COMPLETED_PROVIDER_STATUSES, VideoDeliveryPending, remote_output_url, video_result_state
from ..video_models import agnes_video_profile, is_agnes_video_modern
from ..providers.reference_delivery import BASE64, PUBLIC_URL, RELAY_REQUIRED, prepare_builtin_reference
from ..providers.reference_relay import prepare_reference_with_configured_relay


def _receipt_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return validate_provider_external_id(value)
    except ValueError:
        return None


def _has_submit_receipt(data: Any) -> bool:
    """任何看似任务回执的字段都阻止把提交归类为明确未受理。"""
    if not isinstance(data, dict):
        return False
    sources = (data, data.get("data"), data.get("error"))
    return any(isinstance(source, dict) and any(source.get(key) for key in
               ("video_id", "task_id", "id")) for source in sources)


def _submit_business_code(data: Any) -> str | None:
    """只识别有明确语义的业务码，不传播渠道响应的任意内容。"""
    if isinstance(data, dict):
        for source in (data, data.get("error")):
            if isinstance(source, dict) and source.get("code") in ("video_queue_full", "model_not_found"):
                return source["code"]
    return None


def _unresolved_receipt(status_code: int | None = None) -> BackendUnavailable:
    status = f" HTTP {status_code}" if status_code is not None else ""
    error = BackendUnavailable(f"agnes_video submit:{status} receipt present but query identity unresolved",
                               status_code=status_code, error_category="video_receipt_unresolved")
    error.request_committed = True
    return error


class AgnesVideoError(BackendUnavailable):
    """Agnes 视频接口错误。"""



class AgnesVideoProvider:
    """Agnes AI 视频提供者。"""

    name = "agnes_video"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        timeout: float = 60,
        max_poll_time: int = 600,
        poll_interval: float = 5,
        runtime_config_resolver: Callable[[str], ResolvedProviderRuntimeConfig] | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_poll_time = max_poll_time
        self.poll_interval = poll_interval
        self.runtime_config_resolver = runtime_config_resolver

    def _credentials(self) -> tuple[str, str]:
        scope = current_execution_scope()
        if scope is not None:
            runtime = scope.runtime(self.name)
            return runtime.api_key, runtime.base_url
        if self.runtime_config_resolver is None:
            return self.api_key, self.base_url
        runtime = self.runtime_config_resolver(self.name)
        return runtime.api_key, runtime.base_url

    def health(self) -> dict[str, Any]:
        api_key, base_url = self._credentials()
        return {
            "configured": bool(api_key),
            "base_url": base_url,
            "max_poll_time": self.max_poll_time,
            "poll_interval": self.poll_interval,
        }

    @staticmethod
    def _materialize_image_payload(value: str | None) -> str:
        safe_reference = validate_gateway_image_reference(value)
        decision = prepare_builtin_reference("agnes_video", safe_reference, model="agnes-video-v2.0")
        if decision.kind != BASE64:
            raise ValueError("reference image cannot be delivered as base64")
        return decision.value

    def build_payload(self, req: VideoRequest) -> dict[str, Any]:
        if is_agnes_video_modern(req.model):
            return self._build_modern_payload(req)

        payload: dict[str, Any] = {
            "model": req.model,
            "prompt": req.prompt,
            "height": req.height,
            "width": req.width,
            "num_frames": req.num_frames,
            "frame_rate": req.frame_rate,
        }

        if req.image:
            payload["image"] = self._materialize_image_payload(req.image)

        if req.images:
            payload.setdefault("extra_body", {})["image"] = [
                self._materialize_image_payload(image) for image in req.images
            ]
            if req.mode:
                payload["extra_body"]["mode"] = req.mode

        if req.negative_prompt:
            payload["negative_prompt"] = req.negative_prompt
        if req.seed is not None:
            payload["seed"] = req.seed
        if req.num_inference_steps is not None:
            payload["num_inference_steps"] = req.num_inference_steps

        if req.extra_body:
            payload.setdefault("extra_body", {}).update(req.extra_body)

        return payload

    @staticmethod
    def _public_media_url(value: str | None, model: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Agnes Video 2.5 reference URL is required")
        decision = prepare_builtin_reference("agnes_video", value, model=model)
        if decision.kind == PUBLIC_URL:
            return decision.value
        if decision.kind == RELAY_REQUIRED:
            raise ValueError("Agnes Video 2.5 local reference requires a configured reference relay")
        raise ValueError("Agnes Video 2.5 reference delivery is not supported")

    def _build_modern_payload(self, req: VideoRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": agnes_video_profile(req.model).model,
            "prompt": req.prompt,
            "seconds": str(req.seconds or "5"),
            "mode": str(req.mode or "text"),
            "size": str(req.size or "720P"),
            "aspect_ratio": str(req.aspect_ratio or "16:9"),
        }
        if req.seed is not None:
            payload["seed"] = req.seed

        if req.mode == "keyframe":
            if req.first_frame:
                payload["first_frame"] = self._public_media_url(req.first_frame, req.model)
            if req.last_frame:
                payload["last_frame"] = self._public_media_url(req.last_frame, req.model)
        elif req.mode == "reference":
            references = ([req.image] if req.image else []) + list(req.images or [])
            if references:
                payload["images"] = [self._public_media_url(item, req.model) for item in references]
            if req.audios:
                payload["audios"] = list(req.audios)
            if req.videos:
                payload["videos"] = [item.model_dump() for item in req.videos]

        return payload

    async def _prepare_runtime_request(self, req: VideoRequest) -> VideoRequest:
        if not is_agnes_video_modern(req.model):
            return req
        updates: dict[str, Any] = {}
        for field in ("first_frame", "last_frame", "image", "images"):
            current = getattr(req, field, None)
            if current is None:
                continue
            values = current if isinstance(current, list) else [current]
            prepared: list[str] = []
            for value in values:
                if not isinstance(value, str) or not value.strip():
                    continue
                decision = await prepare_reference_with_configured_relay(
                    self.name, value, model=req.model
                )
                if decision.kind != PUBLIC_URL:
                    raise ValueError("Agnes Video 2.5 reference could not be published as a public URL")
                prepared.append(decision.value)
            if isinstance(current, list):
                updates[field] = prepared
            elif prepared:
                updates[field] = prepared[0]
        return req.model_copy(update=updates) if updates else req

    async def submit_task(self, req: VideoRequest) -> dict[str, Any]:
        api_key, base_url = self._credentials()
        if not api_key:
            raise ProviderAuthError("agnes_video submit failed: auth")

        req = await self._prepare_runtime_request(req)
        payload = self.build_payload(req)
        data = await self._request_json(
            "POST",
            f"{base_url}/videos",
            operation="submit",
            json=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )

        return self.normalize_submit(data, model_name=req.model)

    async def poll_task(self, task_id: str, model_name: str | None = None) -> dict[str, Any]:
        require_execution_target('agnes_video', model_name, operation='followup')
        api_key, base_url = self._credentials()
        if not api_key:
            raise ProviderAuthError("agnes_video poll failed: auth")

        external_id = validate_provider_external_id(task_id)
        api_root = base_url[:-3] if base_url.endswith("/v1") else base_url
        params = {"video_id": external_id}
        if is_agnes_video_modern(model_name):
            params["model_name"] = agnes_video_profile(model_name).model
        try:
            data = await self._request_json(
                "GET",
                f"{api_root}/agnesapi",
                operation="poll",
                params=params,
                headers={"Authorization": f"Bearer {api_key}"},
            )
        except BackendUnavailable as exc:
            if is_agnes_video_modern(model_name) or exc.status_code not in {400, 404, 405, 422}:
                raise
            try:
                legacy_task_id = validate_task_id(external_id)
            except ValueError:
                raise exc from None
            data = await self._request_json(
                "GET",
                f"{base_url}/videos/{legacy_task_id}",
                operation="poll_legacy",
                headers={"Authorization": f"Bearer {api_key}"},
            )

        return self.normalize_poll(data, external_id, model_name=model_name)

    async def generate_video(self, req: VideoRequest) -> dict[str, Any]:
        submit = await self.submit_task(req)
        task_id = submit.get("video_id") if is_agnes_video_modern(req.model) else submit.get("task_id")
        if not task_id:
            raise ProviderProtocolError("agnes_video submit failed: missing task_id")

        return await self.wait_for_video(task_id, model_name=req.model)

    async def wait_for_video(self, task_id: str, *, model_name: str) -> dict[str, Any]:
        """等待已受理的原任务；供旧便捷方法和有来源的即时入口共用，不再次提交。"""
        task_id = validate_provider_external_id(task_id)

        deadline = time.time() + self.max_poll_time
        while time.time() < deadline:
            await asyncio.sleep(self.poll_interval)
            require_execution_target('agnes_video', model_name, operation='followup')
            result = await self.poll_task(task_id, model_name=model_name)
            status = str(result.get("status", "")).lower()
            decision = video_result_state(status, result.get("video_url"))
            if decision == "completed":
                return result
            if decision == "output_pending":
                raise VideoDeliveryPending(status)
            if decision == "failed":
                safe_status = str(status or "unknown")[:64]
                raise ProviderTaskFailed(f"agnes_video task failed: {safe_status}", provider_status=safe_status)

        raise ProviderTimeout("agnes_video poll failed: timeout")

    async def _request_json(self, method: str, url: str, *, operation: str, **kwargs: Any) -> dict[str, Any]:
        if operation == "submit":
            # 这里只等任务号。单进程本地队列不能把整个生成时限耗在提交回执上。
            limit = min(self.timeout, 45.0)
            try:
                async with asyncio.timeout(limit):
                    return await self._read_json(method, url, operation=operation, timeout=limit, **kwargs)
            except TimeoutError:
                raise ProviderTimeout("agnes_video submit failed: timeout") from None
        return await self._read_json(method, url, operation=operation, timeout=self.timeout, **kwargs)

    async def _read_json(self, method: str, url: str, *, operation: str, timeout: float, **kwargs: Any) -> dict[str, Any]:
        # 提交响应可能携带回执；先分类，不把带回执的 4xx/5xx 当作可安全重投。
        statuses = range(200, 600) if operation == "submit" else (200, 201, 202)
        async with provider_client(timeout=timeout, provider_id=self.name) as client:
            response = await request_with_provider_errors(
                client,
                method,
                url,
                provider=self.name,
                operation=operation,
                ok_statuses=statuses,
                **kwargs,
            )
        if operation == "submit" and response.status_code not in (200, 201, 202):
            try:
                body = safe_json_response(response, provider=self.name, operation=operation)
            except ProviderProtocolError:
                body = None
            if _has_submit_receipt(body):
                raise _unresolved_receipt(response.status_code)
            code = _submit_business_code(body)
            if response.status_code == 503 and code == "video_queue_full":
                raise ProviderQueueFull("Agnes video queue is full", status_code=response.status_code)
            if code == "model_not_found" and response.status_code in (404, 503):
                raise BackendUnavailable("agnes_video submit: model_not_found",
                                         status_code=response.status_code, error_category="model_unavailable")
            raise normalize_http_status(response, provider=self.name, operation=operation)
        return require_mapping(
            safe_json_response(response, provider=self.name, operation=operation),
            provider=self.name,
            operation=operation,
        )

    @staticmethod
    def normalize_submit(data: dict[str, Any], model_name: str | None = None) -> dict[str, Any]:
        video_id = _receipt_id(data.get("video_id"))
        provider_task_id = _receipt_id(data.get("task_id")) or _receipt_id(data.get("id"))
        normalized: dict[str, Any] = {"status": str(data.get("status") or "queued")[:64]}
        if is_agnes_video_modern(model_name):
            # task_id/id identify the async task; only video_id can query /agnesapi.
            if not video_id:
                if _has_submit_receipt(data):
                    raise _unresolved_receipt()
                raise ProviderProtocolError("agnes_video submit: missing video_id")
            normalized["video_id"] = video_id
            if provider_task_id:
                normalized["task_id"] = provider_task_id
        else:
            # Preserve the historical v2.0 normalized query identity for legacy clients/jobs.
            if video_id or provider_task_id:
                normalized["task_id"] = video_id or provider_task_id
        return normalized

    @staticmethod
    def normalize_poll(data: dict[str, Any], task_id: str, model_name: str | None = None) -> dict[str, Any]:
        data = {key: value for key, value in data.items()
                if key not in {"local_path", "localized", "remote_video_url", "localize_error"}}
        # Downstream jobs and old endpoints identify the original polling receipt, not a
        # response's possibly different task id or remix source.
        modern = is_agnes_video_modern(model_name)
        from ..video_delivery import check_poll_receipt
        # Modern task_id/id are submission IDs, distinct from video_id.
        check_poll_receipt(data.get("video_id"), task_id)
        if not modern:
            check_poll_receipt(data.get("task_id"), task_id)
        data["task_id"] = task_id
        metadata = data.get("metadata")
        metadata_url = metadata.get("url") if isinstance(metadata, dict) else None
        status = str(data.get("status") or "").lower()
        completed = status in COMPLETED_PROVIDER_STATUSES
        if modern:
            # Only the official terminal success state may expose the video URL.
            if completed and status != "completed":
                raise ProviderProtocolError("agnes_video poll: unexpected completion status")
            video_url = remote_output_url(data.get("url")) if status == "completed" else None
            if status == "completed" and not video_url:
                raise ProviderProtocolError("agnes_video poll: completed response has no valid output url")
        else:
            # Legacy providers used multiple result fields. A remix source id is never an output.
            video_url = next((url for candidate in (data.get("url"), data.get("video_url"),
                             data.get("output_url"), metadata_url) if (url := remote_output_url(candidate))), None)
            if not status and video_url:
                data["status"] = "completed"
            elif status and not completed:
                video_url = None
        if video_url:
            data["video_url"] = video_url
        else:
            data.pop("video_url", None)
        return data
