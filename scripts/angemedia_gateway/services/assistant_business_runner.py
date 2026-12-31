"""真实业务引擎装配；SDK与类型化工具延迟在线程中加载，运行间不共享主体。"""
from __future__ import annotations

import asyncio

from ..assistant_async import settle_on_cancel
from ..assistant_execution import RunResult
from ..assistant_model_selection import ModelSelectionError, model_selection, selected_model
from ..assistant_diagnostic_scope import DIAGNOSTIC_TOOLS, diagnostic_scope
from ..db.readonly_scope import readonly_database
from ..providers.catalog.snapshot import CatalogSnapshotUnavailable, catalog_scope
from .assistant_business_policy import AssistantPolicyDenied, authorize_business
from .assistant_config_service import resolve_assistant_runtime
from .assistant_business_secrets import configured_secrets
from .assistant_web_search import PublicSearchQueryError, search_secret
from .assistant_web_search_execution import has_web_search_intent, validate_query_for_admission, web_search_requested


class BusinessAssistantRunner:
    def __init__(self, checkpoint_db):
        self.checkpoint_db = checkpoint_db

    def _engine(self, context):
        from .assistant_business_tools import business_tools
        from .assistant_action_tools import action_tools
        from .assistant_image_options import available_image_models, describe_available_image_models, implicit_image_model
        from .assistant_image_schema import capability_image_proposal_args
        from ..repositories.settings import list_custom_providers
        from .assistant_engine import AssistantEngine

        def config():
            with readonly_database(context.repository.db_path):
                return resolve_assistant_runtime()

        with readonly_database(context.repository.db_path):
            secrets = configured_secrets()
        # A search turn cannot combine untrusted web snippets with local
        # operation/diagnostic actions. Normal turns never expose web search.
        searching = web_search_requested(context)
        scope = diagnostic_scope(context.input)
        tools = tuple(tool for tool in business_tools() if (tool.name == "web_search") == searching
                      and (tool.name not in DIAGNOSTIC_TOOLS or (scope and tool.name == scope.tool)))
        if scope:
            # Only this provider was approved by the human. The actual dispatch is checked again against durable input.
            tools = tuple(tool.model_copy(update={"description": tool.description + " Approved provider_id: " + scope.provider_id})
                          if tool.name == scope.tool else tool for tool in tools)
        if not searching:
            selection = model_selection(context.input)
            entry = selected_model(selection) if selection else None
            bound_image = entry is not None and entry.media_type == 'image'
            try:
                with readonly_database(context.repository.db_path):
                    candidates = tuple(available_image_models()) if selection is None or bound_image else ()
                    models = (entry,) if bound_image else candidates
                    implicit = entry if bound_image else implicit_image_model(candidates)
                    custom = () if selection is not None else tuple(
                        {"id": item["id"], "capabilities": item["capabilities"], "has_default": bool(item["default_model"])}
                        for item in list_custom_providers(include_secret=False) if item["enabled"])
                    image_options = ("This turn explicitly selected a video model; do not use propose_image."
                                     if selection is not None and not bound_image else
                                     describe_available_image_models(entry if bound_image else None, candidates=candidates, implicit=implicit))
                schema = capability_image_proposal_args(models, implicit=implicit, custom_channels=custom)
            except CatalogSnapshotUnavailable:
                # An unavailable catalog does not prevent repair-oriented chat.
                # Admission still rejects unknown/unavailable proposal routes.
                if selection is not None:
                    raise
                schema = capability_image_proposal_args(())
                image_options = (
                    "The model catalog is unavailable. Do not recommend a model or attempt a media proposal "
                    "until the catalog is restored. Ordinary creative discussion and local diagnosis remain available."
                )
            actions = action_tools(image_schema=schema)
            if entry is not None:
                if bound_image:
                    note = (f" The user selected image model {entry.id}. Put that exact ID in request.model for a new "
                            "image proposal. No upstream override is needed. For a revision send only the changes.")
                else:
                    note = (f" User explicitly selected catalog model {entry.id}, media type {entry.media_type}, "
                            f"provider {entry.provider}, upstream model {entry.provider_model}. Respect this selection.")
                note += " A choice is not permission to generate."
                actions = tuple(tool.model_copy(update={"description": tool.description + note})
                                if tool.name != 'media_action_list' else tool for tool in actions)
            actions = tuple(tool.model_copy(update={"description": tool.description + " " + image_options})
                            if tool.name == "propose_image" else tool for tool in actions)
            tools += actions
        return AssistantEngine(self.checkpoint_db, tools, config_resolver=config,
                               authorizer=authorize_business, context_schema=type(context), payload_secrets=(*secrets, search_secret()))

    async def __call__(self, context):
        try:
            await authorize_business(context)
        except AssistantPolicyDenied as exc:
            return RunResult("refused", {"error_code": str(exc)})
        searching = has_web_search_intent(context)
        # Revalidate before any engine/checkpoint is opened, including recovered
        # runs admitted under an older query policy. Never downgrade their scope.
        if searching:
            try:
                await settle_on_cancel(asyncio.to_thread(validate_query_for_admission,
                    context.repository.db_path, context.input["web_search_query"]))
            except PublicSearchQueryError:
                return RunResult("failed", {"error_code": "invalid_public_search_query"})
        await context.record_business_scope("search_only" if searching else "read_or_propose")
        # A background turn is not owned by the HTTP task that submitted it.
        # Its planner/tools share one read view, not the lifetime of the runner.
        try:
            selection = model_selection(context.input)
            with catalog_scope(selection.catalog_digest if selection else None, path=context.repository.db_path):
                engine = await settle_on_cancel(asyncio.to_thread(self._engine, context))
                return await engine(context)
        except ModelSelectionError as exc:
            return RunResult("failed", {"error_code": exc.code})
        except CatalogSnapshotUnavailable:
            if selection is None:
                raise
            return RunResult("failed", {"error_code": "model_selection_catalog_changed"})
