"""One transaction binds an external receipt, advances the job, and schedules its successor."""
from __future__ import annotations

import json
from typing import Any

from ..helpers import now_iso
from ..queue.contracts import QueueDispatchEnvelope
from ..queue.messages import JobStageMessage
from ..queue.settings import WORKER_TASK_NAME
from ..repositories.job_attempts import finish_job_attempt
from ..repositories.job_dispatches import create_job_dispatch
from ..repositories.job_events import append_job_event
from ..repositories.jobs import transition_job_in_connection
from ..repositories.video_job_origins import bind_video_job_origin
from ..repositories.video_tasks import upsert_video_task
from .video_polling import stored_provider_status, video_output_summary


class ContinuationConflict(ValueError):
    """The original receipt is not authority to overwrite another delivery."""


def prior_stage_dispatch(conn, message, next_stage):
    """Look for an existing successor under the caller's write transaction."""
    attempt = message.attempt + 1
    rows = conn.execute(
        "SELECT * FROM job_dispatches WHERE job_id=? AND CASE WHEN json_valid(payload_json) "
        "THEN json_extract(payload_json,'$.attempt') END=? ORDER BY id LIMIT 2",
        (message.job_id, attempt),
    ).fetchall()
    if conn.execute('SELECT 1 FROM job_attempts WHERE job_id=? AND attempt_number=?',
                    (message.job_id, attempt)).fetchone():
        raise ContinuationConflict('successor attempt already exists')
    if not rows:
        return None
    first = rows[0]
    expected = QueueDispatchEnvelope(message.job_id, 'video', next_stage, 1, attempt)
    if (len(rows) != 1 or first['topic'] != WORKER_TASK_NAME
            or json.loads(first['payload_json']) != expected.as_dict()):
        raise ContinuationConflict('conflicting continuation delivery')
    return dict(first)


def enqueue_video_stage(
    *,
    conn,
    message: JobStageMessage,
    next_stage: str,
    available_at: str,
) -> dict[str, Any]:
    envelope = QueueDispatchEnvelope(
        job_id=message.job_id,
        job_kind="video",
        stage=next_stage,
        payload_schema_version=1,
        attempt=message.attempt + 1,
    )
    return create_job_dispatch(
        job_id=message.job_id,
        topic=WORKER_TASK_NAME,
        payload=envelope.as_dict(),
        available_at=available_at,
        conn=conn,
    )

def persist_video_stage(
    conn,
    message: JobStageMessage,
    job: dict[str, Any],
    *,
    expected_version: int,
    next_stage: str,
    task_id: str,
    provider_status: str | None,
    available_at: str,
    attempt_status: str = "succeeded",
    error_code: str = "",
    error_message: str = "",
    retryable: bool = False,
    error_category: str = "",
    human_hint: str = "",
) -> None:
    existing = prior_stage_dispatch(conn, message, next_stage)
    effective_status = provider_status if provider_status is not None else stored_provider_status(job)
    bind_video_job_origin(conn, message.job_id, task_id)
    transition_job_in_connection(
        conn,
        message.job_id,
        expected_version=expected_version,
        status="running",
        stage=next_stage,
        output_json=video_output_summary(
            task_id=task_id,
            provider_status=effective_status,
        ),
        external_task_id=task_id,
        provider_status=effective_status,
        error_code=error_code,
        error_message=error_message,
        error_category=error_category,
        human_hint=human_hint,
        retryable=1 if retryable else 0,
        gateway_stage=message.stage,
        next_retry_at=available_at,
        claim_expires_at="",
    )
    finish_job_attempt(
        job_id=message.job_id,
        attempt_number=message.attempt,
        status=attempt_status,
        completed_at=now_iso(),
        retry_at=available_at if attempt_status == "failed" else None,
        error_code=error_code or None,
        error_message=error_message or None,
        detail={"next_stage": next_stage, "provider_status": provider_status},
        conn=conn,
    )
    if existing is not None:
        # An older installation may already have a matching outbox entry.
        # Rearm that exact non-billable read, never create a second identity.
        conn.execute(
            "UPDATE job_dispatches SET status='pending',claim_token=NULL,claim_expires_at=NULL,"
            "available_at=?,updated_at=?,version=version+1 WHERE id=?",
            (available_at, now_iso(), existing['id']),
        )
        dispatch = existing
    else:
        dispatch = enqueue_video_stage(
            conn=conn,
            message=message,
            next_stage=next_stage,
            available_at=available_at,
        )
    append_job_event(
        message.job_id,
        "worker_stage_scheduled",
        {
            "attempt": message.attempt,
            "next_stage": next_stage,
            "dispatch_id": dispatch["id"],
            "retryable": retryable,
        },
        to_status="running",
        stage=next_stage,
        conn=conn,
    )
    if provider_status is not None:
        upsert_video_task(
            task_id, str(job.get("prompt") or ""), str(job.get("model") or ""),
            provider_status, {"task_id": task_id, "status": provider_status},
            duration_ms=int(job.get("duration_ms") or 0), conn=conn,
        )
