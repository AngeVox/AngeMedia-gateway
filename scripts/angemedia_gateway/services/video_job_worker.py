"""持久化视频提交、轮询和资产导入阶段的编排。"""
from __future__ import annotations

from ..video_delivery import check_poll_receipt
from .video_output_owner import video_storage_id

import asyncio
import json
import sqlite3
from contextlib import ExitStack
from dataclasses import replace
from typing import Any

from ..db.connection import db_transaction
from .video_submit_recovery import submit_lease_expiry, persist_known_receipt, recover_stage, verified_stage_message
from .video_stage_transition import persist_video_stage
from .worker_claim import worker_claim_transaction
from ..error_diagnostics import classify_provider_error
from ..helpers import now_iso
from ..job_sanitizer import sanitize_error_text
from ..media_execution_scope import MediaExecutionRejected
from ..queue.messages import JobStageMessage
from ..repositories.job_attempts import (
    create_job_attempt,
    finish_job_attempt,
    get_job_attempt,
    get_running_stage_attempt,
)
from ..repositories.job_events import append_job_event
from ..repositories.jobs import get_job, claim_job_attempt, transition_job_in_connection
from ..repositories.video_tasks import upsert_video_task
from ..repositories.assistant_action_execution import job_intent_digest
from ..security import validate_provider_external_id
from .video_submit_failure import classify_video_submit_failure
from .job_lifecycle import StaleJobVersion
from .video_asset_import import VideoAssetImportService, VideoResultMissingUrl
from .video_execution import (
    VideoExecutionService,
    VideoPollResult,
    VideoProviderDisabled,
    build_runtime_video_executor,
)
from .video_job_admission import parse_video_job_payload
from .video_job_finalizer import ImportedVideoFinalization, finalize_imported_video
from .video_file_proof import VideoFileChanged, prepare_video_file
from ..video_models import is_agnes_video_modern
from .video_polling import VideoPipelinePolicy, poll_decision, video_output_summary, stored_provider_status
from .video_job_origin import video_job_execution
from ..repositories.video_job_origins import VideoOriginRejected, bind_video_job_origin


