"""Authoritative image execution input, separate from sanitized job presentation.

Only validated creative text is stored privately; the rest of the immutable
request must survive metadata sanitization byte-for-value without mutation.
"""
import json
from contextlib import closing
from hashlib import sha256

from ..db.connection import db_connect
from ..execution_text import ensure_legacy_payload_safe, validate_image_text_fields, UnsafeExecutionText, validate_configured_input
from ..job_sanitizer import sanitize_job_value
from ..media_execution_scope import MediaExecutionRejected
from ..job_submission import canonical_submission_json

FIELD='execution_payload_sha256'

def prepare_image_payload(payload, *, conn=None):
    if FIELD in payload:
        raise UnsafeExecutionText()
    if not isinstance(payload['request'].get('prompt'),str) or not payload['request']['prompt'].strip():
        raise UnsafeExecutionText()
    validate_image_text_fields(payload['request'])
    validate_configured_input(payload['request'],conn=conn)
    canonical=canonical_submission_json(payload)
    projection=sanitize_job_value(payload)
    # Only the validated /imagine prompt/negative field can differ. All remaining
    # changes (remote signed locators, unsupported keys or truncation) are refused.
    expected=json.loads(canonical)
    for field in ('prompt','negative_prompt'):
        if field in expected['request']:
            expected['request'][field]=projection['request'][field]
    if expected!=projection:
        raise UnsafeExecutionText()
    projection[FIELD]=sha256(canonical.encode()).hexdigest()
    texts={field:payload['request'][field] for field in ('prompt','negative_prompt') if field in payload['request']}
    return projection, canonical_submission_json(texts)

def save_image_payload(conn, job_id, canonical):
    conn.execute('INSERT INTO image_execution_payloads(job_id,payload_json) VALUES(?,?)',(job_id,canonical))

def _load_image_payload(job, *, conn):
    projection=json.loads(job['input_json'])
    marker=projection.get(FIELD)
    row=conn.execute('SELECT payload_json FROM image_execution_payloads WHERE job_id=?',(job['id'],)).fetchone()
    if marker is None and row is None:
        ensure_legacy_payload_safe(projection)
        validate_image_text_fields(projection['request'])
        validate_configured_input(projection['request'],conn=conn)
        return projection
    if marker is None or row is None:
        raise UnsafeExecutionText()
    texts=json.loads(row['payload_json'])
    if (not isinstance(texts,dict) or set(texts) != set(projection['request']) & {'prompt','negative_prompt'}):
        raise UnsafeExecutionText()
    payload=dict(projection)
    payload.pop(FIELD)
    payload['request']={**projection['request'],**texts}
    rebuilt,_=prepare_image_payload(payload,conn=conn)
    if rebuilt!=projection or rebuilt[FIELD]!=marker:
        raise UnsafeExecutionText()
    return payload

def load_image_payload(job, *, conn=None):
    if conn is None:
        # All private input, validation and grant facts come from one database
        # (respecting any explicit readonly_database scope).
        with closing(db_connect()) as connection:
            return load_image_payload(job,conn=connection)
    try:
        return _load_image_payload(job,conn=conn)
    except (UnsafeExecutionText,ValueError,KeyError,TypeError):
        bound=bool(conn.execute("SELECT 1 FROM assistant_action_execution_grants WHERE job_id=? UNION ALL "
            "SELECT 1 FROM assistant_actions WHERE job_id=? LIMIT 1",(job['id'],job['id'])).fetchone())
        if bound:
            raise MediaExecutionRejected('action_execution_payload_changed') from None
        raise UnsafeExecutionText() from None
