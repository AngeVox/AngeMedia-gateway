"""Structured one-run permission supplied by the Studio client; model arguments cannot grant it."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

DIAGNOSTIC_TOOLS = frozenset({"provider_connection_test", "network_probe"})


class DiagnosticApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: Literal["provider_connection_test", "network_probe"]
    provider_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_-]+$")


def diagnostic_scope(payload):
    if not isinstance(payload, dict) or payload.get("web_search_query") is not None:
        return None
    try:
        return DiagnosticApproval.model_validate(payload.get("diagnostic_approval"), strict=True)
    except ValueError:
        return None
