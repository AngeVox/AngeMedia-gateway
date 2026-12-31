"""SSRF-safe, replay-aware video localization boundary."""
from __future__ import annotations

from ..media_filenames import stable_filename
from ..video_container import InvalidVideoContainer, validate_video_file
from ..video_delivery import check_poll_receipt
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from pathlib import Path
from urllib.parse import urlparse

from .. import config as C
from ..media import localize_video_result
from ..security import validate_provider_external_id, validate_public_http_url
from .generation_assets import generated_output_file
from .video_file_proof import prepare_video_file
from .video_execution import VideoPollResult

_VIDEO_EXTENSIONS = frozenset({".mp4", ".webm", ".mov", ".mkv"})
TRUSTED_VIDEO_OUTPUT_HOSTS = frozenset({"platform-outputs.agnes-ai.space"})


class VideoResultMissingUrl(ValueError):
    """Provider reported completion without a usable result URL."""


@dataclass(frozen=True)
class VideoAssetImportResult:
    result: dict[str, Any]
    duration_ms: int


class VideoAssetImportService:
    def __init__(
        self,
        *,
        localize_video_result_func: Callable[..., Awaitable[dict[str, Any]]] = localize_video_result,
        validate_public_url_func: Callable[[str], str] = validate_public_http_url,
    ) -> None:
        self.localize_video_result_func = localize_video_result_func
        self.validate_public_url_func = validate_public_url_func
        # Per call, not per filename: keep the existing importer interface for
        # adapters while allowing a worker to pin the file it is registering.
        self._registration_check = ContextVar("video_import_check", default=None)

    def _existing_result(self, storage_id: str, task_id: str, status: str, validate) -> dict[str, Any] | None:
        for ext in sorted(_VIDEO_EXTENSIONS):
            path = C.OUTPUT_DIR / stable_filename("video_agnes", "", ext, stable_id=storage_id)
            safe_path = generated_output_file(str(path))
            if safe_path is None:
                continue
            try:
                validate(safe_path)
            except (OSError, InvalidVideoContainer):
                continue
            return {
                "task_id": task_id,
                "status": status,
                "video_url": f"{C.PUBLIC_BASE_URL}/generated/{safe_path.name}",
                "local_path": str(safe_path),
                "localized": True,
            }
        return None

    async def import_for_registration(self, task_id, poll_result, *, storage_id, job_id, resources):
        """Keep the validated handle through the local commit, never across requests."""
        proof = None

        def prepare(path):
            nonlocal proof
            proof = resources.enter_context(prepare_video_file(path, job_id=job_id))

        token = self._registration_check.set(prepare)
        try:
            imported = await self.import_completed(task_id, poll_result, storage_id=storage_id)
        finally:
            self._registration_check.reset(token)
        # A custom importer may return a different file after invoking the base importer.
        path = imported.result["local_path"]
        if proof is None or proof.path != Path(path).absolute():
            prepare(path)
        else:
            proof.require_current(path, job_id=job_id)
        return imported, proof

    async def import_completed(
        self,
        task_id: str,
        poll_result: VideoPollResult,
        *, storage_id: str | None = None,
    ) -> VideoAssetImportResult:
        validate = self._registration_check.get() or validate_video_file
        safe_task_id = validate_provider_external_id(task_id)
        check_poll_receipt(poll_result.task_id, safe_task_id)
        existing = self._existing_result(storage_id, safe_task_id, poll_result.provider_status, validate) if storage_id else None
        if existing is not None:
            return VideoAssetImportResult(existing, poll_result.duration_ms)

        remote_url = str(poll_result.video_url or "").strip()
        if not remote_url:
            raise VideoResultMissingUrl("completed video result is missing a URL")
        parsed = urlparse(remote_url)
        if (
            parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("video result URL is not safe for queued import")
        if (urlparse(remote_url).hostname or "").lower() not in TRUSTED_VIDEO_OUTPUT_HOSTS:
            self.validate_public_url_func(remote_url)
        localized = await self.localize_video_result_func(
            {
                "task_id": safe_task_id,
                "status": poll_result.provider_status,
                "video_url": remote_url,
                "duration_ms": poll_result.duration_ms,
            },
            force=True,
            storage_id=storage_id,
            trusted_hosts=TRUSTED_VIDEO_OUTPUT_HOSTS,
        )
        local_path = str(localized.get("local_path") or "")
        safe_file = generated_output_file(local_path)
        local_url = str(localized.get("video_url") or "")
        local_parsed = urlparse(local_url)
        if (
            localized.get("localized") is not True
            or safe_file is None
            or not local_parsed.path.startswith("/generated/")
            or local_parsed.query
            or local_parsed.fragment
        ):
            raise RuntimeError("video result could not be safely localized")
        validate(safe_file)
        result = {
            "task_id": safe_task_id,
            "status": poll_result.provider_status,
            "video_url": f"{C.PUBLIC_BASE_URL}/generated/{safe_file.name}",
            "local_path": str(safe_file),
            "localized": True,
            "duration_ms": poll_result.duration_ms,
        }
        return VideoAssetImportResult(result=result, duration_ms=poll_result.duration_ms)
