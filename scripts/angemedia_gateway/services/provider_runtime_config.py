"""内置渠道运行配置与独立连接证据的管理入口。"""
from __future__ import annotations

from typing import Any

from .. import config as C
from ..providers.catalog.errors import CatalogValidationError
from ..providers.catalog.snapshot import CatalogSnapshotUnavailable, get_catalog
from ..providers.catalog.schema import ProviderCatalog, ProviderCatalogEntry
from ..providers.runtime_config import MODELSCOPE_API_BASE_URL, provider_key_preview, resolve_provider_runtime_config
from ..repositories.provider_runtime_config import (
    clear_provider_runtime_api_key,
    update_provider_runtime_config,
)
from ..repositories.settings import BUILTIN_PROVIDER_CONFIG_KEYS, builtin_provider_enabled
from .provider_connection_evidence import test_and_record_connection
from .provider_display_view import ProviderDisplayView
from .provider_evidence_key import EvidenceKeyUnavailable
from ..providers.endpoint_policy import validate_provider_base_url
from ..video_models import DEFAULT_AGNES_VIDEO_MODEL
from ..providers.catalog.policy import policy_api_response
from ..providers.catalog.api import catalog_api_response


class ProviderRuntimeConfigError(RuntimeError):
    def __init__(self, status_code: int, detail: str | dict[str, str]) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ProviderRuntimeConfigService:
    def catalog_response(self, catalog: ProviderCatalog) -> dict[str, Any]:
        """静态能力与当前本地配置分开投影，不把密钥存在当作账户生成验证。"""
        response = catalog_api_response(catalog)
        view = ProviderDisplayView.read(tuple(entry.id for entry in catalog.providers if self._source(entry) == "builtin"))
        for item in response['providers']:
            entry = catalog.providers_by_id[item['id']]
            builtin = self._source(entry) == 'builtin'
            runtime = view.runtime(entry.id) if builtin else None
            item['runtime'] = {
                'enabled': builtin and view.enabled(entry.id),
                'api_key_configured': bool(runtime and runtime.api_key),
            }
            # 官方账户目录只用于工作台选型，配置的自定义地址仍走原目录。
            if entry.id == 'modelscope' and runtime and runtime.base_url == MODELSCOPE_API_BASE_URL:
                evidence = view.evidence(entry.id)
                item['runtime']['model_directory'] = {
                    key: evidence[key] for key in (
                        'status', 'evidence_state', 'server_time', 'expires_at',
                        'model_list_validated', 'project_model_visibility',
                    ) if key in evidence
                }
        return response

    def list_configs(self) -> list[dict[str, Any]]:
        catalog = self._catalog()
        entries = [entry for entry in catalog.providers if self._source(entry) == "builtin"]
        view = ProviderDisplayView.read(tuple(entry.id for entry in entries))
        return [self._summary(entry, catalog, view) for entry in entries]

    def update_config(self, provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Revocation must commit independently of current catalog health.
        # A Studio form also sends its unchanged URL; never silently discard a
        # change to credentials or routing while pretending that it was saved.
        if provider_id in BUILTIN_PROVIDER_CONFIG_KEYS and self._disable_only(provider_id, payload):
            update_provider_runtime_config(provider_id, enabled=False)
            return self._after_revocation(provider_id)
        catalog = self._catalog()
        entry = self._editable_entry(provider_id, catalog)
        updates: dict[str, Any] = {}
        if "enabled" in payload:
            updates["enabled"] = bool(payload["enabled"])
        if "api_key" in payload:
            api_key = str(payload.get("api_key") or "").strip()
            if len(api_key) > 4096:
                raise ProviderRuntimeConfigError(400, "API Key is too long")
            if api_key:
                updates["api_key"] = api_key
        if "base_url_override" in payload:
            base_url = str(payload.get("base_url_override") or "").strip()
            if base_url:
                try:
                    base_url = validate_provider_base_url(base_url)
                except ValueError as exc:
                    raise ProviderRuntimeConfigError(400, str(exc)) from exc
            updates["base_url_override"] = base_url or None
        if updates:
            update_provider_runtime_config(provider_id, **updates)
        return self._summary(entry, catalog)

    def clear_key(self, provider_id: str) -> dict[str, Any]:
        if provider_id in BUILTIN_PROVIDER_CONFIG_KEYS:
            clear_provider_runtime_api_key(provider_id)
            return self._after_revocation(provider_id)
        catalog = self._catalog()
        entry = self._editable_entry(provider_id, catalog)
        clear_provider_runtime_api_key(provider_id)
        return self._summary(entry, catalog)

    def _after_revocation(self, provider_id: str) -> dict[str, Any]:
        # Catalog display metadata is optional after a successful local write.
        try:
            catalog = get_catalog()
        except CatalogSnapshotUnavailable:
            return self._revocation_status(provider_id)
        entry = catalog.providers_by_id.get(provider_id)
        if entry is None or self._source(entry) != "builtin":
            return self._revocation_status(provider_id)
        return self._summary(entry, catalog)

    @staticmethod
    def _disable_only(provider_id: str, payload: dict[str, Any]) -> bool:
        if payload.get("enabled") is not False or set(payload) - {"enabled", "api_key", "base_url_override"}:
            return False
        if payload.get("api_key"):
            return False
        if "base_url_override" not in payload:
            return True
        runtime = resolve_provider_runtime_config(provider_id)
        requested = str(payload.get("base_url_override") or "").strip().rstrip("/")
        return requested == (runtime.base_url_override or "")

    @staticmethod
    def _revocation_status(provider_id: str) -> dict[str, Any]:
        # This is a positive acknowledgement of the persisted change, NOT a
        # reconstructed catalog entry or a claim that deployment keys are gone.
        runtime = resolve_provider_runtime_config(provider_id)
        return {
            "provider_id": provider_id,
            "enabled": builtin_provider_enabled(provider_id),
            "api_key_configured": bool(runtime.api_key),
            "api_key_preview": provider_key_preview(runtime.api_key),
            "base_url_override": runtime.base_url_override,
            "updated_at": runtime.updated_at,
            "source": "builtin",
            "catalog_available": False,
            "connection_evidence": {
                "provider_id": provider_id, "status": "not_tested",
                "evidence_state": "configuration_changed", "generation_verified": False,
                "model_list_validated": False,
            },
        }

    async def test_connection(self, provider_id: str) -> dict[str, Any]:
        catalog = self._catalog()
        self._editable_entry(provider_id, catalog)
        try:
            return await test_and_record_connection(provider_id)
        except EvidenceKeyUnavailable:
            raise ProviderRuntimeConfigError(503, {"code": "provider_connection_evidence_unavailable"}) from None

    def _catalog(self) -> ProviderCatalog:
        try:
            return get_catalog()
        except CatalogValidationError as exc:
            raise ProviderRuntimeConfigError(500, "Provider catalog is invalid") from exc

    def _editable_entry(self, provider_id: str, catalog: ProviderCatalog) -> ProviderCatalogEntry:
        entry = catalog.providers_by_id.get(provider_id)
        if entry is None:
            raise ProviderRuntimeConfigError(404, "Provider does not exist")
        if self._source(entry) != "builtin":
            raise ProviderRuntimeConfigError(409, "Catalog and reserved providers are read-only")
        return entry

    @staticmethod
    def _source(entry: ProviderCatalogEntry) -> str:
        if entry.status == "reserved":
            return "reserved"
        if entry.ui_group.startswith("builtin"):
            return "builtin"
        return "catalog"

    def _summary(self, entry: ProviderCatalogEntry, catalog: ProviderCatalog,
                 view: ProviderDisplayView | None = None) -> dict[str, Any]:
        if view is None:  # A single-provider acknowledgement after a successful write.
            view = ProviderDisplayView.read((entry.id,))
        runtime = view.runtime(entry.id)
        default_model = self.default_model(entry.id, catalog)
        return {
            "provider_id": entry.id,
            "display_name": entry.display_name,
            "provider_type": entry.ui_group,
            "media_types": list(entry.media_types),
            "enabled": view.enabled(entry.id),
            "api_key_configured": bool(runtime.api_key),
            "api_key_preview": provider_key_preview(runtime.api_key),
            "base_url_override": runtime.base_url_override,
            "default_model": default_model,
            "default_model_policy": policy_api_response(next((model.policy for model in catalog.models if model.provider == entry.id and model.provider_model == default_model), None)),
            "default_model_override": runtime.default_model_override,
            "source": "builtin",
            "updated_at": runtime.updated_at,
            "connection_evidence": view.evidence(entry.id),
        }

    @staticmethod
    def default_model(provider_id: str, catalog: ProviderCatalog) -> str | None:
        configured = {
            "pollinations": C.POLLINATIONS_DEFAULT_MODEL,
            "openai_image": C.OPENAI_IMAGE_MODEL,
            "agnes_image": C.AGNES_IMAGE_MODEL,
            "agnes_video": DEFAULT_AGNES_VIDEO_MODEL,
        }.get(provider_id)
        if configured:
            return configured
        models = [model for model in catalog.models if model.provider == provider_id and model.status != "reserved"]
        models.sort(key=lambda item: (item.default_chain_order is None, item.default_chain_order or 10_000, item.id))
        return models[0].provider_model if models else None
