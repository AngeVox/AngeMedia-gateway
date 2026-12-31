"""Atomic job admission and transactional outbox orchestration."""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Iterable

from ..helpers import now_iso
from ..job_submission import JobSubmissionKey, canonical_submission_json, submission_intent_hash
from ..job_sanitizer import sanitized_json, sanitize_job_value
from ..repositories.image_execution_payloads import prepare_image_payload, save_image_payload
from ..execution_text import UnsafeExecutionText, validate_image_text_fields, validate_configured_input
from ..providers.catalog.snapshot import get_snapshot
from ..queue.contracts import QueueDispatchEnvelope
from ..queue.settings import WORKER_TASK_NAME
from ..repositories.job_dispatches import create_job_dispatch
from ..repositories.job_events import append_job_event
from ..repositories.job_submission_keys import bind_submission, replay_submission
from .job_admission_transaction import admission_transaction
from ..repositories.jobs import (
    ACTIVE_JOB_STATUSES,
    VALID_JOB_STAGES,
    find_recent_job_by_request_hash,
    insert_job,
)

_REQUEST_HASH_RE = re.compile(r"^[a-fA-F0-9]{64}$")


@dataclass(frozen=True)
class AdmissionResult:
    job: dict[str, Any]
    dispatch: dict[str, Any] | None
    created: bool


def _validate_admission(
    *, kind: str, stage: str, request_hash: str | None, request_hash_version: int | None,
    dedupe_hashes: Iterable[tuple[str | None, int | None]], payload_schema_version: int,
    max_attempts: int, topic: str, submission_key: JobSubmissionKey | None,
) -> list[tuple[str | None, int | None]]:
    """Check caller input, collecting primary then legacy lookup candidates before taking a lock."""
    if kind not in {"image", "video"}:
        raise ValueError(f"unsupported job kind: {kind}")
    if stage not in VALID_JOB_STAGES or stage in {"admitted", "finalize"}:
        raise ValueError(f"invalid admission stage: {stage}")
    if request_hash is not None and not _REQUEST_HASH_RE.fullmatch(request_hash):
        raise ValueError("request_hash must be a SHA-256 hex digest")
    if (request_hash is None) != (request_hash_version is None):
        raise ValueError("request_hash and request_hash_version must be provided together")
    dedupe_candidates = [(request_hash, request_hash_version)]
    for candidate_hash, candidate_version in dedupe_hashes:
        if not candidate_hash or candidate_version is None:
            continue
        if not _REQUEST_HASH_RE.fullmatch(candidate_hash):
            raise ValueError("dedupe request_hash must be a SHA-256 hex digest")
        dedupe_candidates.append((candidate_hash, int(candidate_version)))
    if payload_schema_version < 1 or max_attempts < 1:
        raise ValueError("payload_schema_version and max_attempts must be positive")
    if topic != WORKER_TASK_NAME:
        raise ValueError("unsupported queue task topic")
    if submission_key is not None and not isinstance(submission_key, JobSubmissionKey):
        raise ValueError('持久提交键类型无效')
    return dedupe_candidates


def _snapshot_intent(payload: Any, intent_fields: dict[str, Any]) -> tuple[Any, str]:
    """Fingerprint the same detached, unredacted payload the keyed submission will store."""
    snapshot = json.loads(canonical_submission_json(payload))
    return snapshot, submission_intent_hash({**intent_fields, "payload": snapshot})


def _existing_job(
    conn: sqlite3.Connection, kind: str, submission_key: JobSubmissionKey | None,
    intent_hash: str | None, content_hashes: Iterable[tuple[str | None, int | None]],
) -> dict[str, Any] | None:
    # A keyed action can intentionally repeat content; legacy submissions use active hashes.
    if submission_key is not None:
        return replay_submission(conn, submission_key, intent_hash)
    seen: set[tuple[str, int]] = set()
    for digest, version in content_hashes:
        if not digest or version is None:
            continue
        key = (digest, int(version))
        if key in seen:
            continue
        seen.add(key)
        existing = find_recent_job_by_request_hash(
            kind=kind, request_hash=digest, request_hash_version=version,
            statuses=ACTIVE_JOB_STATUSES, conn=conn,
        )
        if existing is not None:
            return existing
    return None


