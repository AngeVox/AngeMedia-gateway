"""Admin read-model assembly helpers."""
from __future__ import annotations

import asyncio
import os
from typing import Any

from .. import config as C
from ..runtime import refresh_runtime
from ..providers.catalog.snapshot import CatalogSnapshotUnavailable, get_catalog
from .provider_runtime_config import ProviderRuntimeConfigService
from ..providers.runtime_config import resolve_provider_runtime_config
from ..security import generate_gateway_key
from .assistant_config_service import assistant_config_summary
from .provider_status_probe import PROVIDER_STATUS_CONCURRENCY, enrich_custom_provider_status
from ..repositories.settings import (
    BUILTIN_PROVIDER_CONFIG_KEYS,
    builtin_provider_enabled,
    config_snapshot,
    get_config,
    delete_custom_provider as delete_custom_provider_state,
    list_custom_providers,
    set_builtin_provider_enabled,
    set_config_many,
    update_custom_provider_enabled,
    update_custom_provider_sort,
)


# UI ordering only. Routing, aliases, display names and account state are not defined here.
_BUILTIN_STUDIO_ORDER = {"siliconflow": 10, "modelscope": 20, "agnes_image": 40,
                         "openai_image": 50, "agnes_video": 60, "bytedance": 70,
                         "pollinations": 90, "mock": 99}


PROVIDER_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "openai-images",
        "name": "OpenAI Images 兼容",
        "description": "标准 /v1/images/generations 接口，适合 OpenAI、转发站或兼容代理。",
        "provider_type": "openai_image",
        "payload": {
            "name": "OpenAI Images",
            "base_url": "https://api.openai.com/v1",
            "default_model": "gpt-image-2.5-sunburst",
            "sort_order": 100,
        },
    },
    {
        "id": "new-api-images",
        "name": "New-API 图片渠道",
        "description": "New-API 中已接入图片模型时可用；按你的部署替换根地址和模型名。",
        "provider_type": "openai_image",
        "payload": {
            "name": "New-API Images",
            "base_url": "https://your-new-api.example.com/v1",
            "default_model": "gpt-image-2.5-sunburst",
            "sort_order": 110,
        },
    },
    {
        "id": "custom-images",
        "name": "自定义图片服务",
        "description": "任何返回 data[0].url 或 data[0].b64_json 的 OpenAI Images 兼容服务。",
        "provider_type": "openai_image",
        "payload": {
            "name": "Custom Images",
            "base_url": "https://example.com/v1",
            "default_model": "your-image-model",
            "sort_order": 120,
        },
    },
]


