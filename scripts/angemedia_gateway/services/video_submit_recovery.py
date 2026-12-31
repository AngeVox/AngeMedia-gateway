"""Reconcile abandoned worker stages using only an original, verified upstream receipt.

Reconciliation runs inside the dispatcher outbox transaction. Non-billable poll
and import stages can be continued; a new provider submission cannot.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
import time

from .. import config as C
from ..queue.contracts import QueueDispatchEnvelope
from ..queue.settings import WORKER_TASK_NAME
from ..config_metadata import FLOAT_KEYS
from ..queue.messages import JobStageMessage
from ..repositories.assistant_action_execution import job_intent_digest
from ..repositories.job_attempts import finish_job_attempt, get_job_attempt
from ..repositories.jobs import transition_job_in_connection
from ..repositories.video_job_origins import VideoOriginRejected, external_task_digest, get_video_job_origin
from .video_stage_transition import ContinuationConflict, persist_video_stage


def submit_lease_expiry():
    # Allow reference preparation, the configured provider call and the local
    # receipt transaction to finish before a crashed owner may be reconciled.
    return (datetime.now(timezone.utc) + timedelta(
        seconds=3 * max(1.0, float(C.VIDEO_PROVIDER_TIMEOUT)) + 120,
    )).isoformat()


def persist_known_receipt(write, *args, expires_at, **kwargs):
    """Retry only the local CAS transaction, never the billable call."""
    remaining = (datetime.fromisoformat(expires_at) - datetime.now(timezone.utc)).total_seconds()
    deadline = time.monotonic() + max(0, remaining)
    while True:
        try:
            return write(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            if ((getattr(exc, 'sqlite_errorcode', 0) & 255) not in
                    (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline):
                raise
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))


def verified_stage_message(conn, job, attempt):
    """Verify the job, attempt, outbox and immutable provider/connection receipt as one fact."""
    if (not attempt or attempt['status'] != 'running' or attempt['worker_kind'] != job['worker_kind']
            or attempt['stage'] != job['stage'] or attempt['attempt_number'] != job['attempt_count']
            or not job['external_task_id']):
        return None
    origin = get_video_job_origin(job['id'], conn=conn)
    try:
        dispatch_id = json.loads(attempt['detail_json'])['dispatch_id']
        if not isinstance(dispatch_id, str) or not dispatch_id:
            return None
        if (not origin or origin['provider'] != job['provider'] or origin['model'] != job['model']
                or not origin['connection_digest'] or origin['intent_digest'] != job_intent_digest(job)
                or origin['external_task_digest'] != external_task_digest(job['external_task_id'])):
            return None
        dispatch = conn.execute('SELECT job_id,topic,payload_json FROM job_dispatches WHERE id=?',
                                (dispatch_id,)).fetchone()
        expected = QueueDispatchEnvelope(job['id'], 'video', job['stage'], 1, job['attempt_count'])
        if (not dispatch or dispatch['topic'] != WORKER_TASK_NAME or dispatch['job_id'] != job['id']
                or json.loads(dispatch['payload_json']) != expected.as_dict()):
            return None
        return JobStageMessage(job_id=job['id'], stage=job['stage'], attempt=job['attempt_count'],
                               dispatch_id=dispatch_id, trace_id=dispatch_id)
    except (ValueError, TypeError, KeyError):
        return None


def _unresolved(conn, job, now):
    submit = job['stage'] == 'video_submit'
    code = 'video_submit_ambiguous' if submit else 'video_followup_unresolved'
    transition_job_in_connection(
        conn, job['id'], expected_version=job['version'], status='failed', stage='finalize',
        error_code=code, error_category='ambiguous_submit' if submit else 'queue_persistence',
        error_message='No verified continuation within recovery limits.',
        human_hint='请核对渠道任务及扣费记录；系统不会重新提交生成。',
        retryable=0, completed_at=now, claim_expires_at='', next_retry_at='',
        gateway_stage=job['stage'], event_type='video_reconciliation_required',
    )
    finish_job_attempt(job_id=job['id'], attempt_number=job['attempt_count'], status='failed',
                       completed_at=now, error_code=code, conn=conn)
    return 'failed'


def recover_stage(conn, job, attempt, now, received=None):
    message = verified_stage_message(conn, job, attempt)
    if message and received is not None and (
            message.dispatch_id != received.dispatch_id or message.attempt != received.attempt):
        return 'stale'
    if message is None or job['attempt_count'] >= job['max_attempts']:
        return _unresolved(conn, job, now)
    conn.execute('SAVEPOINT video_reconciliation')
    try:
        persist_video_stage(conn, message, job, expected_version=job['version'],
            next_stage='video_poll' if job['stage'] == 'video_submit' else job['stage'],
            task_id=job['external_task_id'], provider_status=job['provider_status'], available_at=now,
            attempt_status='succeeded' if job['stage'] == 'video_submit' else 'failed',
            error_code='' if job['stage'] == 'video_submit' else 'video_followup_lease_expired')
    except (ContinuationConflict, VideoOriginRejected, ValueError):
        # Malformed per-job metadata must not block unrelated outbox rows.
        # Operational/DB failures still escape and roll back the outer transaction.
        conn.execute('ROLLBACK TO video_reconciliation')
        return _unresolved(conn, job, now)
    finally:
        conn.execute('RELEASE video_reconciliation')
    return 'scheduled'


def recover_video_submissions(conn, *, now, limit):
    """Bounded, leased, worker-only recovery. Never enqueue a new submission."""
    # A pre-lease worker may still be alive during a rolling update. Give it
    # at least the largest supported provider timeout before reconciling.
    maximum = max(float(C.VIDEO_PROVIDER_TIMEOUT), FLOAT_KEYS['VIDEO_PROVIDER_TIMEOUT'][1])
    cutoff = (datetime.fromisoformat(now) - timedelta(seconds=3 * maximum + 120)).isoformat()
    rows = conn.execute(
        "SELECT j.* FROM jobs j LEFT JOIN job_attempts a ON a.job_id=j.id "
        "AND a.attempt_number=j.attempt_count WHERE j.kind='video' AND j.provider='agnes_video' "
        "AND j.status='running' AND j.stage IN ('video_submit','video_poll','asset_import') "
        "AND j.worker_kind IN ('local','celery') AND "
        "((j.stage='video_submit' AND j.error_code='video_submit_dispatch_pending') OR "
        "(j.claim_expires_at>'' AND j.claim_expires_at<=?) OR "
        "(COALESCE(j.claim_expires_at,'')='' AND a.status='running' AND a.stage=j.stage "
        "AND a.started_at<=?)) ORDER BY j.updated_at,j.id LIMIT ?",
        (now, cutoff, max(1, min(int(limit), 100))),
    ).fetchall()
    for row in rows:
        job = dict(row)
        recover_stage(conn, job, get_job_attempt(job['id'], job['attempt_count'], conn=conn), now)
