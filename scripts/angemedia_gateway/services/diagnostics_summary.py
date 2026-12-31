"""Safe Admin diagnostics summary for Studio."""
from __future__ import annotations

from contextlib import closing
from stat import S_ISDIR
from ipaddress import ip_address
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

from .. import config as C
from ..version import __version__
from ..db.connection import db_connect
from ..helpers import now_iso
from ..job_sanitizer import sanitize_error_text
from ..queue.backend_factory import create_queue_backend
from ..queue.diagnostics import queue_diagnostics
from ..queue.settings import QueueSettings
from ..repositories.settings import BUILTIN_PROVIDER_CONFIG_KEYS, builtin_provider_enabled, list_custom_providers
from .dashboard_summary import DashboardSummaryService
from .maintenance_retention import retention_preview


class DiagnosticsSummaryService:
    """Build a small diagnostics payload without raw env/config/path exposure."""

    RECENT_DISPATCH_LIMIT = 5

    def __init__(self, dashboard: DashboardSummaryService | None = None) -> None:
        self.dashboard = dashboard or DashboardSummaryService()

    def summary(self) -> dict[str, Any]:
        summary = self._summary(self.dashboard.summary())
        summary["media"]["generated_url"] = self._generated_url_summary()
        return summary

    def assistant_summary(self) -> dict[str, Any]:
        """保持诊断合同，同时避免为助手递归扫描媒体目录。"""
        return self._summary(self.dashboard.operational_summary())

    def assistant_queue_summary(self) -> dict[str, Any]:
        return {
            "queue": self._queue_summary(self.dashboard.queue_summary()),
            "dispatches": self._dispatch_summary(),
        }

    def _summary(self, dashboard: dict[str, Any]) -> dict[str, Any]:
        queue = self._queue_summary(dashboard.get("queue") or {})
        database = self._database_summary()
        media = self._media_summary()
        passed = (
            database["reachable"] is True
            and (queue.get("backend") == "disabled" or queue.get("healthy") is True)
            and all(item["is_directory"] is True for item in media.values())
        )
        return {
            "health": {
                "status": "ok" if passed else "degraded",
                "scope": "local_configuration_and_connectivity",
                "checked_at": now_iso(),
                "worker_liveness_verified": False,
                "media_write_verified": False,
                "generation_verified": False,
            },
            "runtime": self._runtime_summary(),
            "queue": queue,
            "database": database,
            "media": media,
            "providers": self._provider_summary(),
            "recent_failed_jobs": dashboard.get("recent_failed_jobs", []),
            "dispatches": self._dispatch_summary(),
            "maintenance": self._maintenance_summary(),
        }

    def _runtime_summary(self) -> dict[str, Any]:
        return {
            "app": "AngeMedia Gateway",
            "version": __version__,
        }

    def _queue_summary(self, queue_counts: dict[str, Any]) -> dict[str, Any]:
        try:
            settings = QueueSettings.from_env()
            if settings.enabled:
                broker = queue_diagnostics(create_queue_backend(settings), settings)
                scope = "broker_connection" if settings.backend == "celery" else "local_backend_configuration"
            else:
                broker = {**settings.safe_summary(), "healthy": None, "error_code": None}
                scope = "disabled"
        except Exception:
            broker = {
                "enabled": None,
                "backend": "unavailable",
                "healthy": False,
                "error_code": "queue_diagnostics_unavailable",
            }
            scope = "unavailable"
        return {
            **broker,
            "check_scope": scope,
            "checked_at": now_iso(),
            "worker_liveness_verified": False,
            "active_total": int(queue_counts.get("active_total") or 0),
            "status_counts": dict(queue_counts.get("status_counts") or {}),
            "kind_counts": dict(queue_counts.get("kind_counts") or {}),
        }

    def _database_summary(self) -> dict[str, Any]:
        try:
            with closing(db_connect()) as conn:
                conn.execute("SELECT 1").fetchone()
        except Exception:
            return {"state": "error", "configured": True, "reachable": False}
        return {"state": "ok", "configured": True, "reachable": True}

    def _media_summary(self) -> dict[str, Any]:
        return {
            "generated": self._path_summary(C.OUTPUT_DIR),
            "uploads": self._path_summary(C.UPLOAD_DIR),
        }

    @staticmethod
    def _generated_url_summary() -> dict[str, Any]:
        # 仅回显可公开的地址前缀，不使用请求 Host，也不探测目标地址。
        base = C.PUBLIC_BASE_URL
        try:
            url = urlsplit(base)
            host = url.hostname
            if (url.scheme not in {"http", "https"} or not host or url.username is not None
                    or url.password is not None or "?" in base or "#" in base
                    or any(char.isspace() or ord(char) < 32 for char in base)):
                return {"prefix": None, "scope": "invalid"}
            url.port  # 触发非法端口校验。
        except ValueError:
            return {"prefix": None, "scope": "invalid"}
        host = host.rstrip(".")
        local = host == "localhost" or host.endswith(".localhost")
        try:
            address = ip_address(host)
            local = address.is_loopback or address.is_unspecified
        except ValueError:
            pass
        return {"prefix": f"{base}/generated/", "scope": "local" if local else "configured"}

    def _path_summary(self, value: Any) -> dict[str, bool | None]:
        path = Path(value)
        try:
            is_directory = S_ISDIR(path.stat().st_mode)
            exists = True
        except (FileNotFoundError, NotADirectoryError):
            exists = is_directory = False
        except OSError:
            exists = is_directory = None
        return {
            "configured": True,
            "exists": exists,
            "is_directory": is_directory,
            # 只做路径检查，不创建文件；目录存在不能证明挂载可写或有剩余容量。
            "writable": False if is_directory is False else None,
            "write_verified": False,
        }

    def _provider_summary(self) -> dict[str, Any]:
        custom = [self._custom_provider_item(item) for item in list_custom_providers(include_secret=False)]
        builtins = [
            {"id": provider_id, "enabled": builtin_provider_enabled(provider_id)}
            for provider_id in sorted(BUILTIN_PROVIDER_CONFIG_KEYS)
        ]
        return {
            "builtin": builtins,
            "custom": {
                "total": len(custom),
                "enabled": sum(1 for item in custom if item.get("enabled")),
            },
            "custom_providers": custom[:10],
        }

    def _custom_provider_item(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": sanitize_error_text(item.get("id"), limit=80),
            "name": sanitize_error_text(item.get("name"), limit=120),
            "provider_type": sanitize_error_text(item.get("provider_type"), limit=80),
            "default_model": sanitize_error_text(item.get("default_model"), limit=120),
            "enabled": bool(item.get("enabled")),
            "last_test_status": sanitize_error_text(item.get("last_test_status"), limit=80),
            "last_test_at": item.get("last_test_at"),
        }

    def _dispatch_summary(self) -> dict[str, Any]:
        with closing(db_connect()) as conn:
            rows = conn.execute(
                "SELECT status,COUNT(*) AS total FROM job_dispatches GROUP BY status"
            ).fetchall()
            recent = conn.execute(
                "SELECT id,job_id,topic,status,attempt_count,last_error,updated_at "
                "FROM job_dispatches WHERE last_error IS NOT NULL OR status='failed' "
                "ORDER BY updated_at DESC,id DESC LIMIT ?",
                (self.RECENT_DISPATCH_LIMIT,),
            ).fetchall()
        return {
            "status_counts": {str(row["status"]): int(row["total"]) for row in rows},
            "recent_errors": [self._dispatch_error_item(dict(row)) for row in recent],
        }

    def _dispatch_error_item(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item.get("id"),
            "job_id": item.get("job_id"),
            "topic": sanitize_error_text(item.get("topic"), limit=120),
            "status": sanitize_error_text(item.get("status"), limit=40),
            "attempt_count": int(item.get("attempt_count") or 0),
            "last_error": sanitize_error_text(item.get("last_error"), limit=240),
            "updated_at": item.get("updated_at"),
        }

    def _maintenance_summary(self) -> dict[str, Any]:
        try:
            preview = retention_preview({"older_than_days": 30, "limit": 500})
        except Exception:
            return {"state": "unavailable"}
        return {
            "state": "ok",
            "older_than_days": preview.get("older_than_days"),
            "jobs": preview.get("jobs", {}),
            "assistant": preview.get("assistant", {}),
            "assets_deleted": 0,
            "media_files_deleted": 0,
        }