class AdminService:
    def builtin_configured(self, provider_id: str) -> bool:
        if provider_id == "mock":
            return True
        if provider_id not in BUILTIN_PROVIDER_CONFIG_KEYS:
            return False
        if resolve_provider_runtime_config(provider_id).api_key:
            return True
        # The status view reports configured credentials even while execution
        # is disabled. Older installs save these keys in the gateway settings.
        legacy_key = {
            "siliconflow": "SILICONFLOW_API_KEY", "modelscope": "MODELSCOPE_API_KEY",
            "agnes_image": "AGNES_API_KEY", "agnes_video": "AGNES_API_KEY",
            "openai_image": "OPENAI_IMAGE_API_KEY",
        }.get(provider_id)
        if not legacy_key:
            return False
        default = getattr(C, legacy_key)
        if provider_id == "openai_image":
            default = os.getenv("OPENAI_API_KEY", default)
        return bool(get_config(legacy_key, default))

    def builtin_provider_rows(self) -> list[dict[str, Any]]:
        catalog = get_catalog()
        rows: list[dict[str, Any]] = []
        for entry in catalog.providers:
            # The installed adapters, not an editable UI label, decide which
            # connections receive the local administrative projection.
            if entry.id not in BUILTIN_PROVIDER_CONFIG_KEYS and entry.id != "mock":
                continue
            models = [m for m in catalog.models if m.provider == entry.id]
            enabled = builtin_provider_enabled(entry.id)
            configured = self.builtin_configured(entry.id)
            media = "video" if entry.media_types == ("video",) else "image"
            rows.append({
                "id": entry.id,
                "name": entry.display_name,
                "provider_type": f"built_in_{media}",
                "category": "视频" if media == "video" else "图片",
                "description": entry.notes,
                "aliases": list(dict.fromkeys(alias for m in models for alias in m.aliases)),
                "sort_order": _BUILTIN_STUDIO_ORDER.get(entry.id, 100),
                "type": "built_in",
                "source": "built_in",
                "default_model": ProviderRuntimeConfigService.default_model(entry.id, catalog),
                "enabled": enabled,
                "configured": configured,
                "ready": bool(enabled and configured),
                "removable": False,
                "last_test_status": "configured" if configured else "missing_config",
                "last_response_ms": 0,
            })
        rows.sort(key=lambda row: row["sort_order"])
        return rows

    def custom_provider_status_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for provider in list_custom_providers(include_secret=False):
            provider.pop("api_key", None)
            enabled = bool(provider.get("enabled"))
            configured = bool(provider.get("base_url") and provider.get("default_model"))
            row = {
                **provider,
                "type": provider.get("provider_type", "openai_image"),
                "source": "custom",
                "category": "图片",
                "aliases": [f"custom:{provider['id']}"],
                "ready": bool(enabled and configured),
                "configured": configured,
                "removable": True,
            }
            rows.append(row)
        return rows

    @staticmethod
    def provider_studio_summary(provider: dict[str, Any] | None) -> dict[str, Any] | None:
        if provider is None:
            return None
        is_builtin = provider.get("source") == "built_in" or provider.get("type") == "built_in"
        api_key_configured = bool(provider.get("configured")) if is_builtin else bool(
            provider.get("api_key_configured") or provider.get("api_key")
        )
        return {
            "id": provider.get("id"),
            "name": provider.get("name"),
            "provider_type": provider.get("provider_type"),
            "enabled": bool(provider.get("enabled")),
            "api_key_configured": api_key_configured,
            # 自定义兼容接口允许匿名；型号也可在创作时显式覆盖。
            "configuration_complete": bool(provider.get("base_url")) if not is_builtin else api_key_configured,
            "default_model": provider.get("default_model"),
            "capabilities": provider.get("capabilities") or {},
            "sort_order": provider.get("sort_order"),
            "last_test_status": provider.get("last_test_status"),
            "last_response_ms": provider.get("last_response_ms"),
            "last_test_at": provider.get("last_test_at"),
            "created_at": provider.get("created_at"),
            "updated_at": provider.get("updated_at"),
        }

    def provider_studio_summaries(self, providers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [summary for provider in providers if (summary := self.provider_studio_summary(provider)) is not None]

    def provider_templates(self) -> list[dict[str, Any]]:
        return PROVIDER_TEMPLATES

    def custom_providers(self) -> list[dict[str, Any]]:
        return self.provider_studio_summaries(list_custom_providers(include_secret=False))

    def admin_config(self) -> dict[str, Any]:
        return {
            "settings": config_snapshot(mask=True),
            "db_file": str(C.DB_FILE),
            "upload_dir": str(C.UPLOAD_DIR),
            "output_dir": str(C.OUTPUT_DIR),
            "assistant": assistant_config_summary(),
            "custom_providers": list_custom_providers(include_secret=False),
            "provider_templates": PROVIDER_TEMPLATES,
        }

    def save_config(self, settings: dict[str, Any]) -> dict[str, Any]:
        set_config_many(settings)
        refresh_runtime()
        return self.admin_config()

    def create_gateway_key(self, save: bool) -> dict[str, Any]:
        key = generate_gateway_key()
        if save:
            set_config_many({"GATEWAY_API_KEY": key})
            refresh_runtime()
            return {"saved": True, "key_preview": key[:7] + "****" + key[-4:]}
        return {"key": key, "saved": False}

    def set_provider_enabled(self, provider_id: str, enabled: bool) -> dict[str, Any] | None:
        if provider_id in BUILTIN_PROVIDER_CONFIG_KEYS:
            if enabled:
                get_catalog()  # Enabling is never a degraded-catalog operation.
            set_builtin_provider_enabled(provider_id, enabled)
            refresh_runtime()
            try:
                row = next((row for row in self.builtin_provider_rows() if row["id"] == provider_id), None)
            except CatalogSnapshotUnavailable:
                if enabled:
                    raise
                row = None
            if row is None:
                return {
                    "id": provider_id, "enabled": builtin_provider_enabled(provider_id),
                    "api_key_configured": self.builtin_configured(provider_id),
                    "catalog_available": False,
                }
            return self.provider_studio_summary(row)
        if enabled:
            get_catalog()
        return self.provider_studio_summary(update_custom_provider_enabled(provider_id, enabled))

    def sort_provider(self, provider_id: str, sort_order: int) -> dict[str, Any]:
        return self.provider_studio_summary(update_custom_provider_sort(provider_id, sort_order)) or {}

    def delete_provider(self, provider_id: str) -> bool:
        return delete_custom_provider_state(provider_id)

    async def provider_status(self) -> dict[str, Any]:
        built_in = self.builtin_provider_rows()
        semaphore = asyncio.Semaphore(PROVIDER_STATUS_CONCURRENCY)
        custom_status = await asyncio.gather(*(
            enrich_custom_provider_status(provider, semaphore=semaphore)
            for provider in self.custom_provider_status_rows()
        ))
        return {"built_in": built_in, "custom": custom_status, "data": [*built_in, *custom_status]}
