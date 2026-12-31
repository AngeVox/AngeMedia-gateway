"""模型只写提案；稳定原生调用身份、当前租约及完整参数由服务端负责。"""
from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid5

from ..assistant_async import settle_on_cancel
from ..assistant_action_access import ProposalRunAccess
from ..db.readonly_scope import readonly_database
from .assistant_image_options import implicit_image_model
from ..assistant_action_contract import ActionError, PROPOSAL_TOOL_ERRORS, safe_proposal_error_detail
from ..assistant_runtime_contract import RunLeaseLost
from ..assistant_model_selection import ModelSelectionError, model_selection, selected_model
from ..providers.catalog.snapshot import catalog_scope, CatalogSnapshotUnavailable
from .assistant_selected_media import BoundProposalPreparer, reviewed_routes
from .assistant_action_service import AssistantActionService
from .assistant_action_specs import ACTION_TOOLS
from .assistant_action_references import REFERENCE_FIELDS
from .assistant_business_policy import authorize_business, AssistantPolicyDenied

_SPECS = {spec.name: spec for spec in ACTION_TOOLS}


def _reference_summary(review, request):
    # Report the recorded revision, not current file existence or pixel content.
    # One locator can serve multiple roles; per-field slots are not a unique total.
    if not isinstance(review.get('references'), list):
        return None
    fields = {name: len(value) if isinstance(value, list) else 1 for name in REFERENCE_FIELDS
              if (value := request.get(name))}
    return {'scope': 'reviewed_revision', 'unique_count': len(review['references']), 'by_field': fields}


def proposal_summary(action):
    review = action['review'] or {}
    request = review.get('request', {})
    return {'id': action['id'], 'version': action['version'], 'current_version': action['current_version'],
            'status': action['status'], 'kind': review.get('kind'), 'allowed': review.get('allowed', False),
            'blocked_reasons': review.get('blocked_reasons', []), 'prompt_excerpt': request.get('prompt', '')[:240],
            'prompt_is_excerpt': len(request.get('prompt', '')) > 240,
            'parameters': {key: request[key][:160] if isinstance(request[key], str) else request[key]
                           for key in ('model', 'provider_model', 'size', 'seconds', 'aspect_ratio', 'n',
                                       'operation', 'complexity', 'output_format', 'frame_count', 'frame_duration_ms', 'max_images', 'text_recognition') if key in request},
            'has_markup': bool(request.get('markup')), 'has_negative_prompt': bool(request.get('negative_prompt')), 'reference_summary': _reference_summary(review, request),
            'routes': [{'provider': item['provider'], 'model': item['model'][:160]} for item in review.get('routes', [])[:2]],
            'route_count': len(review.get('routes', [])), 'metadata_is_summary': True,
            'cost': review.get('cost'), 'required_acknowledgements': review.get('required_acknowledgements', []),
            'expires_ms': action['expires_ms'], 'job': action['job']}


def _apply(context, name, arguments, call_id):
    context.raise_if_stopped()
    path = context.repository.db_path
    try:
        selection = model_selection(context.input)
        with catalog_scope(selection.catalog_digest if selection else None, path=path):
            entry = selected_model(selection) if selection else None
            return _apply_scoped(context, name, arguments, call_id, entry, selection)
    except ModelSelectionError:
        raise ActionError('model_selection_required') from None
    except CatalogSnapshotUnavailable:
        if selection is None:
            raise
        raise ActionError('model_selection_required') from None


