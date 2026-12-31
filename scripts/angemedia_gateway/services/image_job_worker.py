"""Durable image_generate stage handler."""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from typing import Any

from ..db.connection import db_transaction
from .worker_claim import worker_claim_transaction
from ..error_diagnostics import classify_provider_error
from ..helpers import now_iso
from ..job_sanitizer import sanitize_error_text
from ..media_execution_scope import MediaExecutionRejected
from ..image_validation import InvalidGeneratedImage
from ..queue.messages import JobStageMessage
from ..repositories.generations import record_generation
from ..repositories.job_attempts import create_job_attempt, finish_job_attempt, get_job_attempt
from ..repositories.job_events import append_job_event
from ..repositories.jobs import claim_job_attempt, transition_job_in_connection
from ..schemas import ImageRequest
from .generation_assets import safe_output_json, save_generated_asset
from .image_delivery import image_storage_scope, prepare_image_delivery
from .image_dispatch import ImageDispatchFailure, image_failure_diagnostic
from .image_execution import ImageProvidersFailed, ImageExecutionResult, ImageExecutionService, ImagePlanChanged, build_runtime_image_executor
from .image_job_admission import parse_image_job_payload
from ..repositories.image_execution_payloads import load_image_payload
from .job_lifecycle import StaleJobVersion
from .assistant_action_execution import action_job_execution


class ImageAssetMissing(RuntimeError):
    pass


@contextmanager
def _prepare_job_image(result, job_id):
    try:
        with prepare_image_delivery(result, job_id=job_id, require_local=True) as proof:
            yield proof
    except InvalidGeneratedImage as exc:
        raise ImageAssetMissing("Generated image delivery could not be verified") from exc


