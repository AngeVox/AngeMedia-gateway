"""Recover only synchronous image admissions without a live owner.

OS advisory locks are held for the entire request, not guessed from PID or
wall-clock alone. The gateway's SQLite state and lock directory must share
the same local/coherent filesystem across API processes.
"""
import asyncio
from contextlib import ExitStack, asynccontextmanager, contextmanager, closing
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import re
from uuid import uuid4

from .. import config as C
from ..assistant_async import settle_on_cancel
from ..db.connection import db_connect, db_transaction
from ..helpers import now_iso
from ..repositories.jobs import get_job,transition_job_in_connection,find_recent_job_by_request_hash
from fastapi.responses import JSONResponse

SYNC_OWNER = 'sync_image_http'
UNKNOWN_CODE = 'image_submit_ambiguous'
LEGACY_GRACE = timedelta(days=1)

def _lock_path(identifier):
    if not re.fullmatch('[0-9a-f]{32}',identifier):
        raise ValueError('invalid_sync_image_owner')
    directory=C.DB_FILE.parent/'.sync-image-owners'
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    return directory/(identifier+'.lock')

@contextmanager
def _try_lock(identifier):
    path=_lock_path(identifier)
    fd=os.open(path,os.O_RDWR|os.O_CREAT,0o600)
    f=os.fdopen(fd,'r+b')
    try:
        if os.name=='nt':
            import msvcrt
            f.seek(0)
            try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:
                yield False
                return
        else:
            import fcntl
            try:fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True
    finally:
        # close releases the OS lock even after interpreter/process termination.
        f.close()

@contextmanager
def sync_image_owner(identifier=None):
    identifier=identifier or uuid4().hex
    try:
        with _try_lock(identifier) as acquired:
            if not acquired:raise RuntimeError('sync_image_owner_already_active')
            yield identifier
    finally:
        # Unlink only after lock release, and only if no active row still owns it.
        # Recovery rechecks row under SQLite write lock; orphaned files safe to retain.
        try:
            job=get_job(identifier)
            if not job or job['status'] not in ('queued','running'):
                _lock_path(identifier).unlink(missing_ok=True)
        except (OSError,sqlite3.Error):pass

@asynccontextmanager
async def owned_sync_image(identifier=None):
    # The stack retains the handle even if cancellation lands during acquisition.
    # Enter/exit both touch the filesystem; cleanup also reads the jobs database.
    stack = ExitStack()
    try:
        job_id = await settle_on_cancel(asyncio.to_thread(stack.enter_context, sync_image_owner(identifier)))
        yield job_id
    finally:
        await settle_on_cancel(asyncio.to_thread(stack.close))


def _legacy_expired(job):
    try:
        when=datetime.fromisoformat(job['updated_at'].replace('Z','+00:00'))
        if when.tzinfo is None:when=when.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc)-when>=LEGACY_GRACE
    except (ValueError,TypeError,AttributeError):return False

def recover_interrupted_sync_images():
    """No provider operation. No effect on durable queued jobs or live owners."""
    with closing(db_connect()) as c:
        candidates=c.execute("""SELECT id FROM jobs WHERE kind='image' AND stage='admitted'
              AND status IN ('queued','running') AND NOT EXISTS(
              SELECT 1 FROM job_dispatches WHERE job_id=jobs.id)""").fetchall()
    for row in candidates:
        identifier=str(row['id'])
        if not re.fullmatch('[0-9a-f]{32}',identifier):continue
        with _try_lock(identifier) as acquired:
            if not acquired:continue
            with db_transaction(immediate=True) as conn:
                job=get_job(identifier,conn=conn)
                if (not job or job['kind']!='image' or job['stage']!='admitted'
                        or job['status'] not in ('queued','running')
                        or conn.execute('SELECT 1 FROM job_dispatches WHERE job_id=?',(identifier,)).fetchone()):
                    continue
                if job['worker_kind']!=SYNC_OWNER and not _legacy_expired(job):continue
                transition_job_in_connection(conn,identifier,expected_version=job['version'],
                    status='failed',event_type='sync_image_owner_lost',error_code=UNKNOWN_CODE,
                    error_message='原请求进程已退出，无法确认上游是否受理；不会自动再次生成。',
                    error_category='ambiguous_submit',provider_status='acceptance_unknown',
                    human_hint='核查原供应商任务和额度；原请求禁止重发。需要新生成时，请单独确认新的意图。',
                    retryable=0,gateway_stage='submit',completed_at=now_iso())
        try:
            terminal=get_job(identifier)
            if terminal and terminal['status'] not in ('queued','running'):
                _lock_path(identifier).unlink(missing_ok=True)
        except OSError:pass

def sync_duplicate(conn, candidates):
    from .request_dedupe import duplicate_detail
    for request_hash,version in candidates:
        if not request_hash or version is None:continue
        uncertain=conn.execute("""
            SELECT id FROM jobs WHERE kind='image' AND dedupe_scope='content'
              AND request_hash=? AND request_hash_version=? AND status='failed'
              AND error_code IN ('image_submit_ambiguous','image_delivery_failed','image_provider_result_unresolved')
              AND NOT EXISTS(SELECT 1 FROM job_dispatches WHERE job_id=jobs.id)
            ORDER BY created_at DESC LIMIT 1""",(request_hash,version)).fetchone()
        if uncertain:
            existing=get_job(uncertain['id'],conn=conn)
            return JSONResponse(status_code=409,content={'detail':{
                'code':UNKNOWN_CODE,'error_category':'ambiguous_submit','retryable':False,
                'gateway_stage':'submit',
                'human_hint':'原请求可能已被受理，禁止重发；请核对原任务。',
                'existing_job':{'job_id':existing['id'],'kind':'image','status':'failed',
                                'created_at':existing['created_at']}}})
        active=find_recent_job_by_request_hash(kind='image',request_hash=request_hash,request_hash_version=version,
            statuses=('queued','running'),conn=conn)
        if active:
            return JSONResponse(status_code=409,content={'detail':duplicate_detail(active)})
    return None
