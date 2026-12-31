"""Explicit no-network fakes for the Docker compose queue smoke gate."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from .. import config as C
from ..helpers import now_iso
from ..schemas import ImageRequest, VideoRequest
from .image_execution import ImageExecutionPlan, ImageExecutionResult
from .video_asset_import import VideoAssetImportResult, VideoResultMissingUrl
from .video_execution import VideoPollResult, VideoSubmitResult

# Fully valid 1x1 PNG (the previous fixture contained a bad IDAT checksum).
_PNG_1X1 = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4'
    '890000000d4944415478da6364f8cf500f00038601805a347d6b0000000049454e44ae426082'
)
_SMOKE_MP4 = Path(__file__).with_name("fixtures") / "queue-smoke.mp4"


def _smoke_video_url(task_id: str) -> str:
    # A syntactically valid receipt for real delivery decisions. The reserved
    # .invalid suffix cannot identify a real provider; the fake import writes
    # a local fixture instead of issuing any outbound request.
    return f"https://queue-smoke.invalid/{task_id}.mp4"


def queue_smoke_enabled() -> bool:
    return os.getenv("QUEUE_SMOKE_FAKE_PROVIDERS", "").strip().lower() in {"1", "true", "yes", "on"}


def smoke_image_plan(req: ImageRequest) -> ImageExecutionPlan:
    model = str(req.model or "queue-smoke-image").strip() or "queue-smoke-image"
    return ImageExecutionPlan(mode="builtin", routes=(("queue_smoke", model),))


class FakeQueueSmokeImageExecutor:
    async def execute(self, req: ImageRequest, plan: ImageExecutionPlan) -> ImageExecutionResult:
        started_at = now_iso()
        started = time.perf_counter()
        C.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        filename = f"queue-smoke-image-{int(time.time() * 1000)}.png"
        path = C.OUTPUT_DIR / filename
        path.write_bytes(_PNG_1X1)
        model = plan.model or req.model or "queue-smoke-image"
        result = {
            "data": [{
                "url": f"{C.PUBLIC_BASE_URL}/generated/{filename}",
                "local_path": str(path),
            }],
            "provider": "queue_smoke",
            "model": model,
            "duration_ms": 1,
        }
        return ImageExecutionResult(
            result=result,
            provider="queue_smoke",
            model=model,
            request_model=req.model or "",
            input_mode="queue_smoke",
            duration_ms=max(1, int((time.perf_counter() - started) * 1000)),
            started_at=started_at,
        )


class FakeQueueSmokeVideoExecutor:
    async def submit(self, request: VideoRequest) -> VideoSubmitResult:
        return VideoSubmitResult(
            task_id=f"queue-smoke-video-{int(time.time() * 1000)}",
            provider_status="queued",
            duration_ms=1,
            started_at=now_iso(),
        )

    async def poll(self, task_id: str) -> VideoPollResult:
        return VideoPollResult(
            task_id=task_id,
            provider_status="completed",
            video_url=_smoke_video_url(task_id),
            duration_ms=1,
        )


class FakeQueueSmokeVideoImporter:
    async def import_completed(self, task_id: str, poll_result: VideoPollResult, *, storage_id: str) -> VideoAssetImportResult:
        if poll_result.video_url != _smoke_video_url(task_id):
            raise VideoResultMissingUrl("fake video receipt is missing its fixture URL")
        C.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        from ..media_filenames import stable_filename
        filename = stable_filename("video_agnes", "", ".mp4", stable_id=storage_id)
        path = C.OUTPUT_DIR / filename
        _write_local_video_fixture(path)
        return VideoAssetImportResult(
            result={
                "task_id": task_id,
                "status": "completed",
                "video_url": f"{C.PUBLIC_BASE_URL}/generated/{filename}",
                "local_path": str(path),
                "localized": True,
                "duration_ms": poll_result.duration_ms or 1,
            },
            duration_ms=poll_result.duration_ms or 1,
        )


def _write_local_video_fixture(path: Path) -> None:
    path.write_bytes(_SMOKE_MP4.read_bytes())