class VideoJobWorker:
    worker_kind = "celery"

    def __init__(
        self,
        *,
        executor: VideoExecutionService | Any | None = None,
        asset_importer: VideoAssetImportService | Any | None = None,
        policy: VideoPipelinePolicy | None = None,
        worker_kind: str = "celery",
    ) -> None:
        self.executor = executor or build_runtime_video_executor()
        self.asset_importer = asset_importer or VideoAssetImportService()
        self.policy = policy or VideoPipelinePolicy.from_config()
        self.worker_kind = str(worker_kind or "celery")[:32]

    def _claim(
        self,
        message: JobStageMessage,
        job: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None]:
        with worker_claim_transaction() as conn:
            existing = get_job_attempt(message.job_id, message.attempt, conn=conn)
            if existing is not None:
                actual = get_job(message.job_id, conn=conn)
                if (actual['version'] != job['version'] or actual['stage'] != message.stage
                        or existing['status'] != 'running'):
                    return None, 'stale'
                if message.stage == 'video_submit':
                    if not actual.get('external_task_id'):
                        return None, 'ambiguous'
                    return None, recover_stage(conn, actual, existing, now_iso(), received=message)
                proof = verified_stage_message(conn, actual, existing)
                if proof is None or proof.dispatch_id != message.dispatch_id:
                    return None, 'stale'
                if not actual['claim_expires_at'] or actual['claim_expires_at'] > now_iso():
                    return None, 'inflight'
                resumed = claim_job_attempt(conn, job_id=message.job_id, expected_version=actual['version'],
                    stage=message.stage, attempt_count=message.attempt, worker_kind=self.worker_kind,
                    provider=actual['provider'], model=actual['model'], started_at=now_iso(),
                    allow_running=True, claim_expires_at=submit_lease_expiry())
                if resumed:
                    append_job_event(message.job_id, 'worker_attempt_resumed',
                        {'attempt': message.attempt, 'dispatch_id': message.dispatch_id},
                        stage=message.stage, conn=conn)
                return resumed, None if resumed else 'stale'
            if get_running_stage_attempt(message.job_id, message.stage, conn=conn) is not None:
                append_job_event(
                    message.job_id,
                    "worker_stage_inflight",
                    {"attempt": message.attempt, "dispatch_id": message.dispatch_id},
                    stage=message.stage,
                    conn=conn,
                )
                return None, "ambiguous" if message.stage == "video_submit" else "inflight"
            claimed = claim_job_attempt(
                conn,
                job_id=message.job_id,
                expected_version=int(job["version"]),
                stage=message.stage,
                attempt_count=message.attempt,
                worker_kind=self.worker_kind,
                provider="agnes_video",
                model=str(job.get("model") or "") or None,
                started_at=now_iso(),
                allow_running=True,
                claim_expires_at=submit_lease_expiry(),
            )
            if claimed is None:
                return None, "stale"
            create_job_attempt(
                job_id=message.job_id,
                attempt_number=message.attempt,
                stage=message.stage,
                worker_kind=self.worker_kind,
                status="running",
                detail={"dispatch_id": message.dispatch_id, "trace_id": message.trace_id},
                conn=conn,
            )
            append_job_event(
                message.job_id,
                "worker_attempt_started",
                {"attempt": message.attempt, "dispatch_id": message.dispatch_id},
                from_status=str(job.get("status") or "running"),
                to_status="running",
                stage=message.stage,
                conn=conn,
            )
            if message.stage == 'video_submit' and claimed.get('external_task_id'):
                attempt = get_job_attempt(message.job_id, message.attempt, conn=conn)
                return None, recover_stage(conn, claimed, attempt, now_iso(), received=message)
            return claimed, None

    @staticmethod
    def _result(message: JobStageMessage, status: str) -> dict[str, Any]:
        return {
            "status": status,
            "job_id": message.job_id,
            "stage": message.stage,
            "attempt": message.attempt,
            "dispatch_id": message.dispatch_id,
        }

    def _schedule(self, message, job, **kwargs):
        return persist_known_receipt(self._schedule_tx, message, job,
            expires_at=job.get('claim_expires_at') or submit_lease_expiry(), **kwargs)

    def _fail(self, message, job, **kwargs):
        return persist_known_receipt(self._fail_tx, message, job,
            expires_at=job.get('claim_expires_at') or submit_lease_expiry(), **kwargs)

    def _schedule_tx(
        self,
        message: JobStageMessage,
        job: dict[str, Any],
        *,
        expected_version: int,
        next_stage: str,
        task_id: str,
        provider_status: str | None,
        delay: bool,
        attempt_status: str = "succeeded",
        error_code: str = "",
        error_message: str = "",
        retryable: bool = False,
        error_category: str = "",
        human_hint: str = "",
    ) -> None:
        available_at = (
            self.policy.available_at(message.attempt)
            if delay else self.policy.now_func().isoformat()
        )
        with db_transaction(immediate=True) as conn:
            persist_video_stage(
                conn, message, job, expected_version=expected_version, next_stage=next_stage,
                task_id=task_id, provider_status=provider_status, available_at=available_at,
                attempt_status=attempt_status, error_code=error_code, error_message=error_message,
                retryable=retryable, error_category=error_category, human_hint=human_hint,
            )

    def _fail_tx(
        self,
        message: JobStageMessage,
        job: dict[str, Any],
        *,
        expected_version: int,
        error_code: str,
        error: Any,
        retryable: bool = False,
        error_category: str | None = None,
        human_hint: str | None = None,
        provider_status: str | None = None,
    ) -> None:
        safe_error = sanitize_error_text(str(error)) or type(error).__name__
        classification = classify_provider_error(safe_error)
        observation = {} if provider_status is None else {
            'provider_status': provider_status,
            'output_json': video_output_summary(task_id=str(job.get('external_task_id') or ''),
                                               provider_status=provider_status),
        }
        with db_transaction(immediate=True) as conn:
            transition_job_in_connection(
                conn,
                message.job_id,
                expected_version=expected_version,
                status="failed",
                stage="finalize",
                error_code=error_code,
                error_message=safe_error,
                error_category=error_category or classification["error_category"],
                human_hint=human_hint if human_hint is not None else classification["human_hint"],
                retryable=1 if retryable else 0,
                gateway_stage=message.stage,
                completed_at=now_iso(),
                next_retry_at='', claim_expires_at='',
                **observation,
            )
            finish_job_attempt(
                job_id=message.job_id,
                attempt_number=message.attempt,
                status="failed",
                completed_at=now_iso(),
                error_code=error_code,
                error_message=safe_error,
                detail={"retryable": retryable},
                conn=conn,
            )
            append_job_event(
                message.job_id,
                "worker_attempt_failed",
                {"attempt": message.attempt, "error_code": error_code, "retryable": retryable},
                to_status="failed",
                stage="finalize",
                conn=conn,
            )
            task_id = str(job.get("external_task_id") or "")
            if task_id and provider_status is not None:
                upsert_video_task(
                    validate_provider_external_id(task_id),
                    str(job.get("prompt") or ""),
                    str(job.get("model") or ""),
                    provider_status,
                    {"task_id": task_id, "status": provider_status},
                    duration_ms=int(job.get("duration_ms") or 0),
                    conn=conn,
                )

    def _retry(
        self,
        message: JobStageMessage,
        job: dict[str, Any],
        *,
        expected_version: int,
        task_id: str,
        provider_status: str | None,
        error_code: str,
        error: Any,
    ) -> str:
        if self.policy.exhausted(attempt=message.attempt, started_at=job.get("started_at")):
            self._fail(
                message,
                job,
                expected_version=expected_version,
                error_code="video_pipeline_timeout",
                error="video pipeline retry limit exceeded",
                retryable=False,
                provider_status=provider_status,
            )
            return "failed"
        safe_error = sanitize_error_text(str(error)) or type(error).__name__
        classification = classify_provider_error(safe_error)
        if isinstance(error, VideoOriginRejected):
            classification = {'error_category': 'provider_identity', 'human_hint': ''}
        self._schedule(
            message,
            job,
            expected_version=expected_version,
            next_stage=message.stage,
            task_id=task_id,
            provider_status=provider_status,
            delay=True,
            attempt_status="failed",
            error_code=error_code,
            error_message=safe_error,
            retryable=True,
            error_category=classification["error_category"],
            human_hint=classification["human_hint"],
        )
        return "scheduled"

    def _record_submitted_recovery(
        self,
        message: JobStageMessage,
        *,
        expected_version: int,
        task_id: str,
        provider_status: str,
    ) -> None:
        """Preserve a known task id when poll-dispatch persistence fails."""
        with db_transaction(immediate=True) as conn:
            bind_video_job_origin(conn, message.job_id, task_id)
            transition_job_in_connection(
                conn,
                message.job_id,
                expected_version=expected_version,
                status="running",
                stage="video_submit",
                output_json=video_output_summary(
                    task_id=task_id,
                    provider_status=provider_status,
                ),
                external_task_id=task_id,
                provider_status=provider_status,
                error_code="video_submit_dispatch_pending",
                error_message="provider task accepted; poll dispatch persistence pending",
                error_category="queue_persistence",
                human_hint="Provider task was accepted; worker delivery will resume without resubmitting.",
                retryable=1,
                gateway_stage="video_submit",
            )
            append_job_event(
                message.job_id,
                "video_submit_dispatch_recovery",
                {"attempt": message.attempt, "provider_status": provider_status},
                to_status="running",
                stage="video_submit",
                conn=conn,
            )

    def _reject_action(self, message, job, claimed, error):
        self._fail(message, job, expected_version=int(claimed['version']), error_code=error.code,
                   error=error.code, error_category='action_authorization', human_hint=error.human_hint)
        return self._result(message, 'failed')

    def _reject_origin(self, message, job, claimed, error):
        if error.code == 'video_origin_connection_changed' and job.get('external_task_id'):
            status = self._retry(message, job, expected_version=int(claimed['version']),
                task_id=job['external_task_id'], provider_status=None, error_code=error.code, error=error)
            return self._result(message, status)
        self._fail(message, job, expected_version=int(claimed['version']), error_code=error.code,
                   error=error.code, error_category='provider_identity', human_hint='')
        return self._result(message, 'failed')

    def handle_submit(self, message: JobStageMessage, job: dict[str, Any]) -> dict[str, Any]:
        if job.get("kind") != "video" or message.stage != "video_submit":
            raise ValueError("video submit worker received incompatible job")
        try:
            request, _ = parse_video_job_payload(json.loads(str(job.get("input_json") or "{}")))
        except Exception as exc:
            claimed, state = self._claim(message, job)
            if claimed is None:
                return self._result(message, state or "stale")
            self._fail(
                message, job, expected_version=int(claimed["version"]),
                error_code="invalid_video_job_payload", error=exc,
            )
            return self._result(message, "failed")

        claimed, state = self._claim(message, job)
        if claimed is None:
            return self._result(message, state or "stale")
        try:
            if job_intent_digest(job) != job_intent_digest(claimed):
                raise VideoOriginRejected('video_origin_job_changed')
            with video_job_execution(claimed):
                submitted = asyncio.run(self.executor.submit(request))
        except VideoOriginRejected as exc:
            return self._reject_origin(message, job, claimed, exc)
        except MediaExecutionRejected as exc:
            return self._reject_action(message, job, claimed, exc)
        except VideoProviderDisabled as exc:
            self._fail(
                message, job, expected_version=int(claimed["version"]),
                error_code="video_provider_disabled", error=exc,
            )
            return self._result(message, "failed")
        except Exception as exc:
            failure = classify_video_submit_failure(exc)
            self._fail(
                message, job, expected_version=int(claimed["version"]),
                error_code=failure.error_code, error=exc,
                retryable=False, error_category=failure.error_category,
                human_hint=failure.human_hint,
            )
            return self._result(message, "failed")
        try:
            self._schedule(message, claimed, expected_version=int(claimed["version"]),
                next_stage="video_poll", task_id=submitted.task_id,
                provider_status=submitted.provider_status, delay=True)
            return self._result(message, "scheduled")
        except StaleJobVersion:
            return self._result(message, "stale")
        except Exception as exc:
            self._record_submitted_recovery(
                message,
                expected_version=int(claimed["version"]),
                task_id=submitted.task_id,
                provider_status=submitted.provider_status,
            )
            raise

    def _run_followup(self, message, job, expected_stage, handler):
        if job.get('kind') != 'video' or message.stage != expected_stage:
            raise ValueError('video worker received incompatible stage')
        claimed, state = self._claim(message, job)
        if claimed is None:
            return self._result(message, state or 'stale')
        try:
            task_id = validate_provider_external_id(str(claimed.get('external_task_id') or ''))
            return handler(message, claimed, task_id)
        except Exception:
            # This handler has exited, so its exact lease can be released early.
            # A hard kill or long database outage is covered by timed recovery.
            try:
                with db_transaction(immediate=True) as conn:
                    conn.execute("UPDATE jobs SET claim_expires_at=? WHERE id=? AND version=? "
                        "AND stage=? AND status='running' AND attempt_count=?",
                        (now_iso(), message.job_id, claimed['version'], message.stage, message.attempt))
            except sqlite3.Error:
                pass
            raise

    def handle_poll(self, message: JobStageMessage, job: dict[str, Any]) -> dict[str, Any]:
        return self._run_followup(message, job, 'video_poll', self._poll_claimed)

    def _poll_claimed(self, message, job, task_id):
        if self.policy.exhausted(attempt=message.attempt, started_at=job.get("started_at")):
            self._fail(
                message, job, expected_version=int(job["version"]),
                error_code="video_poll_timeout", error="video poll timeout",
            )
            return self._result(message, "failed")
        try:
            model_name = str(job.get("model") or "")
            with video_job_execution(job, phase='followup'):
                polled = asyncio.run(
                    self.executor.poll(task_id, model_name=model_name)
                    if is_agnes_video_modern(model_name)
                    else self.executor.poll(task_id)
                )
                check_poll_receipt(polled.task_id, task_id)
        except VideoOriginRejected as exc:
            return self._reject_origin(message, job, job, exc)
        except MediaExecutionRejected as exc:
            return self._reject_action(message, job, job, exc)
        except VideoProviderDisabled as exc:
            self._fail(
                message, job, expected_version=int(job["version"]),
                error_code="video_provider_disabled", error=exc,
            )
            return self._result(message, "failed")
        except Exception as exc:
            status = self._retry(
                message, job, expected_version=int(job["version"]),
                task_id=task_id, provider_status=None,
                error_code="video_poll_failed", error=exc,
            )
            return self._result(message, status)

        decision = poll_decision(polled)
        if decision == "failed":
            self._fail(
                message, job, expected_version=int(job["version"]),
                error_code="video_generation_failed",
                error=polled.error_message or polled.provider_status,
                error_category="provider_failure",
                provider_status=polled.provider_status,
            )
            return self._result(message, "failed")
        next_stage = "asset_import" if decision == "completed" else "video_poll"
        self._schedule(
            message, job, expected_version=int(job["version"]),
            next_stage=next_stage, task_id=task_id,
            provider_status=polled.provider_status,
            delay=next_stage == "video_poll",
        )
        return self._result(message, "scheduled")

    def handle_asset_import(self, message: JobStageMessage, job: dict[str, Any]) -> dict[str, Any]:
        return self._run_followup(message, job, 'asset_import', self._asset_import_claimed)

    def _asset_import_claimed(self, message, job, task_id):
        with ExitStack() as resources:
            return self._poll_and_import(message, job, task_id, resources)

    def _poll_and_import(self, message, job, task_id, resources):
        polled: VideoPollResult | None = None
        try:
            model_name = str(job.get("model") or "")
            with video_job_execution(job, phase='followup'):
                polled = asyncio.run(
                    self.executor.poll(task_id, model_name=model_name)
                    if is_agnes_video_modern(model_name)
                    else self.executor.poll(task_id)
                )
                check_poll_receipt(polled.task_id, task_id)
            decision = poll_decision(polled)
            if decision == "failed":
                self._fail(
                    message, job, expected_version=int(job["version"]),
                    error_code="video_generation_failed",
                    error=polled.error_message or polled.provider_status,
                    provider_status=polled.provider_status,
                )
                return self._result(message, "failed")
            if decision not in {"completed", "output_pending"}:
                status = self._retry(
                    message, job, expected_version=int(job["version"]),
                    task_id=task_id, provider_status=polled.provider_status,
                    error_code="video_result_not_ready", error="video result is not ready",
                )
                return self._result(message, status)
            # A previous import may have saved the original file before the local
            # transaction committed. With no usable link, allow only that recovery.
            if decision == "output_pending":
                polled = replace(polled, video_url=None)
            storage_id = video_storage_id(job, task_id)
            prepare_import = getattr(self.asset_importer, "import_for_registration", None)
            if prepare_import is not None:
                imported, proof = asyncio.run(prepare_import(task_id, polled, storage_id=storage_id,
                                                            job_id=job["id"], resources=resources))
            else:
                # Adapters returning only a local path receive the same pinned validation.
                imported = asyncio.run(self.asset_importer.import_completed(task_id, polled, storage_id=storage_id))
                proof = resources.enter_context(prepare_video_file(imported.result["local_path"], job_id=job["id"]))

        except VideoOriginRejected as exc:
            return self._reject_origin(message, job, job, exc)
        except MediaExecutionRejected as exc:
            return self._reject_action(message, job, job, exc)
        except VideoProviderDisabled as exc:
            self._fail(
                message, job, expected_version=int(job["version"]),
                error_code="video_provider_disabled", error=exc,
            )
            return self._result(message, "failed")
        except VideoResultMissingUrl as exc:
            status = self._retry(
                message, job, expected_version=int(job["version"]), task_id=task_id,
                error_code="video_result_not_ready", error=exc,
                provider_status=polled.provider_status if polled is not None else None,
            )
            return self._result(message, status)
        except ValueError as exc:
            self._fail(
                message, job, expected_version=int(job["version"]),
                error_code="video_asset_url_rejected", error=exc,
                error_category="unsafe_remote_url",
                provider_status=polled.provider_status if polled is not None else None,
            )
            return self._result(message, "failed")
        except Exception as exc:
            status = self._retry(
                message, job, expected_version=int(job["version"]),
                task_id=task_id,
                provider_status=polled.provider_status if polled is not None else None,
                error_code="video_asset_import_failed", error=exc,
            )
            return self._result(message, status)

        try:
            persist_known_receipt(finalize_imported_video, ImportedVideoFinalization(
                job=job,
                job_id=message.job_id,
                attempt=message.attempt,
                task_id=task_id,
                expected_version=int(job["version"]),
                result=imported.result,
                duration_ms=imported.duration_ms,
                storage_id=storage_id, video_proof=proof,
            ), expires_at=job["claim_expires_at"])
            return self._result(message, "succeeded")
        except StaleJobVersion:
            return self._result(message, "stale")
        except VideoOriginRejected as exc:
            return self._reject_origin(message, job, job, exc)
        except VideoFileChanged as exc:
            # Only the existing import stage can retry; never re-submit a paid request.
            status = self._retry(message, job, expected_version=int(job["version"]), task_id=task_id,
                                 provider_status=polled.provider_status, error_code="video_asset_import_failed", error=exc)
            return self._result(message, status)
