"""即时API的真实执行记录与原子结果落盘；复用job和来源收据，不创建队列或重提请求。"""
import logging
from contextlib import nullcontext

from .. import config as C
from ..video_delivery import COMPLETED_PROVIDER_STATUSES, VideoDeliveryPending, remote_output_url, delivered_status
from ..media import is_generated_local_url
from ..db.connection import db_transaction
from ..helpers import now_iso, safe_json
from ..media_execution_scope import MediaExecutionRejected
from ..providers.errors import ProviderTaskFailed
from ..providers.catalog.snapshot import get_snapshot
from ..reference_images import UnsafeImageReference
from ..repositories.assets import list_assets
from ..repositories.jobs import get_job, transition_job_in_connection
from ..repositories.video_job_origins import DIRECT_VIDEO_ORIGIN, direct_request_digest, bind_video_job_origin
from .video_submit_failure import classify_video_submit_failure
from .video_polling import video_output_summary, FAILED_PROVIDER_STATUSES
from .video_result_file import prepared_result_file
from .video_file_proof import VideoFileChanged
from .video_output_owner import video_storage_id
from .video_execution import VideoProviderDisabled

log = logging.getLogger('angemedia-gateway')


def begin_direct_video(request, *, lifecycle, started_at, request_hash, request_hash_version):
    summary = {name: getattr(request, name) for name in ('model','mode','height','width','num_frames','frame_rate',
        'seconds','size','aspect_ratio','wait_for_completion')}
    summary.update(origin_kind=DIRECT_VIDEO_ORIGIN, request_digest=direct_request_digest(request),
                   has_image=bool(request.image or request.images),
                   image_count=len(request.images) if request.images else int(bool(request.image)))
    job_id = lifecycle.create(catalog_digest=get_snapshot().digest, kind='video', status='running', provider='agnes_video', model=request.model,
        prompt=request.prompt, input_json=safe_json(summary), started_at=started_at,
        request_hash=request_hash, request_hash_version=request_hash_version)
    return get_job(job_id)


def accept_direct_video(job, submitted):
    """实际任务号与来源摘要同事务保存；响应已受理后绝不回到生成入口。"""
    with db_transaction(immediate=True) as conn:
        bind_video_job_origin(conn, job['id'], submitted.task_id)
        return transition_job_in_connection(conn, job['id'], expected_version=job['version'], status='running',
            external_task_id=submitted.task_id, provider_status=submitted.provider_status,
            output_json=video_output_summary(task_id=submitted.task_id, provider_status=submitted.provider_status))


def note_direct_failure(job, error, *, accepted=False, prepared=True, result_pending=False):
    """尽力保存固定诊断；诊断写失败不能抹掉原取消或已受理任务的恢复身份。"""
    human_hint = ""
    if accepted and isinstance(error, ProviderTaskFailed):
        code, category, status = 'video_generation_failed', 'provider_failure', 'failed'
    elif accepted and isinstance(error, VideoDeliveryPending):
        code, category, status = error.code, 'delivery_pending', 'running'
        human_hint = '尚未交付可用视频。请稍后查询原任务，不要重新生成。'
    elif accepted:
        code = 'video_result_persistence_pending' if result_pending else 'video_wait_interrupted'
        if not job.get('external_task_id'): code = 'video_submit_persistence_pending'
        category, status = 'local_persistence' if result_pending else 'local_wait', 'running'
    elif isinstance(error, MediaExecutionRejected):
        code, category, status = error.code, 'provider_identity', 'failed'
    elif isinstance(error, VideoProviderDisabled):
        code, category, status = 'video_provider_disabled', 'provider_disabled', 'failed'
    elif not prepared or isinstance(error, UnsafeImageReference):
        code, category, status = 'video_execution_preparation_failed', 'invalid_request', 'failed'
    else:
        failure = classify_video_submit_failure(error)
        code, category = failure.error_code, failure.error_category
        human_hint = failure.human_hint
        # 未知结果继续占用原活动意图，普通请求重放不能因为本地超时而再次生成。
        status = 'running' if code == 'video_submit_ambiguous' else 'failed'
    try:
        with db_transaction(immediate=True) as conn:
            current = get_job(job['id'], conn=conn)
            if current is None or current['version'] != job['version'] or current['status'] != 'running':
                return
            fields = dict(error_code=code, error_message=code, error_category=category, human_hint=human_hint, retryable=0)
            if accepted and isinstance(error, ProviderTaskFailed) and error.provider_status in FAILED_PROVIDER_STATUSES:
                fields.update(provider_status=error.provider_status,
                              output_json=video_output_summary(task_id=job['external_task_id'], provider_status=error.provider_status))
            if isinstance(error, VideoDeliveryPending):
                fields.update(provider_status=error.provider_status, output_json=video_output_summary(
                    task_id=job['external_task_id'], provider_status=error.provider_status))
            if status == 'failed': fields.update(stage='finalize', completed_at=now_iso())
            transition_job_in_connection(conn, job['id'], expected_version=job['version'], status=status, **fields)
    except Exception as persistence_error:
        log.warning('direct video diagnostic write failed: job_id=%s error_type=%s',job['id'],type(persistence_error).__name__)


