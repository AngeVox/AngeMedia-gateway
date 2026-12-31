"""Video job finalization persistence helpers."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import sqlite3
from typing import Any

from ..db.connection import db_transaction
from ..helpers import now_iso
from ..repositories.assets import list_assets
from ..video_delivery import check_poll_receipt
from .video_output_owner import video_storage_id
from ..repositories.generations import record_generation
from ..repositories.job_attempts import finish_job_attempt
from ..repositories.job_events import append_job_event
from ..repositories.jobs import get_job, StaleJobVersionError, transition_job_in_connection
from ..repositories.video_tasks import upsert_video_task
from ..repositories.video_job_origins import VideoOriginRejected
from .video_file_proof import VideoFileProof
from .generation_assets import save_generated_asset
from .video_polling import video_output_summary


@dataclass(frozen=True)
class ImportedVideoFinalization:
    job: dict[str, Any]
    job_id: str
    attempt: int
    task_id: str | None
    expected_version: int
    result: dict[str, Any]
    duration_ms: int
    video_proof: VideoFileProof
    input_mode: str = "queued_worker"
    storage_id: str | None = None


def finalize_imported_video(finalization: ImportedVideoFinalization, *, conn: sqlite3.Connection | None = None) -> None:
    result, job = finalization.result, finalization.job
    if finalization.job_id != job["id"]:
        raise ValueError("Video finalization owner mismatch")
    video_proof = finalization.video_proof
    asset_url = video_proof.url_path
    provider = str(job.get("provider") or "agnes_video")
    transaction = db_transaction(immediate=True) if conn is None else nullcontext(conn)
    with transaction as conn:
        current = get_job(job["id"], conn=conn)
        if (not current or current["version"] != finalization.expected_version or
                any(current.get(k) != job.get(k) for k in
                    ("provider", "model", "external_task_id", "kind", "stage", "status", "input_json", "claim_token", "attempt_count"))):
            raise StaleJobVersionError("Video finalization changed during file verification")
        video_proof.require_current(result["local_path"], job_id=current["id"])
        if provider == "agnes_video":
            check_poll_receipt(result.get("task_id"), finalization.task_id)
            identity = video_storage_id(current, finalization.task_id, conn=conn)
            if identity != finalization.storage_id:
                raise VideoOriginRejected("video_origin_task_changed")
        history_id = record_generation(
            media_type="video",
            prompt=str(job.get("prompt") or ""),
            enhanced_prompt=None,
            model=str(job.get("model") or ""),
            status="completed",
            result=result,
            task_id=finalization.task_id,
            provider=provider,
            request_model=str(job.get("model") or ""),
            input_mode=finalization.input_mode,
            duration_ms=finalization.duration_ms,
            started_at=str(job.get("started_at") or now_iso()),
            job_id=finalization.job_id,
            conn=conn,
        )
        save_generated_asset(
            media_type="video",
            result=result,
            prompt=str(job.get("prompt") or ""),
            model=str(job.get("model") or ""),
            provider=provider,
            duration_ms=finalization.duration_ms,
            job_id=finalization.job_id,
            conn=conn,
            video_proof=video_proof,
        )
        owned = list_assets(job_id=finalization.job_id, media_type="video", conn=conn)
        urls = {url for asset in owned if (url := video_proof.asset_url(asset))}
        if asset_url not in urls:
            raise ValueError("Video asset was not registered for the finalizing job")
        asset_count = len(urls)
        transition_job_in_connection(
            conn,
            finalization.job_id,
            expected_version=finalization.expected_version,
            status="succeeded",
            stage="finalize",
            output_json=video_output_summary(
                task_id=finalization.task_id,
                provider_status="completed",
                asset_count=asset_count,
                asset_url=asset_url,
                history_id=history_id,
            ),
            provider_status="completed",
            duration_ms=finalization.duration_ms,
            retryable=0,
            error_code='',
            error_message='',
            error_category='',
            human_hint='',
            next_retry_at='',
            claim_expires_at='',
            gateway_stage="asset_import",
            completed_at=now_iso(),
        )
        finish_job_attempt(
            job_id=finalization.job_id,
            attempt_number=finalization.attempt,
            status="succeeded",
            completed_at=now_iso(),
            detail={"history_id": history_id, "asset_count": asset_count},
            conn=conn,
        )
        append_job_event(
            finalization.job_id,
            "worker_video_finalized",
            {"attempt": finalization.attempt, "history_id": history_id, "asset_count": asset_count},
            to_status="succeeded",
            stage="finalize",
            conn=conn,
        )
        if provider == "agnes_video" and finalization.task_id is not None:
            upsert_video_task(
                finalization.task_id,
                str(job.get("prompt") or ""),
                str(job.get("model") or ""),
                "completed",
                {
                    "task_id": finalization.task_id,
                    "status": "completed",
                    "video_url": asset_url,
                    "localized": True,
                    "duration_ms": finalization.duration_ms,
                },
                duration_ms=finalization.duration_ms,
                conn=conn,
            )
        video_proof.require_current(result["local_path"], job_id=current["id"])