class JobAdmissionService:
    """Creates durable work without depending on Redis or Celery."""

    def admit(
        self,
        *,
        kind: str,
        stage: str,
        request_hash: str | None,
        request_hash_version: int | None,
        payload: Any,
        provider: str | None = None,
        model: str | None = None,
        prompt: str | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        payload_schema_version: int = 1,
        scheduled_at: str | None = None,
        topic: str = WORKER_TASK_NAME,
        dedupe_hashes: Iterable[tuple[str | None, int | None]] = (),
        submission_key: JobSubmissionKey | None = None,
        catalog_digest: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> AdmissionResult:
        dedupe_candidates = _validate_admission(
            kind=kind, stage=stage, request_hash=request_hash, request_hash_version=request_hash_version,
            dedupe_hashes=dedupe_hashes, payload_schema_version=payload_schema_version,
            max_attempts=max_attempts, topic=topic, submission_key=submission_key,
        )
        intent_hash = None
        if submission_key is not None:
            payload, intent_hash = _snapshot_intent(payload, {
                "kind": kind, "stage": stage, "request_hash": request_hash,
                "request_hash_version": request_hash_version, "provider": provider, "model": model,
                "prompt": prompt, "priority": priority, "max_attempts": max_attempts,
                "payload_schema_version": payload_schema_version, "scheduled_at": scheduled_at, "topic": topic,
            })
        # Catalog provenance is not user intent: keep stable-key replays and v5 hashes intact.
        if catalog_digest is None:
            catalog_digest = get_snapshot().digest
        with admission_transaction(conn) as conn:
            private_payload = None
            if isinstance(payload, dict) and isinstance(payload.get('request'), dict):
                if kind == 'image':
                    projection, private_payload = prepare_image_payload(payload, conn=conn)
                    safe_payload_json = sanitized_json(projection)
                else:
                    # Do not permit the same silent input mutation in queued video.
                    validate_image_text_fields(payload['request'])
                    validate_configured_input(payload['request'], conn=conn)
                    if sanitize_job_value(payload) != payload:
                        raise UnsafeExecutionText()
                    safe_payload_json = sanitized_json(payload)
            else:
                safe_payload_json = sanitized_json(payload)
            existing = _existing_job(
                conn, kind, submission_key, intent_hash, dedupe_candidates,
            )
            if existing is not None:
                return AdmissionResult(job=existing, dispatch=None, created=False)

            job = insert_job(
                conn,
                kind=kind,
                status="queued",
                provider=provider,
                model=model,
                prompt=prompt,
                input_json=safe_payload_json,
                catalog_digest=catalog_digest,
                request_hash=request_hash,
                request_hash_version=request_hash_version,
                stage=stage,
                payload_schema_version=payload_schema_version,
                priority=priority,
                scheduled_at=scheduled_at,
                max_attempts=max_attempts,
                dedupe_scope='submission' if submission_key is not None else 'content',
            )
            if private_payload is not None:
                save_image_payload(conn, job["id"], private_payload)
            append_job_event(
                job["id"],
                "admitted",
                {"payload_schema_version": payload_schema_version, "priority": priority},
                to_status="queued",
                stage=stage,
                conn=conn,
            )
            envelope = QueueDispatchEnvelope(
                job_id=job["id"],
                job_kind=kind,
                stage=stage,
                payload_schema_version=payload_schema_version,
            )
            dispatch = create_job_dispatch(
                job_id=job["id"],
                topic=topic,
                payload=envelope.as_dict(),
                available_at=scheduled_at or now_iso(),
                conn=conn,
            )
            if submission_key is not None:
                bind_submission(conn, submission_key, intent_hash, job['id'])
            return AdmissionResult(job=job, dispatch=dispatch, created=True)
