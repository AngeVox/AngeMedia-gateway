"""Thin Celery task wrappers around the worker domain runtime."""
from __future__ import annotations

from typing import Any
import time

from celery.exceptions import Reject

from ..queue.celery_app import celery_app
from ..queue.settings import WORKER_TASK_NAME
from ..services.worker_runtime import WorkerRuntime
from ..services.worker_claim import WorkerClaimBusy


def _get_runtime() -> WorkerRuntime:
    from ..services.job_stage_registry import default_job_stage_registry

    return WorkerRuntime(registry=default_job_stage_registry())


@celery_app.task(
    name=WORKER_TASK_NAME,
    ignore_result=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def execute_job_stage(message: Any) -> dict[str, Any]:
    try:
        return _get_runtime().handle(message)
    except WorkerClaimBusy as exc:
        # Keep the exact durable delivery (same stage, dispatch and attempt).
        # Acknowledging or scheduling a different job here would lose the task.
        # A small bounded pause prevents a hot retry loop during lock contention.
        time.sleep(1.0)
        raise Reject("worker claim temporarily blocked", requeue=True) from exc
