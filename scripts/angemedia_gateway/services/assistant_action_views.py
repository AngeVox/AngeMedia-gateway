"""公开动作只呈现有效参数、能力/费用说明及任务引用；不输出存储载荷或认证信息。"""
from __future__ import annotations

import json

from ..repositories.jobs import get_job
from ..presenters.assistant_jobs import assistant_job_observation


def action_view(conn, action, revision, now_ms):
    # A revision replay returns its immutable review, not a later version's execution receipt.
    current = revision['version'] == action['version']
    status = action['status'] if current else 'superseded'
    if status == 'draft' and revision['expires_ms'] <= now_ms: status = 'expired'
    if status == 'draft' and revision['body_json'] is None: status = 'revoked'
    body = json.loads(revision['body_json']) if revision['body_json'] else None
    job_id = action['job_id'] if current else None
    job = get_job(job_id, conn=conn) if job_id else None
    return {'id': action['id'], 'session_id': action['session_id'], 'status': status,
            'version': revision['version'], 'current_version': action['version'],
            'binding_digest': revision['binding_digest'], 'expires_ms': revision['expires_ms'],
            'catalog_digest': body['admission'].get('catalog_digest') if body else None,
            'review': body['review'] if body else None, 'created_at': action['created_at'],
            'updated_at': action['updated_at'] if current else revision['created_at'],
            'job': (assistant_job_observation(job) if job else {'id': job_id, 'status': 'record_unavailable'}) if job_id else None,
            'confirmed_at': action['confirmed_at'] if current else None,
            'confirmed_acknowledgements': json.loads(action['confirmed_acks_json']) if current and action['confirmed_acks_json'] else []}