def _apply_scoped(context, name, arguments, call_id, entry, selection):
    path = context.repository.db_path
    constraint = (BoundProposalPreparer(path, kind=entry.media_type,
                    routes=((entry.provider, entry.provider_model),), digest=selection.catalog_digest)
                  if entry else None)
    service = AssistantActionService(db_path=path, preparer=constraint)
    access = ProposalRunAccess(context.repository, context.lease)
    key = uuid5(UUID(context.lease.run_id), name + ':' + call_id).hex
    if name == 'media_action_list':
        page = service.list(context.lease.session_id, access=access, limit=arguments['limit'])
        data = {'items': [proposal_summary(action) for action in page['items']], 'total': page['total']}
        while len(json.dumps(data, ensure_ascii=False)) > 6000 and len(data['items']) > 1:
            data['items'].pop()
        return data
    if name == 'revise_media_proposal':
        # Without a new explicit selection, a model may change creative parameters
        # but may not replace the previously reviewed route set.
        if constraint is None:
            original = service.inspect(arguments['action_id'], access=access)
            if original['version'] == arguments['version'] and original['status'] in {'draft', 'expired'}:
                review = original['review']
                if review is None:
                    raise ActionError('model_selection_required')
                constraint = BoundProposalPreparer(path, kind=review['kind'], routes=reviewed_routes(review))
                service = AssistantActionService(db_path=path, preparer=constraint)
        result = service.revise_patch(arguments['action_id'], arguments['version'], key, arguments['changes'], access=access)
    else:
        kind = 'image' if name == 'propose_image' else 'video'
        # 只导出实际设置项，避免把视频2.5禁止的旧版默认字段重新填入请求。
        request = arguments.request.model_dump(exclude_unset=True)
        if kind == 'image' and entry is not None and entry.media_type == kind and request.get('model') is None:
            # Bind an omitted choice before planning. Any explicit model still passes
            # through normal admission and the reviewed route/digest constraint.
            request['model'] = entry.id
        elif kind == 'image' and entry is None and request.get('model') is None:
            with readonly_database(path):
                implicit = implicit_image_model()
            if implicit is not None:
                request['model'] = implicit.id
        result = service.propose(context.lease.session_id, key, kind, request, access=access)
    action = result['action']
    if constraint is not None:
        # Idempotent replays return existing actions without preparing again. Never
        # present a later changed selection as if it satisfied this older run.
        constraint.check_review(action['review'], action.get('catalog_digest'))
    card = proposal_summary(action)
    summary = {'created': result['created'], 'action': card,
               'requires_human_confirmation': card['status'] == 'draft' and card['allowed']}
    if action['status'] == 'superseded':
        summary['next_step'] = 'media_action_list'
    elif card['status'] == 'draft' and not card['allowed']:
        summary['next_step'] = 'resolve_blocked_reasons'
    return summary


async def execute_action_tool(context, name, arguments, call_id):
    await authorize_business(context)
    spec = _SPECS.get(name)
    if spec is None or not isinstance(call_id, str) or not 1 <= len(call_id) <= 128:
        return {'tool': name, 'status': 'error', 'code': 'unknown_tool'}
    try:
        parsed = spec.schema.model_validate(arguments, strict=True)
    except ValueError:
        return {'tool': name, 'status': 'error', 'code': 'invalid_tool_arguments'}
    # 生成请求保留Pydantic字段来源；列表/修订只需要普通字典。
    values = parsed if name in {'propose_image', 'propose_video'} else parsed.model_dump()
    try:
        data = await settle_on_cancel(asyncio.to_thread(_apply, context, name, values, call_id))
        result = {'tool': name, 'status': 'done', 'data': data}
    except ActionError as error:
        result = {'tool': name, 'status': 'error', 'code': error.code if error.code in PROPOSAL_TOOL_ERRORS else 'proposal_rejected'}
        # Only typed, catalog-owned metadata enters the LLM response. Validate
        # within the same pinned catalog used by the operation.
        if error.detail is not None:
            try:
                selection = model_selection(context.input)
                with catalog_scope(selection.catalog_digest if selection else None, path=context.repository.db_path):
                    detail = safe_proposal_error_detail({**result, 'detail': error.detail})
                if detail is not None:
                    result['detail'] = detail
            except (ModelSelectionError, CatalogSnapshotUnavailable):
                pass
    except (RunLeaseLost, AssistantPolicyDenied):
        raise
    except Exception:
        result = {'tool': name, 'status': 'error', 'code': 'proposal_rejected'}
    await authorize_business(context)
    return result