def persist_direct_video(job, request, result, *, duration_ms, started_at, record, cache, save, storage_id=None):
    """原响应策略不变；生成记录、缓存、作品与job结果一并提交。"""
    status = str(result.get('status') or 'unknown')
    local_path = result.get('local_path')
    preparation = (prepared_result_file(job['id'], local_path, lookup_assets=list_assets)
                   if request.wait_for_completion else nullcontext(None))
    try:
        with preparation as proof, db_transaction(immediate=True) as conn:
            current = get_job(job['id'], conn=conn)
            if not current or any(current[k] != job[k] for k in (
                    'version', 'kind', 'provider', 'model', 'external_task_id', 'input_json', 'stage', 'status')):
                raise RuntimeError('Video job changed before collection')
            if request.wait_for_completion and video_storage_id(current, result['task_id'], conn=conn) != storage_id:
                raise RuntimeError('Video receipt owner changed before collection')
            assets = []
            if proof is not None:
                if local_path:
                    save(media_type='video', result=result, prompt=request.prompt, model=request.model, provider='agnes_video',
                         duration_ms=duration_ms, job_id=job['id'], conn=conn, video_proof=proof)
                assets = [a for a in list_assets(job_id=job['id'], media_type='video', conn=conn) if proof.asset_url(a)]
            if request.wait_for_completion:
                # Successful localization needs a persisted, readable asset. Remote-only
                # delivery needs a validated link, not a provider's completion flag.
                if status.lower() not in COMPLETED_PROVIDER_STATUSES or not (
                    assets or (not C.AUTO_DOWNLOAD_GENERATED and not result.get('localized')
                               and remote_output_url(result.get('video_url')) and not is_generated_local_url(result['video_url']))
                ):
                    raise VideoDeliveryPending(status, download=bool(local_path or remote_output_url(result.get('video_url'))))
                if assets:
                    result.update(video_url=C.PUBLIC_BASE_URL + assets[0]['url_path'], localized=True)
            result["provider_status"] = status
            result["status"] = delivered_status(status, delivered=request.wait_for_completion, job_status="running")
            record_id = record(media_type='video', prompt=request.prompt, enhanced_prompt=None, model=request.model,
                status=result["status"], result=result, task_id=result['task_id'], provider='agnes_video', request_model=request.model,
                input_mode=request.mode or ('image' if request.image or request.images else 'text'),
                duration_ms=duration_ms, started_at=started_at, job_id=job['id'], conn=conn, direct_result=True)
            cache(result['task_id'], request.prompt, request.model, status, result, duration_ms=duration_ms, conn=conn)
            fields = dict(output_json=video_output_summary(task_id=result['task_id'], provider_status=status,
                asset_count=len(assets), history_id=record_id),
                provider_status=status, duration_ms=duration_ms)
            if request.wait_for_completion:
                fields.update(stage='finalize', completed_at=now_iso())
            transition_job_in_connection(conn, job['id'], expected_version=job['version'],
                status='succeeded' if request.wait_for_completion else 'running', **fields)
            if assets:
                proof.require_current(proof.path, job_id=job['id'])
    except VideoFileChanged as exc:
        raise VideoDeliveryPending(status, download=True) from exc
    return record_id