class ImageJobWorker:
    worker_kind = "celery"

    def __init__(
        self,
        *,
        executor: ImageExecutionService | Any | None = None,
        worker_kind: str = "celery",
    ) -> None:
        self.executor = executor or build_runtime_image_executor()
        self.worker_kind = str(worker_kind or "celery")[:32]
        from .image_async_worker import ImageAsyncWorker
        self.async_worker = ImageAsyncWorker(self.executor,self._persist_success,self._persist_failure,worker_kind=self.worker_kind)

    def handle(self, message: JobStageMessage, job: dict[str, Any]) -> dict[str, Any]:
        if job.get("kind") != "image" or message.stage != "image_generate":
            raise ValueError("image worker received incompatible job stage")
        from .image_async_worker import staged_image_job
        if staged_image_job(job):
            return self.async_worker.handle_generate(message,job)
        try:
            payload = load_image_payload(job)
            request, plan = parse_image_job_payload(payload)
        except Exception as exc:
            return self._fail_without_execution(message, job, exc, exc.code if isinstance(exc,MediaExecutionRejected) else "invalid_image_job_payload")

        started_at = now_iso()
        with worker_claim_transaction() as conn:
            if get_job_attempt(message.job_id, message.attempt, conn=conn) is not None:
                append_job_event(
                    message.job_id, "worker_duplicate_message",
                    {"dispatch_id": message.dispatch_id, "trace_id": message.trace_id},
                    stage=message.stage, conn=conn,
                )
                return self._result(message, "duplicate")
            claimed = claim_job_attempt(
                conn,
                job_id=message.job_id,
                expected_version=int(job["version"]),
                stage=message.stage,
                attempt_count=message.attempt,
                worker_kind=self.worker_kind,
                provider=plan.provider,
                model=plan.model,
                started_at=started_at,
            )
            if claimed is None:
                return self._result(message, "stale")
            create_job_attempt(
                job_id=message.job_id,
                attempt_number=message.attempt,
                stage=message.stage,
                worker_kind=self.worker_kind,
                status="running",
                started_at=started_at,
                detail={"dispatch_id": message.dispatch_id, "trace_id": message.trace_id},
                conn=conn,
            )
            append_job_event(
                message.job_id, "worker_attempt_started",
                {"attempt": message.attempt, "dispatch_id": message.dispatch_id},
                from_status="queued", to_status="running", stage=message.stage, conn=conn,
            )

        try:
            with action_job_execution(job), image_storage_scope(message.job_id):
                execution = asyncio.run(self.executor.execute(request, plan))
            self._persist_success(
                message, request, execution, expected_version=int(claimed["version"])
            )
            return self._result(message, "succeeded")
        except StaleJobVersion:
            return self._result(message, "stale")
        except Exception as exc:
            try:
                error_code = exc.code if isinstance(exc, MediaExecutionRejected) else "image_asset_missing" if isinstance(exc, ImageAssetMissing) else "image_provider_failure"
                self._persist_failure(
                    message, exc, error_code,
                    expected_version=int(claimed["version"]),
                )
            except StaleJobVersion:
                return self._result(message, "stale")
            return self._result(message, "failed")

    def _persist_success(
        self,
        message: JobStageMessage,
        request: ImageRequest,
        execution: ImageExecutionResult,
        *,
        expected_version: int,
    ) -> None:
        result = execution.result
        completed_at = now_iso()
        # Validation/decoding happens before BEGIN IMMEDIATE, never under a writer.
        with _prepare_job_image(result, message.job_id) as proof, db_transaction(immediate=True) as conn:
            record_id = record_generation(
                media_type="image",
                prompt=request.prompt,
                enhanced_prompt=None,
                model=execution.model,
                status="completed",
                result=result,
                provider=execution.provider,
                request_model=execution.request_model,
                input_mode=execution.input_mode,
                duration_ms=execution.duration_ms,
                started_at=execution.started_at,
                job_id=message.job_id,
                conn=conn,
            )
            asset_count = save_generated_asset(
                media_type="image",
                result=result,
                prompt=request.prompt,
                model=execution.model,
                provider=execution.provider,
                duration_ms=execution.duration_ms,
                job_id=message.job_id,
                conn=conn,
                image_proof=proof,
            )
            if asset_count <= 0:
                raise ImageAssetMissing("image generation completed but no local asset was imported")
            from .image_async_worker import staged_image_job
            from ..repositories.jobs import get_job
            if staged_image_job(get_job(message.job_id, conn=conn)):
                # 已原子保存本地作品后，不再长期保留仅供取回使用的远端定位地址。
                conn.execute("UPDATE image_task_receipts SET result_url=NULL WHERE job_id=? AND state='accepted'", (message.job_id,))
            result["history_id"] = record_id
            transition_job_in_connection(
                conn,
                message.job_id,
                expected_version=expected_version,
                status="succeeded",
                output_json=safe_output_json(result),
                completed_at=completed_at,
                duration_ms=execution.duration_ms,
            )
            finish_job_attempt(
                job_id=message.job_id,
                attempt_number=message.attempt,
                status="succeeded",
                completed_at=completed_at,
                detail={"history_id": record_id, "asset_count": asset_count},
                conn=conn,
            )
            append_job_event(
                message.job_id,
                "worker_attempt_succeeded",
                {"attempt": message.attempt, "history_id": record_id},
                to_status="succeeded",
                stage="finalize",
                conn=conn,
            )

    def _persist_failure(
        self,
        message: JobStageMessage,
        exc: Exception,
        error_code: str,
        *,
        expected_version: int,
        diagnostic: dict[str, Any] | None = None,
    ) -> None:
        detail = "; ".join(exc.errors) if hasattr(exc, "errors") else str(exc)
        safe_error = sanitize_error_text(detail) or type(exc).__name__
        typed = image_failure_diagnostic(exc)
        classification = typed or classify_provider_error(safe_error)
        if isinstance(exc, MediaExecutionRejected):
            classification = {'error_category': 'action_authorization', 'human_hint': exc.human_hint,
                              'retryable': False, 'gateway_stage': 'authorization'}
        if isinstance(exc, (ImageDispatchFailure, ImagePlanChanged)):
            error_code, classification = exc.code, exc.diagnostic
        elif error_code == "image_asset_missing":
            classification = ImageDispatchFailure("delivery").diagnostic
        elif diagnostic is not None:
            if typed and error_code == "image_submit_ambiguous":
                # A last-route observation cannot overrule the staged task's
                # existing unresolved receipts. Preserve that conservative verdict.
                classification = ImageDispatchFailure("ambiguous", submission=typed.get("submission")).diagnostic
            elif typed and error_code == "image_submit_rejected":
                # Staged rejection already requires a new confirmed proposal.
                classification = {**typed, "retryable": False}
            else:
                classification = diagnostic
        facts = classification.get("submission")
        observation = {"submission": facts} if facts else {}
        completed_at = now_iso()
        with db_transaction(immediate=True) as conn:
            transition_job_in_connection(
                conn,
                message.job_id,
                expected_version=expected_version,
                status="failed",
                error_code=error_code,
                error_message=safe_error,
                error_category=classification["error_category"],
                human_hint=classification["human_hint"],
                retryable=1 if classification["retryable"] else 0,
                gateway_stage=classification["gateway_stage"],
                completed_at=completed_at,
                **({'next_retry_at': ''} if diagnostic is not None else {}),
                **({k: getattr(exc, k) for k in ('provider', 'model') if getattr(exc, k)}
                   if isinstance(exc, ImageDispatchFailure) else
                   dict(zip(("provider", "model"), exc.last_target)) if isinstance(exc, ImageProvidersFailed) and exc.last_target else {}),
            )
            finish_job_attempt(
                job_id=message.job_id,
                attempt_number=message.attempt,
                status="failed",
                completed_at=completed_at,
                error_code=error_code,
                error_message=safe_error,
                detail={"retryable": bool(classification["retryable"]), **observation},
                conn=conn,
            )
            append_job_event(
                message.job_id,
                "worker_attempt_failed",
                {"attempt": message.attempt, "error_code": error_code, "retryable": bool(classification["retryable"])},
                to_status="failed",
                stage="finalize",
                conn=conn,
            )

    def _fail_without_execution(
        self,
        message: JobStageMessage,
        job: dict[str, Any],
        exc: Exception,
        error_code: str,
    ) -> dict[str, Any]:
        started_at = now_iso()
        with worker_claim_transaction() as conn:
            if get_job_attempt(message.job_id, message.attempt, conn=conn) is not None:
                return self._result(message, "duplicate")
            claimed = claim_job_attempt(
                conn,
                job_id=message.job_id,
                expected_version=int(job["version"]),
                stage=message.stage,
                attempt_count=message.attempt,
                worker_kind=self.worker_kind,
                provider=str(job.get("provider") or "image"),
                model=str(job.get("model") or "") or None,
                started_at=started_at,
            )
            if claimed is None:
                return self._result(message, "stale")
            create_job_attempt(
                job_id=message.job_id, attempt_number=message.attempt,
                stage=message.stage, worker_kind=self.worker_kind, status="running",
                started_at=started_at, conn=conn,
            )
            append_job_event(
                message.job_id, "worker_image_payload_rejected",
                {"attempt": message.attempt, "error_code": error_code},
                from_status="queued", to_status="running", stage=message.stage, conn=conn,
            )
        self._persist_failure(
            message, exc, error_code, expected_version=int(claimed["version"])
        )
        return self._result(message, "failed")

    @staticmethod
    def _result(message: JobStageMessage, status: str) -> dict[str, Any]:
        return {
            "status": status,
            "job_id": message.job_id,
            "stage": message.stage,
            "attempt": message.attempt,
            "dispatch_id": message.dispatch_id,
        }

    def handle_poll(self, message, job):
        return self.async_worker.handle_poll(message,job)

    def handle_import(self, message, job):
        return self.async_worker.handle_import(message,job)
