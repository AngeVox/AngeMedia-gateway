"""Read-only tool registry and executor for the AngeMedia assistant.

The assistant never executes arbitrary shell commands or Provider mutations.
Every tool is registered explicitly, checked against the selected skill's
``allowed_tools`` list, and sanitized again before it reaches an LLM or UI.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ..error_diagnostics import classify_provider_error
from ..assistant_async import settle_on_cancel
from ..job_sanitizer import sanitize_error_text
from ..providers.catalog.snapshot import get_catalog
from ..providers.catalog.api import model_api_response
from ..providers.catalog.policy import policy_api_response
from ..db.connection import db_transaction
from ..helpers import now_iso
from ..repositories.assets import list_assets, summarize_assets
from ..repositories.job_attempts import list_job_attempts
from ..repositories.job_dispatches import summarize_job_dispatches
from ..repositories.jobs import get_job
from ..repositories.settings import list_custom_providers
from ..security import redact_secret_text, validate_task_id
from .assistant_knowledge_base import catalog_media_type, catalog_overview_query, identity_query, search_assistant_knowledge
from .assistant_config_service import configured_assistant_model
from .assistant_skills import AssistantSkill
from .assistant_network_probe import probe_builtin_provider_network
from .diagnostics_summary import DiagnosticsSummaryService
from .provider_connection_test import probe_builtin_provider_connection
from .provider_runtime_config import ProviderRuntimeConfigService

ToolHandler = Callable[[dict[str, Any]], Any]

_SENSITIVE_KEY_PARTS = (
    "api_key", "apikey", "password", "secret", "authorization", "cookie", "token",
    "input_json", "output_json", "request_hash", "local_path", "raw_body", "provider_raw",
    "broker_url", "base_url_override",
)
_LOCAL_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:root|home|tmp|var|mnt|vol\d*|app)(?:/[^\s,;，。)]*)?")
_WINDOWS_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s,;，。]+")
_DATA_URL_RE = re.compile(r"data:[A-Za-z0-9.+/-]+;base64,[A-Za-z0-9+/=_-]+", re.I)
_SIGNED_URL_RE = re.compile(
    r"https?://[^\s]+(?:[?&](?:x-amz-|signature=|sig=|token=|key=|expires=)[^\s]*)",
    re.I,
)


class AssistantToolError(RuntimeError):
    pass


class AssistantToolNotFound(AssistantToolError):
    pass


@dataclass(frozen=True)
class AssistantToolDefinition:
    name: str
    handler: ToolHandler
    read_only: bool = True


@dataclass(frozen=True)
class AssistantToolResult:
    tool: str
    status: str
    summary: str
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "status": self.status,
            "summary": self.summary,
            "data": self.data,
        }


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key or "").strip().lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _sanitize_string(value: Any, *, limit: int = 1200) -> str:
    text = redact_secret_text(str(value or ""))
    text = re.sub(r"\bAuthorization\b(?:\s*:\s*Bearer\s+[^\s,;]+)?", "[redacted auth]", text, flags=re.I)
    text = _DATA_URL_RE.sub("[redacted data url]", text)
    text = _SIGNED_URL_RE.sub("[redacted signed url]", text)
    text = _WINDOWS_PATH_RE.sub("[redacted local path]", text)
    text = _LOCAL_PATH_RE.sub("[redacted local path]", text)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text[:limit]


def sanitize_assistant_tool_value(value: Any, *, depth: int = 0, max_depth: int = 6) -> Any:
    if depth > max_depth:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _sanitize_string(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 100:
                break
            if _is_sensitive_key(key):
                continue
            out[str(key)[:128]] = sanitize_assistant_tool_value(item, depth=depth + 1, max_depth=max_depth)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_assistant_tool_value(item, depth=depth + 1, max_depth=max_depth) for item in list(value)[:50]]
    return _sanitize_string(value)


def _controlled_asset_path(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.query or parsed.fragment:
        return None
    path = parsed.path if parsed.scheme or parsed.netloc else text
    if path.startswith(("/generated/", "/uploads/")):
        return path[:512]
    return None


def _require_job_id(args: dict[str, Any]) -> str:
    try:
        return validate_task_id(str(args.get("job_id") or ""))
    except ValueError as exc:
        raise AssistantToolError("invalid job id") from exc


def _job_safe_summary(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    job_id = _require_job_id(args)
    asset_limit = 10
    with db_transaction() as conn:
        job = get_job(job_id, conn=conn)
        if job is None:
            raise AssistantToolNotFound("job not found")
        assets = list_assets(job_id=job_id, limit=asset_limit, offset=0, conn=conn)
        asset_count = summarize_assets(job_id=job_id, conn=conn)["total"]
        attempts = list_job_attempts(job_id, limit=5, conn=conn)
        dispatch = summarize_job_dispatches(job_id, conn=conn)
    asset_paths = [
        path
        for path in (_controlled_asset_path(item.get("url_path")) for item in assets)
        if path
    ]
    data = {
        "job_id": job_id,
        "kind": job.get("kind"),
        "status": job.get("status"),
        "stage": job.get("stage"),
        "provider": sanitize_error_text(job.get("provider"), limit=128),
        "model": sanitize_error_text(job.get("model"), limit=160),
        "provider_status": sanitize_error_text(job.get("provider_status"), limit=96),
        "error_code": sanitize_error_text(job.get("error_code"), limit=128),
        "error_category": sanitize_error_text(job.get("error_category"), limit=128),
        "human_hint": sanitize_error_text(job.get("human_hint"), limit=300),
        "retryable": bool(job.get("retryable")),
        "gateway_stage": sanitize_error_text(job.get("gateway_stage"), limit=128),
        "attempt_count": int(job.get("attempt_count") or 0),
        "max_attempts": int(job.get("max_attempts") or 0),
        "worker_kind": sanitize_error_text(job.get("worker_kind"), limit=64),
        "external_task_present": bool(job.get("external_task_id")),
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "completed_at": job.get("completed_at"),
        "observed_at": now_iso(),
        "asset_count": asset_count,
        "asset_count_scope": "local_linked_records",
        "asset_page_count": len(assets),
        "asset_page_limit": asset_limit,
        "asset_has_more": asset_count > len(assets),
        "asset_paths": asset_paths,
        "asset_file_access_verified": False,
        "recent_attempts": [
            {
                "attempt": item.get("attempt_number"),
                "stage": item.get("stage"),
                "status": item.get("status"),
                "error_code": sanitize_error_text(item.get("error_code"), limit=128),
                "retry_at": item.get("retry_at"),
            }
            for item in attempts
        ],
        "dispatch": dispatch,
    }
    summary = '已读取本地任务与投递记录；无关联作品仅表示当前未找到本地作品记录，不证明上游未生成或未扣费。'
    return data, summary


def _failure_diagnostic(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    job_id = _require_job_id(args)
    job = get_job(job_id)
    if job is None:
        raise AssistantToolNotFound("job not found")
    classification = {
        "error_category": job.get("error_category"),
        "human_hint": job.get("human_hint"),
        "retryable": bool(job.get("retryable")),
        "gateway_stage": job.get("gateway_stage"),
    }
    classification_source = "recorded" if classification["error_category"] else "unclassified"
    if not classification["error_category"] and job.get("error_message"):
        inferred = classify_provider_error(sanitize_error_text(job.get("error_message"), limit=500))
        classification["error_category"] = inferred.get("error_category")
        classification["human_hint"] = (
            "该分类来自旧错误文本推断，不能确认提交结果或是否可重试。"
            "如需再次提交，请先核对原任务及渠道扣费记录。"
        )
        classification_source = "legacy_text_inference"
    data = {
        "job_id": job_id,
        "status": job.get("status"),
        "stage": job.get("stage"),
        "error_code": sanitize_error_text(job.get("error_code"), limit=128),
        "error_category": sanitize_error_text(classification.get("error_category"), limit=128),
        "human_hint": sanitize_error_text(classification.get("human_hint"), limit=300),
        "retryable": bool(classification.get("retryable")),
        "classification_source": classification_source,
        "gateway_stage": sanitize_error_text(classification.get("gateway_stage"), limit=128),
        "external_task_present": bool(job.get("external_task_id")),
        "created_at": job.get("created_at"),
        "completed_at": job.get("completed_at"),
        "updated_at": job.get("updated_at"),
        "observed_at": now_iso(),
    }
    summary = '已读取本地诊断记录；可重试标记不代表安全或授权重提。提交未确认时请先核对原任务及扣费。'
    return data, summary


def _diagnostics_summary(_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    data = DiagnosticsSummaryService().assistant_summary()
    runtime = data.get("runtime") or {}
    queue = data.get("queue") or {}
    database = data.get("database") or {}
    summary = (
        f"runtime {runtime.get('version') or 'unknown'}; "
        f"queue={queue.get('backend') or 'unknown'} check_scope={queue.get('check_scope')} healthy={queue.get('healthy')}; "
        f"database_reachable={bool(database.get('reachable'))}"
    )
    return data, summary


def _queue_status(_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    data = DiagnosticsSummaryService().assistant_queue_summary()
    queue = data["queue"]
    summary = (
        f"queue backend={queue.get('backend') or 'unknown'} "
        f"check_scope={queue.get('check_scope')} healthy={queue.get('healthy')} active={int(queue.get('active_total') or 0)}"
    )
    return data, summary


_LOG_SOURCES = {
    "api": "api.log",
    "dispatcher": "dispatcher.log",
    "worker": "worker.log",
}


def _tail_text(path: Path, *, max_bytes: int = 32768, max_lines: int = 80) -> list[str]:
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes))
        raw = handle.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()[-max_lines:]
    return [line for line in (_sanitize_string(item, limit=600) for item in lines) if line]


def _recent_logs(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    requested = str(args.get("source") or "all").strip().lower()
    if requested != "all" and requested not in _LOG_SOURCES:
        raise AssistantToolError("unsupported log source")
    raw_root = str(os.getenv("ANGEMEDIA_LOG_DIR") or "").strip()
    if not raw_root:
        return {"available": False, "sources": []}, "AngeMedia file logs are not configured"
    root = Path(raw_root).expanduser().resolve(strict=False)
    if not root.is_dir():
        return {"available": False, "sources": []}, "AngeMedia log directory is unavailable"
    names = list(_LOG_SOURCES) if requested == "all" else [requested]
    sources = []
    for name in names:
        path = (root / _LOG_SOURCES[name]).resolve(strict=False)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise AssistantToolError("invalid log source path") from exc
        lines = _tail_text(path)
        sources.append({"source": name, "available": path.is_file(), "lines": lines})
    total = sum(len(item["lines"]) for item in sources)
    return {"available": any(item["available"] for item in sources), "sources": sources}, f"recent AngeMedia logs: {total} line(s)"


def _channel_safe_summary(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    requested = str(args.get("provider_id") or "").strip()
    builtins = []
    for item in ProviderRuntimeConfigService().list_configs():
        builtins.append({
            "provider_id": item.get("provider_id"),
            "display_name": item.get("display_name"),
            "media_types": item.get("media_types") or [],
            "enabled": bool(item.get("enabled")),
            "key_configured": bool(item.get("api_key_configured")),
            "base_url_overridden": bool(item.get("base_url_override")),
            "default_model": item.get("default_model_override") or item.get("default_model"),
            "source": "builtin",
            "connection_evidence": item.get("connection_evidence"),
        })
    customs = []
    for item in list_custom_providers(include_secret=False):
        customs.append({
            "provider_id": item.get("id"),
            "display_name": item.get("name"),
            "media_types": ["image"],
            "enabled": bool(item.get("enabled")),
            "key_configured": bool(item.get("api_key")),
            "base_url_overridden": bool(item.get("base_url")),
            "default_model": item.get("default_model"),
            "source": "custom",
        })
    channels = builtins + customs
    if requested:
        channels = [item for item in channels if str(item.get("provider_id")) == requested]
        if not channels:
            raise AssistantToolNotFound("channel not found")
    data = {"channels": channels, "total": len(channels)}
    summary = (
        f"channel {channels[0]['provider_id']}: enabled={channels[0]['enabled']} key_configured={channels[0]['key_configured']}"
        if len(channels) == 1
        else f"{len(channels)} safe channel summaries"
    )
    return data, summary


def _require_builtin_provider_id(args: dict[str, Any]) -> str:
    provider_id = str(args.get("provider_id") or "").strip()
    if not provider_id:
        raise AssistantToolError("provider id is required")
    known = {str(item.get("provider_id") or "") for item in ProviderRuntimeConfigService().list_configs()}
    if provider_id not in known:
        raise AssistantToolError("built-in provider not found")
    return provider_id


async def _provider_connection_test(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    provider_id = _require_builtin_provider_id(args)
    data = await probe_builtin_provider_connection(provider_id)
    status = str(data.get("status") or "unknown")
    return data, f"provider connection {provider_id}: {status}"


async def _network_probe(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    provider_id = _require_builtin_provider_id(args)
    data = await probe_builtin_provider_network(provider_id)
    status = str(data.get("status") or "unknown")
    dns_class = str(data.get("dns_class") or "unknown")
    return data, f"network probe {provider_id}: {status}; dns={dns_class}"


def _find_catalog_model(query: str, catalog):
    wanted = query.strip().lower()
    # Editable labels cannot shadow an actual model ID or a stable selector.
    by_id = next((m for m in catalog.models if m.id.lower() == wanted), None)
    if by_id:
        return by_id
    stable = [m for m in catalog.models if wanted in {m.provider_model.lower(), *(a.lower() for a in m.aliases)}]
    matches = stable or [m for m in catalog.models if m.display_name.lower() == wanted]
    return matches[0] if len(matches) == 1 else None


def _catalog_model_capabilities(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    query = str(args.get("model") or "").strip()
    if not query:
        raise AssistantToolError("model is required")
    catalog = get_catalog()
    model = _find_catalog_model(query, catalog)
    if model is None:
        raise AssistantToolNotFound("model not found in catalog")
    published = model_api_response(model)
    # The same validated catalog projection as Studio. Keep the assistant
    # response compact, and preserve each operation's own reference group limits.
    data = {key: published[key] for key in (
        "provider_model", "media_type", "display_name", "status", "selectable", "capabilities",
        "size_presets", "size", "ref_input_spec", "video_contract", "tags", "policy",
    )}
    data.update({"model_id": published["id"], "provider": published["provider_id"]})
    data["operations"] = {
        name: {
            "supported": spec["supported"],
            "reference_roles": sorted({role for ref in spec["refs"] for role in ref["roles"]}),
            "reference_max_total": spec["refs"][0]["max_total"] if len(spec["refs"]) == 1 else None,
            "refs": [{k: v for k, v in ref.items() if k in {"roles", "max_total", "formats", "required", "provider_format"}}
                     for ref in spec["refs"]],
            "params": {param: {k: v for k, v in detail.items() if v is not None and v != [] and k != "provider_field"}
                       for param, detail in spec["params"].items()},
        }
        for name, spec in published["operations"].items()
    }
    if data["policy"]["review_status"] == "unknown":
        provider = catalog.providers_by_id.get(model.provider)
        if provider is not None:
            data["provider_policy"] = policy_api_response(provider.policy)
    data["evidence_scope"] = "static_catalog"
    data["account_access_verified"] = False
    data["generation_verified"] = False
    supported = [name for name, value in model.capabilities.items() if value]
    return data, f"{model.id}: {', '.join(supported) if supported else 'no declared capabilities'} (catalog only; account access and generation not verified)"


def _catalog_overview(query: str) -> dict[str, Any]:
    # Discovery is deliberately compact; detailed per-model constraints stay
    # in catalog_model_capabilities and are never copied into FAQ text.
    text = query.lower()
    media_type = catalog_media_type(text)
    catalog = get_catalog()
    providers = {provider.id for provider in catalog.providers
                 if provider.id.lower() in text or provider.display_name.lower() in text}
    models = [m for m in catalog.models if m.selectable
              and (media_type is None or m.media_type == media_type)
              and (not providers or m.provider in providers)]
    entries = []
    for model in models:
        entry = {"model_id": model.id, "name": model.display_name, "media_type": model.media_type,
                 "capabilities": [name for name, enabled in model.capabilities.items() if enabled]}
        policy = policy_api_response(model.policy)
        if policy["reviewed_lifecycle"] in {"legacy_unverified", "retired"}:
            entry["reviewed_lifecycle"] = policy["reviewed_lifecycle"]
            entry["review_status"] = policy["review_status"]
        if len(entries) >= 40 or len(json.dumps([*entries, entry], ensure_ascii=False, separators=(",", ":"))) > 4200:
            break
        entries.append(entry)
    return {"models": entries, "selectable_in_catalog": len(models), "truncated": len(entries) < len(models),
            "evidence_scope": "static_catalog", "account_access_verified": False, "generation_verified": False}


def _local_knowledge_base(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise AssistantToolError("knowledge query is required")
    wants_catalog = catalog_overview_query(query)
    limit = int(args.get("limit") or 4)
    hits = search_assistant_knowledge(query, limit=min(limit, 2) if wants_catalog else limit)
    data = {"hits": hits, "count": len(hits), "source_scope": "bundled_public_knowledge"}
    if wants_catalog:
        data["catalog_overview"] = _catalog_overview(query)
    if identity_query(query):
        data["assistant_identity"] = {
            "configured_model_alias": configured_assistant_model() or None,
            "identity_verified": False,
            "note": "The configured alias is not proof of the provider's underlying model.",
        }
    summary = f"local knowledge: {len(hits)} hit(s)" if hits else "No matching public local knowledge was found; this does not establish that the feature or model is absent."
    if wants_catalog:
        summary += f" Static catalog entries: {len(data['catalog_overview']['models'])}; account access not verified."
    return data, summary


class AssistantToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, AssistantToolDefinition] = {}
        for name, handler in (
            ("local_knowledge_base", _local_knowledge_base),
            ("job_safe_summary", _job_safe_summary),
            ("failure_diagnostic", _failure_diagnostic),
            ("diagnostics_summary", _diagnostics_summary),
            ("queue_status", _queue_status),
            ("recent_logs", _recent_logs),
            ("channel_safe_summary", _channel_safe_summary),
            ("catalog_model_capabilities", _catalog_model_capabilities),
            ("provider_connection_test", _provider_connection_test),
            ("network_probe", _network_probe),
        ):
            self.register(AssistantToolDefinition(name=name, handler=handler, read_only=True))

    def register(self, definition: AssistantToolDefinition) -> None:
        if not definition.name or definition.name in self._tools:
            raise ValueError("assistant tool name is invalid or duplicated")
        if not definition.read_only:
            raise ValueError("P1 assistant registry accepts read-only tools only")
        self._tools[definition.name] = definition

    def get(self, name: str) -> AssistantToolDefinition | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))


class AssistantToolExecutor:
    def __init__(self, registry: AssistantToolRegistry | None = None) -> None:
        self.registry = registry or AssistantToolRegistry()

    def _definition(self, skill: AssistantSkill, tool_name: str) -> AssistantToolDefinition:
        if tool_name not in skill.allowed_tools:
            raise AssistantToolError(f"tool is not allowed by skill: {tool_name}")
        definition = self.registry.get(tool_name)
        if definition is None:
            raise AssistantToolError(f"tool is not registered: {tool_name}")
        return definition

    @staticmethod
    def _result(tool_name: str, payload: Any) -> AssistantToolResult:
        try:
            data, summary = payload
        except (TypeError, ValueError) as exc:
            raise AssistantToolError("tool returned an invalid result") from exc
        # Catalog operation presets have one extra level (preset value/label).
        # Keep the existing shape, item limits and redaction of every scalar.
        safe_data = sanitize_assistant_tool_value(data, max_depth=7 if tool_name == "catalog_model_capabilities" else 6)
        if not isinstance(safe_data, dict):
            safe_data = {"result": safe_data}
        return AssistantToolResult(
            tool=tool_name,
            status="done",
            summary=_sanitize_string(summary, limit=240),
            data=safe_data,
        )

    def execute(self, skill: AssistantSkill, tool_name: str, args: dict[str, Any] | None = None) -> AssistantToolResult:
        definition = self._definition(skill, tool_name)
        if inspect.iscoroutinefunction(definition.handler):
            raise AssistantToolError(f"async tool requires execute_async: {tool_name}")
        try:
            payload = definition.handler(dict(args or {}))
            if inspect.isawaitable(payload):
                close = getattr(payload, "close", None)
                if callable(close):
                    close()
                raise AssistantToolError(f"async tool requires execute_async: {tool_name}")
        except AssistantToolError:
            raise
        except Exception as exc:
            raise AssistantToolError(f"tool execution failed: {type(exc).__name__}") from exc
        return self._result(tool_name, payload)
    async def execute_async(
        self,
        skill: AssistantSkill,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> AssistantToolResult:
        definition = self._definition(skill, tool_name)
        if not inspect.iscoroutinefunction(definition.handler):
            # 等待线程收尾再传递取消，不让仍在读取的工具脱离本地容量控制。
            return await settle_on_cancel(asyncio.to_thread(self.execute, skill, tool_name, args))
        try:
            payload = definition.handler(dict(args or {}))
            if inspect.isawaitable(payload):
                payload = await payload
        except AssistantToolError:
            raise
        except Exception as exc:
            raise AssistantToolError(f"tool execution failed: {type(exc).__name__}") from exc
        return self._result(tool_name, payload)


def project_assistant_tool_result(tool_name: str, payload: Any) -> dict[str, Any]:
    """新旧执行入口复用同一结果校验和脱敏投影。"""
    return AssistantToolExecutor._result(tool_name, payload).as_dict()
