"""Image generation orchestration."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

from ..error_diagnostics import classify_provider_error
from ..assistant_async import settle_on_cancel
from ..db.connection import db_transaction
from ..repositories.job_events import append_job_event
from ..repositories.jobs import get_job, transition_job_in_connection
from ..execution_text import UnsafeExecutionText, validate_configured_input, validate_image_text_fields
from .image_delivery import image_storage_scope, prepare_image_delivery
from .image_dispatch import ImageDispatchFailure, image_failure_diagnostic
from .public_image_submission import current_public_image_job_id, public_image_submission_active
from .sync_image_recovery import recover_interrupted_sync_images, owned_sync_image, sync_duplicate, SYNC_OWNER
from ..helpers import now_iso, safe_json
from ..media import localize_image_result, maybe_to_b64
from ..providers.custom import generate_custom_openai_image
from ..repositories.generations import record_generation
from ..repositories.settings import get_custom_provider
from ..request_hash_builders import (
    build_image_request_hash_payload,
    build_legacy_image_request_hash_payload_v1,
)
from ..routing import resolve_chain
from ..providers.catalog.snapshot import get_snapshot
from ..schemas import ImageRequest
from ..security import redact_secret_text
from .generation_assets import safe_output_json, save_generated_asset
from .image_execution import (
    CustomProviderNotFound,
    ImageExecutionService,
    ImagePlanChanged,
    ImageProvidersFailed,
    InvalidImageRequest,
    NoImageProviderAvailable,
    build_image_execution_plan,
)
from .job_catalog import catalog_request
from .job_lifecycle import JobLifecycle
from .request_dedupe import (
    IMAGE_REQUEST_HASH_VERSION,
    REQUEST_HASH_VERSION,
    request_hash_fields,
)


@catalog_request
async def create_image(
    req: ImageRequest,
    *,
    providers: Mapping[str, Any],
    resolve_chain_func: Callable[[str | None], list[Any]] = resolve_chain,
    get_custom_provider_func: Callable[..., dict[str, Any] | None] = get_custom_provider,
    generate_custom_image_func: Callable[..., Any] = generate_custom_openai_image,
    localize_image_result_func: Callable[..., Any] = localize_image_result,
    maybe_to_b64_func: Callable[..., Any] = maybe_to_b64,
    record_generation_func: Callable[..., str] = record_generation,
    save_generated_asset_func: Callable[..., None] = save_generated_asset,
    job_lifecycle: JobLifecycle | None = None,
) -> dict[str, Any]:
    # Validation, orphan reconciliation and planning may all read a local/NAS database.
    # to_thread preserves the request's pinned catalog, identity and execution scope.
    plan = await settle_on_cancel(asyncio.to_thread(
        _prepare_plan, req, resolve_chain_func, get_custom_provider_func,
    ))
    executor = ImageExecutionService(
        providers=providers,
        get_custom_provider_func=get_custom_provider_func,
        generate_custom_image_func=generate_custom_image_func,
        localize_image_result_func=localize_image_result_func,
        maybe_to_b64_func=maybe_to_b64_func,
        provider_enabled_func=lambda _provider: True,  # already resolved during planning
    )
    lifecycle = job_lifecycle or JobLifecycle()
    async with owned_sync_image(current_public_image_job_id()) as job_id:
        dispatched = False
        try:
            admitted = await settle_on_cancel(asyncio.to_thread(
                _admit_image, req, plan, lifecycle, job_id,
            ))
            if not isinstance(admitted, str):
                return admitted
            with image_storage_scope(job_id):
                dispatched = True
                execution = await executor.execute(req, plan)
            return await settle_on_cancel(asyncio.to_thread(
                _complete_image_success, req, execution, job_id,
                record_generation_func, save_generated_asset_func,
            ))
        except asyncio.CancelledError:
            # A cancellation does not prove a provider rejected a request. A completed
            # success must also survive cancellation during the final commit.
            await settle_on_cancel(asyncio.to_thread(
                _settle_image_cancellation, job_id, dispatched, lifecycle,
            ))
            raise
        except Exception as exc:
            # A failed admission rolled back both writes. Do not queue another
            # writer on a busy DB for a job that was never accepted.
            if dispatched:
                fallback = "custom_provider_failure" if plan.mode == "custom" else "all_providers_failed"
                await settle_on_cancel(asyncio.to_thread(_mark_image_failure, job_id, exc, fallback, lifecycle))
            raise


def _prepare_plan(req, resolve_chain_func, get_custom_provider_func):
    try:
        request_data = req.model_dump(exclude_none=True)
        validate_image_text_fields(request_data)
        validate_configured_input(request_data)
    except UnsafeExecutionText as exc:
        raise InvalidImageRequest(str(exc)) from None
    recover_interrupted_sync_images()
    return build_image_execution_plan(req, resolve_chain_func=resolve_chain_func,
                                      get_custom_provider_func=get_custom_provider_func)


def _admit_image(req, plan, lifecycle, job_id):
    # Preserve exactly the previous request identities for both route families.
    route = {"provider_mode": plan.mode}
    if plan.mode == "custom":
        route.update(custom_provider_id=plan.custom_provider_id, custom_default_model=plan.custom_default_model)
    else:
        route["resolved_chain"] = [{"provider": provider, "model": model} for provider, model in plan.routes]
    current = request_hash_fields(build_image_request_hash_payload(req, **route), version=IMAGE_REQUEST_HASH_VERSION)
    legacy = request_hash_fields(build_legacy_image_request_hash_payload_v1(req, **route), version=REQUEST_HASH_VERSION)
    keyed = public_image_submission_active()
    digest = get_snapshot().digest
    with db_transaction(immediate=True) as conn:
        if not keyed:
            duplicate = sync_duplicate(conn, (current, legacy))
            if duplicate is not None:
                return duplicate
        identifier = lifecycle.create(
            conn=conn, job_id=job_id, catalog_digest=digest, kind="image", status="queued",
            worker_kind=SYNC_OWNER, dedupe_scope="submission" if keyed else "content", prompt=req.prompt,
            input_json=safe_json({"model": req.model, "size": req.size, "response_format": req.response_format}),
            request_hash=current[0], request_hash_version=current[1],
        )
        lifecycle.transition(
            identifier, conn=conn, expected_version=0, status="running",
            provider=plan.provider, model=plan.model, started_at=now_iso(),
        )
        return identifier


def _complete_image_success(req, execution, job_id, record_generation_func, save_generated_asset_func):
    result = execution.result
    try:
        with prepare_image_delivery(result, job_id=job_id, require_local=req.response_format == "url") as proof:
            with db_transaction(immediate=True) as conn:
                job = get_job(job_id, conn=conn)
                if not job or job["status"] != "running" or job["worker_kind"] != SYNC_OWNER:
                    raise RuntimeError("sync_image_not_owned")
                record_id = record_generation_func(
                    media_type="image", prompt=req.prompt, enhanced_prompt=None, model=execution.model,
                    status="completed", result=result, provider=execution.provider, request_model=execution.request_model,
                    input_mode=execution.input_mode, duration_ms=execution.duration_ms,
                    started_at=execution.started_at, job_id=job_id, conn=conn,
                )
                save_generated_asset_func(
                    media_type="image", result=result, prompt=req.prompt, model=execution.model,
                    provider=execution.provider, duration_ms=execution.duration_ms, job_id=job_id,
                    conn=conn, image_proof=proof,
                )
                final = {**result, "history_id": record_id}
                transition_job_in_connection(
                    conn, job_id, expected_version=job["version"], status="succeeded", provider=execution.provider,
                    model=execution.model, output_json=safe_output_json(final), completed_at=now_iso(),
                    duration_ms=execution.duration_ms,
                )
    except Exception as exc:
        raise ImageDispatchFailure("delivery") from exc
    result.update(history_id=record_id, job_id=job_id)
    return result


def _finish_if_owned(job_id, lifecycle, *, status, submission=None, **fields):
    with db_transaction(immediate=True) as conn:
        existing = get_job(job_id, conn=conn)
        if not existing or existing["worker_kind"] != SYNC_OWNER or existing["status"] not in ("queued", "running"):
            return
        lifecycle.transition(job_id, conn=conn, expected_version=existing["version"], status=status,
                             completed_at=now_iso(), **fields)
        if submission:
            append_job_event(job_id, "image_submission_diagnostic", {"submission": submission},
                             stage=fields["gateway_stage"], conn=conn)


def _settle_image_cancellation(job_id, dispatched, lifecycle):
    if not dispatched:
        _finish_if_owned(job_id, lifecycle, status="canceled", retryable=0)
        return
    # Dispatch may already have been accepted. Do not change channel or retry.
    _mark_image_failure(job_id, ImageDispatchFailure("ambiguous"), "image_submit_ambiguous", lifecycle)


def _mark_image_failure(job_id, exc, fallback_code, lifecycle):
    detail = "; ".join(exc.errors) if isinstance(exc, ImageProvidersFailed) else str(exc)
    error_msg = redact_secret_text(detail)[:500]
    if isinstance(exc, ImagePlanChanged):
        fallback_code, diagnostic = exc.code, exc.diagnostic
    else:
        diagnostic = image_failure_diagnostic(exc) or classify_provider_error(error_msg)
    fields = {}
    if isinstance(exc, ImageDispatchFailure):
        exc.job_id = job_id
        fields.update(provider=exc.provider, model=exc.model)
        fallback_code = exc.code
    elif isinstance(exc, ImageProvidersFailed) and exc.last_target:
        fields.update(zip(("provider", "model"), exc.last_target))
    _finish_if_owned(
        job_id, lifecycle, status="failed", submission=diagnostic.get("submission"), error_code=fallback_code,
        error_message=error_msg, error_category=diagnostic["error_category"], human_hint=diagnostic["human_hint"],
        retryable=int(bool(diagnostic["retryable"])), gateway_stage=diagnostic["gateway_stage"], **fields,
    )
