"""助手运行的状态、租约凭据及拒绝分类，不依赖模型或HTTP。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from collections.abc import Mapping
from typing import Any

# 用 SQLite 正整数上限表示无次数限制，兼容已有数据库约束和旧运行的显式预算。
UNLIMITED_CALLS = (1 << 63) - 1

ACTIVE_RUN_STATUSES = ("queued", "running", "paused")
TERMINAL_RUN_STATUSES = ("succeeded", "failed", "refused", "canceled", "timed_out", "budget_exceeded")


class AssistantRunError(RuntimeError):
    pass


class RunNotFound(AssistantRunError):
    pass


class RunClosed(AssistantRunError):
    pass


class RunBusy(AssistantRunError):
    pass


class RunLeaseLost(AssistantRunError):
    pass


class RunDeadlineReached(RunLeaseLost):
    pass


class RunRequestConflict(AssistantRunError):
    pass


class RunBudgetExceeded(AssistantRunError):
    pass


@dataclass(frozen=True)
class RunLease:
    run_id: str
    session_id: str
    fence: int
    owner_token: str = field(repr=False)
    # Local execution bound; never persisted or used as a replacement for the owner fence.
    monotonic_deadline: float | None = field(default=None, repr=False, compare=False)

    def deadline_reached(self, now_ms: int, deadline_ms: int) -> bool:
        return (now_ms >= deadline_ms or
                (self.monotonic_deadline is not None and time.monotonic() >= self.monotonic_deadline))


@dataclass(frozen=True)
class RunAdmission:
    run: dict[str, Any]
    created: bool


def require_run_owner(run: Mapping[str, Any] | None, slot: Mapping[str, Any] | None,
                      lease: RunLease) -> None:
    """核对当前执行代际；仅到期收尾可不再要求时限有效，调用者必须持有写锁。"""
    if run is None:
        raise RunNotFound("运行不存在或不属于运行内核")
    if (run["session_id"] != lease.session_id or run["status"] != "running"
        or slot is None
        or slot["run_id"] != lease.run_id or slot["owner_token"] != lease.owner_token
        or slot["fence"] != lease.fence):
        raise RunLeaseLost("运行租约已失效")


def require_owned_run(run: Mapping[str, Any] | None, slot: Mapping[str, Any] | None,
                      lease: RunLease, now_ms: int) -> None:
    """同步仓库与异步检查点共用同一租约判定；调用者必须持有运行库写锁。"""
    require_run_owner(run, slot, lease)
    if lease.deadline_reached(now_ms, run["deadline_ms"]):
        raise RunDeadlineReached("运行总体时限已到达")
    if slot["expires_ms"] <= now_ms:
        raise RunLeaseLost("运行租约已失效")
