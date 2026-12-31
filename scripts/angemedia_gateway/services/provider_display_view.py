"""Short-lived read model for an authenticated admin response, not for routing or authorization."""
from __future__ import annotations

import os
from typing import Any

from ..providers.runtime_config import ResolvedProviderRuntimeConfig, resolve_runtime_from_rows
from ..providers.transport_policy import ProviderTransportDecision, resolve_provider_transport
from ..repositories.provider_runtime_config import ProviderDisplayRows, read_display_rows
from ..repositories.provider_transport_config import transport_from_settings, transport_setting_keys
from ..repositories.settings import BUILTIN_PROVIDER_CONFIG_KEYS, enabled_from_settings
from .provider_connection_evidence import connection_evidence_from_row
from .provider_connection_test import ProviderConnectionContext, connection_context_from_config


class ProviderDisplayView:
    def __init__(self, rows: ProviderDisplayRows) -> None:
        self._rows = rows

    @classmethod
    def read(cls, provider_ids: tuple[str, ...]) -> ProviderDisplayView:
        # A video config without its own key may inherit the Agnes image key.
        ids = tuple(dict.fromkeys((*provider_ids, "agnes_image"))) if "agnes_video" in provider_ids else provider_ids
        keys = set(transport_setting_keys(None))
        for provider in ids:
            keys.update(transport_setting_keys(provider))
            if key := BUILTIN_PROVIDER_CONFIG_KEYS.get(provider):
                keys.add(key)
        return cls(read_display_rows(ids, tuple(sorted(keys))))

    def runtime(self, provider_id: str) -> ResolvedProviderRuntimeConfig:
        return resolve_runtime_from_rows(provider_id, self._rows.overrides.get)

    def enabled(self, provider_id: str) -> bool:
        def setting(key: str, default: str) -> str:
            return self._rows.settings[key] if key in self._rows.settings else os.getenv(key, default)
        return enabled_from_settings(provider_id, self._rows.overrides.get(provider_id), setting)

    def evidence(self, provider_id: str) -> dict[str, Any]:
        return connection_evidence_from_row(provider_id, self._rows.evidence.get(provider_id), self._connection_context)

    def _connection_context(self, provider_id: str) -> ProviderConnectionContext:
        return connection_context_from_config(
            provider_id, self.runtime(provider_id), self._rows.overrides.get(provider_id, {}),
            self._rows.overrides.get("agnes_image", {}), self.enabled(provider_id), self._transport,
        )

    def _transport(self, provider_id: str) -> ProviderTransportDecision:
        return resolve_provider_transport(
            provider_config=transport_from_settings(provider_id, self._rows.settings),
            global_config=transport_from_settings(None, self._rows.settings),
        )
