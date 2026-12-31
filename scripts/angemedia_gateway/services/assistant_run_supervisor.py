"""管理有界异步执行、租约及恢复；不实现模型/工具循环，也不依赖SDK。"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace

from ..assistant_async import settle_on_cancel
from ..assistant_execution import RunExecution, RunResult
from ..assistant_runtime_contract import (
    TERMINAL_RUN_STATUSES, RunBudgetExceeded, RunBusy, RunClosed, RunDeadlineReached, RunLeaseLost, RunNotFound,
)
from ..repositories.assistant_runtime import AssistantRunRepository
from .assistant_recovery_loop import is_sqlite_contention, poll_recovery

LOGGER = logging.getLogger(__name__)
Runner = Callable[[RunExecution], Awaitable[RunResult]]


class AssistantRunSupervisor:
    def __init__(self, repository: AssistantRunRepository, runner: Runner, *, concurrency: int = 4,
                 lease_ms: int = 30000, heartbeat_ms: int = 1000):
        if type(concurrency) is not int or not 1 <= concurrency <= 32:
            raise ValueError("并发数必须是1到32的整数")
        if (type(lease_ms) is not int or not 1 <= lease_ms <= 300000
            or type(heartbeat_ms) is not int or not 1 <= heartbeat_ms <= lease_ms // 3):
            raise ValueError("心跳须为正整数且不超过租约的三分之一，租约最多300秒")
        self.repository, self.runner = repository, runner
        self.concurrency, self.lease_ms, self.heartbeat_ms = concurrency, lease_ms, heartbeat_ms
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancel_signals: dict[str, asyncio.Event] = {}
        self._closed = False
        self._serving = False

    @property
    def active_count(self) -> int:
        return sum(not task.done() for task in self._tasks.values())

    async def _db(self, function, *args, **kwargs):
        return await settle_on_cancel(asyncio.to_thread(function, *args, **kwargs))

    def _schedule(self, run_id: str):
        if self._closed:
            raise RuntimeError("运行控制器已关闭")
        existing = self._tasks.get(run_id)
        if existing is not None:
            return existing
        if self.active_count >= self.concurrency:
            raise RunBusy("本进程运行容量已满，请保留持久队列等待")
        signal = asyncio.Event()
        task = asyncio.create_task(self._execute(run_id, signal))
        self._tasks[run_id] = task
        self._cancel_signals[run_id] = signal

        def completed(done):
            if self._tasks.get(run_id) is done:
                self._tasks.pop(run_id)
                self._cancel_signals.pop(run_id, None)
            if not done.cancelled() and done.exception() is not None:
                # 后台任务也取回异常；不把上游错误体或凭据写入日志。
                LOGGER.error("助手运行控制异常：run_id=%s", run_id)

        task.add_done_callback(completed)
        return task

    async def execute(self, run_id: str):
        """尝试执行一个持久运行；调用者断开只取消等待，不取消后台执行。"""
        if self._closed:
            raise RuntimeError("运行控制器已关闭")
        run = await self._db(self.repository.get, run_id)
        if run["status"] in TERMINAL_RUN_STATUSES:
            return run
        return await asyncio.shield(self._schedule(run_id))

    async def cancel(self, run_id: str):
        async def request():
            run = await asyncio.to_thread(self.repository.cancel, run_id)
            if run["status"] == "canceled":
                self.notify_canceled(run_id)
            return run
        return await settle_on_cancel(request())

    def notify_canceled(self, run_id: str) -> None:
        """授权服务已提交取消后唤醒本地执行；其他进程仍由租约心跳发现。"""
        signal = self._cancel_signals.get(run_id)
        if signal is not None:
            signal.set()

    async def _latest(self, run_id):
        try:
            return await self._db(self.repository.get, run_id)
        except RunNotFound:
            return None

    async def _owned_write(self, function, context, *, renewal_until=None, **kwargs):
        """Retry a rolled-back, fenced runtime transaction. Never re-enter the runner."""
        while True:
            try:
                return await self._db(function, context.lease, **kwargs)
            except sqlite3.OperationalError as exc:
                if not is_sqlite_contention(exc):
                    raise
                if context.lease.deadline_reached(self.repository.clock(), context.deadline_ms):
                    raise RunDeadlineReached("运行总体时限已到达") from exc
                if renewal_until is not None and time.monotonic() >= renewal_until:
                    raise RunLeaseLost("无法及时确认续租") from exc
                await asyncio.sleep(min(0.25, self.heartbeat_ms / 1000))

    async def _monitor(self, context, signal, renewal_until):
        # Heartbeats may wait for SQLite. The supervisor's deadline does not wait for them.
        while True:
            try:
                await asyncio.wait_for(signal.wait(), self.heartbeat_ms / 1000)
                return False
            except asyncio.TimeoutError:
                pass
            if context.lease.deadline_reached(self.repository.clock(), context.deadline_ms):
                return True
            try:
                started = time.monotonic()
                await self._owned_write(self.repository.renew, context, renewal_until=renewal_until, lease_ms=self.lease_ms)
                # Conservative local bound. Only the durable lease fence authorizes actual writes.
                renewal_until = started + self.lease_ms / 1000
            except RunDeadlineReached:
                return True
            except (RunLeaseLost, RunNotFound, ValueError):
                return False

    async def _execute(self, run_id, signal):
        lease = context = worker = monitor = None
        deadline_ms = None
        timeout_settled = False
        worker_stop_sent = False

        async def settle_timeout():
            nonlocal timeout_settled
            # Only the same owner generation can persist a timeout, even after lease expiry.
            with suppress(RunLeaseLost, RunNotFound):
                await self._db(self.repository.timeout_owned, lease)
            timeout_settled = True

        async def stop_and_read(deadline_observed=False):
            nonlocal worker_stop_sent
            if context is not None:
                context._stopped.set()
            # Do not make local cancellation wait for the terminal write or a busy heartbeat.
            # A provider's already-accepted request is not retracted by canceling our await.
            if worker is not None and not worker.done():
                worker.cancel()
                worker_stop_sent = True
            if lease is not None and (deadline_observed or lease.deadline_reached(self.repository.clock(), deadline_ms)):
                await settle_timeout()
            return await self._latest(run_id)

        try:
            run = await self._db(self.repository.get, run_id)
            if run["status"] in TERMINAL_RUN_STATUSES:
                return run

            deadline_ms = run["deadline_ms"]
            deadline = time.monotonic() + max(0, (deadline_ms - self.repository.clock()) / 1000)

            async def acquire():
                nonlocal lease
                # 赋值发生在受保护任务内，取得租约期间的取消不会丢失清理凭据。
                claimed = await asyncio.to_thread(self.repository.claim, run_id, lease_ms=self.lease_ms)
                lease = replace(claimed, monotonic_deadline=deadline)

            try:
                await settle_on_cancel(acquire())
            except (RunBusy, RunClosed):
                await self._db(self.repository.expire_due, session_id=run["session_id"])
                return await self._latest(run_id)
            run = await self._db(self.repository.get, run_id)
            renewal_until = time.monotonic() + self.lease_ms / 1000
            await self._db(self.repository.renew, lease, lease_ms=self.lease_ms)
            context = RunExecution(lease, json.loads(run["input_json"]), deadline_ms, self.repository)
            monitor = asyncio.create_task(self._monitor(context, signal, renewal_until))
            worker = asyncio.create_task(self.runner(context))
            while True:
                done, _ = await asyncio.wait((monitor, worker),
                    timeout=max(0, deadline - time.monotonic()), return_when=asyncio.FIRST_COMPLETED)
                # Event-loop timers can wake a little early; recheck the actual deadline.
                deadline_observed = lease.deadline_reached(self.repository.clock(), deadline_ms)
                if done or deadline_observed:
                    break
            if monitor in done:
                deadline_observed = monitor.result() or deadline_observed
                return await stop_and_read(deadline_observed)
            if deadline_observed:
                return await stop_and_read(True)
            try:
                result = worker.result()
            except RunDeadlineReached:
                return await stop_and_read(True)
            except (RunLeaseLost, RunBudgetExceeded):
                return await stop_and_read()
            except asyncio.CancelledError:
                result = RunResult("failed", {"error_code": "engine_canceled"})
            except Exception:
                result = RunResult("failed", {"error_code": "engine_error"})
            context._stopped.set()
            if not isinstance(result, RunResult):
                result = RunResult("failed", {"error_code": "invalid_engine_result"})
            try:
                return await self._owned_write(self.repository.finish, context, status=result.status, output=result.output, answer=result.answer)
            except (TypeError, ValueError):
                return await self._owned_write(self.repository.finish, context, status="failed", output={"error_code": "invalid_engine_result"})
        except RunDeadlineReached:
            return await stop_and_read(True)
        except (RunLeaseLost, RunNotFound):
            # 到期收尾只允许当前代际；接管、归档、预算或取消后的旧执行不能覆盖状态。
            return await stop_and_read()
        finally:
            async def cleanup():
                if context is not None:
                    context._stopped.set()
                children = [task for task in (worker, monitor) if task is not None]
                for task in children:
                    if not task.done() and not (task is worker and worker_stop_sent):
                        task.cancel()
                if children:
                    # 等待合作式引擎及数据库收尾；未退出的执行继续占用本地容量。
                    await asyncio.gather(*children, return_exceptions=True)
                if lease is not None and not timeout_settled:
                    with suppress(RunLeaseLost, RunNotFound, ValueError):
                        if lease.deadline_reached(self.repository.clock(), deadline_ms):
                            await settle_timeout()
                        else:
                            try:
                                await asyncio.to_thread(self.repository.pause, lease)
                            except RunDeadlineReached:
                                await settle_timeout()
            await settle_on_cancel(cleanup())

    async def recover_once(self, *, limit: int = 100) -> int:
        """清理到期队首，发现候选；真正执行仍需原子claim。"""
        if self._closed:
            raise RuntimeError("运行控制器已关闭")
        await self._db(self.repository.expire_due, limit=limit)
        capacity = self.concurrency - self.active_count
        if capacity <= 0:
            return 0
        # 失租后尚在收尾的本地任务也可能出现在ready中，不能遮住其他会话的队首。
        candidates = await self._db(self.repository.ready, limit=min(500, limit + len(self._tasks)))
        scheduled = 0
        for run in candidates:
            if run["id"] not in self._tasks and self.active_count < self.concurrency:
                self._schedule(run["id"])
                scheduled += 1
        return scheduled

    async def serve(self, stop: asyncio.Event, *, interval_ms: int = 1000):
        if type(interval_ms) is not int or not 1 <= interval_ms <= 60000:
            raise ValueError("恢复扫描间隔必须是1到60000毫秒的整数")
        if self._serving or self._closed:
            raise RuntimeError("控制器已启动或关闭")
        self._serving = True
        try:
            await poll_recovery(self.recover_once, stop, interval_ms / 1000)
        finally:
            self._serving = False
            await self.aclose()

    async def aclose(self):
        self._closed = True
        tasks = list(self._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        await settle_on_cancel(asyncio.gather(*tasks, return_exceptions=True))

    async def __aenter__(self):
        if self._closed:
            raise RuntimeError("运行控制器已关闭")
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
