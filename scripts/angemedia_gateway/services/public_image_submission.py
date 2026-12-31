"""Durable opt-in replay for the synchronous public image API.

A reserved key is never released to execute a new generation, even after crash
or cleanup. Only a safe, job-bound delivered result can be returned on replay.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from contextvars import ContextVar
from urllib.parse import unquote, urlparse

from fastapi import HTTPException

from .. import config as C
from ..assistant_async import settle_on_cancel
from ..db.connection import db_transaction
from ..helpers import now_iso
from ..job_submission import submission_intent_hash
from ..job_sanitizer import sanitize_error_text
from ..media_response import IMAGE_B64_MAX_BYTES, decode_image_b64, decode_svg_b64
from .generation_assets import generated_output_file


_JOB_ID = ContextVar('public_image_submission_job_id', default=None)
_KEY = re.compile(r'[!-~]{1,128}')
_FIELDS = ('created', 'provider', 'model', 'request_model', 'duration_ms',
           'output_format', 'frame_count', 'animation_duration_ms', 'history_id', 'job_id')


def current_public_image_job_id():
    return _JOB_ID.get()


def public_image_submission_active():
    return _JOB_ID.get() is not None


def _error(status, code, job_id=None):
    detail = {'code': code, 'retryable': False}
    if job_id:
        detail['job_id'] = job_id
    if code.startswith('image_idempotency_'):
        detail['human_hint'] = '同一提交键不会再次生成；请核对原任务记录。'
    return HTTPException(status_code=status, detail=detail)


def _identity(principal, raw_key, req):
    if not principal:
        raise _error(401, 'image_idempotency_principal_unavailable')
    if not isinstance(raw_key, str) or not _KEY.fullmatch(raw_key):
        raise _error(400, 'invalid_image_idempotency_key')
    try:
        # Include explicitly supplied fields: omitted vs explicit default can have
        # different adapter semantics. JSON ordering has no execution significance.
        intent = submission_intent_hash(req.model_dump(mode='json', exclude_unset=True))
    except (ValueError, TypeError):
        raise _error(400, 'invalid_image_idempotency_intent') from None
    key_hash = submission_intent_hash(['image-generations-v1', principal, raw_key])
    return key_hash, intent


def _reserve(key_hash, intent):
    with db_transaction(immediate=True) as conn:
        row = conn.execute('SELECT intent_hash,job_id,delivered FROM public_image_submissions WHERE key_hash=?',
                           (key_hash,)).fetchone()
        if row is None:
            job_id = uuid.uuid4().hex
            conn.execute('INSERT INTO public_image_submissions(key_hash,intent_hash,job_id,created_at) VALUES(?,?,?,?)',
                         (key_hash, intent, job_id, now_iso()))
            return job_id, None, False
        if row['intent_hash'] != intent:
            raise _error(409, 'image_idempotency_conflict')
        job_id = row['job_id']
        reply = conn.execute('SELECT response_json,asset_digest FROM public_image_replies WHERE key_hash=? AND job_id=?',
                             (key_hash, job_id)).fetchone()
        if reply is not None:
            return job_id, dict(reply), True
        job = conn.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
        if row['delivered']:
            raise _error(410, 'image_idempotency_result_unavailable', job_id)
        if job is None or job['status'] in {'queued', 'running'}:
            # No recovery proof: never race the original request, nor guess an
            # abandoned reservation is safe to submit again.
            raise _error(409, 'image_idempotency_unresolved', job_id)
        raise _error(410, 'image_idempotency_result_unavailable', job_id)


def _file_digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _owned_url(url, job_id):
    parsed = urlparse(str(url))
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError('unsafe replay URL')
    base = urlparse(C.PUBLIC_BASE_URL)
    if parsed.scheme or parsed.netloc:
        if (parsed.scheme, parsed.netloc) != (base.scheme, base.netloc):
            raise ValueError('external result URL cannot be replayed')
    path = unquote(parsed.path)
    if parsed.scheme or parsed.netloc:
        prefix = unquote(base.path).rstrip('/')
        if prefix and not path.startswith(prefix + '/'):
            raise ValueError('result does not match public base URL')
        if prefix:
            path = path[len(prefix):]
    if not path.startswith('/generated/'):
        raise ValueError('result is not a local generated URL')
    with db_transaction() as conn:
        row = conn.execute('SELECT relative_path FROM assets WHERE job_id=? AND url_path=?',
                           (job_id,path)).fetchone()
    if row is None:
        raise ValueError('result has no job-owned asset')
    file = generated_output_file(str(C.OUTPUT_DIR / row['relative_path']))
    if file is None or file.stat().st_size > C.MEDIA_DOWNLOAD_MAX_BYTES:
        raise ValueError('job asset unavailable')
    return _file_digest(file)


def _safe_reply(result, job_id):
    if not isinstance(result, dict) or result.get('job_id') != job_id:
        raise ValueError('result identity missing')
    data = result.get('data')
    if not isinstance(data,list) or len(data) != 1 or not isinstance(data[0],dict):
        raise ValueError('invalid result')
    item = data[0]
    digest = None
    if item.get('b64_json'):
        value = item['b64_json']
        if result.get('output_format') == 'svg':
            decode_svg_b64(value)
        else:
            decode_image_b64(value, max_bytes=IMAGE_B64_MAX_BYTES)
        clean = {'b64_json': value}
    else:
        digest = _owned_url(item.get('url'), job_id)
        clean = {'url': item['url']}
    body = {k: sanitize_error_text(result[k], limit=512) if isinstance(result[k], str) else result[k]
            for k in _FIELDS if k in result and isinstance(result[k], (str, int, float, type(None)))}
    body['data'] = [clean]
    return body, digest


def _store_reply(key_hash, job_id, result):
    body, digest = _safe_reply(result, job_id)
    raw = json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    # A single bounded image, not an unbounded copy of the upstream response.
    if len(raw.encode('utf-8')) > ((IMAGE_B64_MAX_BYTES+2)//3)*4 + 65536:
        raise ValueError('replay response exceeds limit')
    with db_transaction(immediate=True) as conn:
        job = conn.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()
        if job is None or job['status'] != 'succeeded':
            raise ValueError('generation result not committed')
        conn.execute('INSERT INTO public_image_replies VALUES(?,?,?,?)', (key_hash,job_id,raw,digest))
        conn.execute('UPDATE public_image_submissions SET delivered=1 WHERE key_hash=?', (key_hash,))
    return body


def _replay(reply, job_id):
    try:
        body = json.loads(reply['response_json'])
        current, digest = _safe_reply(body, job_id)
        if digest != reply['asset_digest']:
            raise ValueError('original asset changed')
        return current
    except (ValueError, OSError, RuntimeError, KeyError):
        raise _error(410, 'image_idempotency_result_unavailable', job_id) from None


async def generate_public_image_once(req, *, principal, raw_key, generate):
    key_hash, intent = _identity(principal, raw_key, req)
    job_id, reply, replay = await settle_on_cancel(asyncio.to_thread(_reserve, key_hash, intent))
    if replay:
        return await asyncio.to_thread(_replay, reply, job_id)
    token = _JOB_ID.set(job_id)
    try:
        result = await generate(req)
        try:
            return await settle_on_cancel(asyncio.to_thread(_store_reply, key_hash, job_id, result))
        except Exception:
            # Never rerun: it may already have been charged, even if the reply
            # cannot be safely retained or the database is currently unavailable.
            raise _error(502, 'image_idempotency_result_unavailable', job_id) from None
    finally:
        _JOB_ID.reset(token)
