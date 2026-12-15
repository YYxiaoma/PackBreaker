"""跨站辅种后台 driver。

HTTP 侧的执行与扫描接口只往队列里落一条待处理记录就返回，真正的召回、
下载器 ADD 与源种子扫描由这里认领后推进。这样做有两个直接收益：

1. 202 的语义名副其实，前端不会因为几十 GB 的 Piece 校验而超时，
   也就不会出现「前端报失败、后端已成功」的重复点击；
2. 队列本身就是持久表，进程重启后未完成的任务会自动被重新认领
   （候选级 journal 与 infohash 查重保证重跑不会重复 ADD）。

每轮 tick 依次做三件事：把到点的计划任务入队 → 推进运行记录 → 推进扫描任务。
顺序固定，用户手点的立即执行业不会排在一次慢扫描后面。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol


class CrossSeedAutomationPort(Protocol):
    def list_runnable_run_ids(
        self, *, limit: int = 4, stale_seconds: int = 600
    ) -> tuple[str, ...]: ...

    def claim_run(self, run_id: str, *, stale_seconds: int = 600) -> bool: ...

    async def execute_claimed_run(self, run_id: str) -> dict[str, Any] | None: ...

    def list_runnable_batch_ids(
        self, *, limit: int = 2, stale_seconds: int = 600
    ) -> tuple[str, ...]: ...

    def claim_batch(self, batch_id: str, *, stale_seconds: int = 600) -> bool: ...

    def release_batch(self, batch_id: str) -> None: ...

    async def advance_batch(self, batch_id: str) -> dict[str, Any] | None: ...

    def list_due_task_ids(self, *, now: datetime, limit: int = 10) -> tuple[str, ...]: ...

    def enqueue_scheduled_tasks(
        self, task_id: str, *, now: datetime, budget: int
    ) -> tuple[str, ...]: ...

    def enqueue_scheduled_task(self, task_id: str, *, now: datetime) -> str | None: ...

    def list_runnable_scan_ids(
        self, *, limit: int = 1, stale_seconds: int = 600
    ) -> tuple[str, ...]: ...

    def claim_scan_job(self, scan_id: str, *, stale_seconds: int = 600) -> bool: ...

    async def execute_claimed_scan(self, scan_id: str) -> dict[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class CrossSeedDriverState:
    running: bool
    ticks_started: int
    ticks_completed: int
    ticks_skipped: int
    runs_completed: int
    batches_advanced: int
    schedules_enqueued: int
    scans_completed: int
    last_error_type: str | None
    last_tick_completed_at: datetime | None


class CrossSeedDriver:
    """串行推进辅种队列：到点计划入队 → 执行运行记录 → 扫描源种子。"""

    def __init__(
        self,
        service: CrossSeedAutomationPort,
        *,
        interval_seconds: float,
        run_limit: int = 2,
        batch_limit: int = 2,
        schedule_limit: int = 10,
        scan_limit: int = 1,
        stale_seconds: int = 600,
        catch_up_limit: int = 4,
        logger: logging.Logger | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("辅种 driver 周期必须大于 0")
        if run_limit <= 0:
            raise ValueError("辅种 driver 每轮处理条数必须大于 0")
        if batch_limit <= 0:
            raise ValueError("辅种 driver 每轮批次条数必须大于 0")
        if schedule_limit <= 0:
            raise ValueError("辅种 driver 每轮调度条数必须大于 0")
        if scan_limit <= 0:
            raise ValueError("辅种 driver 每轮扫描条数必须大于 0")
        if stale_seconds <= 0:
            raise ValueError("辅种 driver 认领超时必须大于 0")
        if catch_up_limit <= 0:
            raise ValueError("辅种 driver 每轮补跑上限必须大于 0")
        self._service = service
        self._interval_seconds = interval_seconds
        self._run_limit = run_limit
        self._batch_limit = batch_limit
        self._schedule_limit = schedule_limit
        self._scan_limit = scan_limit
        self._stale_seconds = stale_seconds
        self._catch_up_limit = catch_up_limit
        self._logger = logger or logging.getLogger("packbreaker.cross_seed_driver")
        self._tick_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None
        self._ticks_started = 0
        self._ticks_completed = 0
        self._ticks_skipped = 0
        self._runs_completed = 0
        self._batches_advanced = 0
        self._schedules_enqueued = 0
        self._scans_completed = 0
        self._last_error_type: str | None = None
        self._last_tick_completed_at: datetime | None = None

    @property
    def running(self) -> bool:
        return self._runner is not None and not self._runner.done()

    @property
    def state(self) -> CrossSeedDriverState:
        return CrossSeedDriverState(
            running=self.running,
            ticks_started=self._ticks_started,
            ticks_completed=self._ticks_completed,
            ticks_skipped=self._ticks_skipped,
            runs_completed=self._runs_completed,
            batches_advanced=self._batches_advanced,
            schedules_enqueued=self._schedules_enqueued,
            scans_completed=self._scans_completed,
            last_error_type=self._last_error_type,
            last_tick_completed_at=self._last_tick_completed_at,
        )

    def start(self) -> None:
        if self.running:
            return
        self._stop_event.clear()
        self._runner = asyncio.create_task(
            self._run_loop(),
            name="packbreaker-cross-seed-driver",
        )

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self._stop_event.set()
        if runner is None:
            return
        runner.cancel()
        with suppress(asyncio.CancelledError):
            await runner

    async def run_once(self) -> int:
        if self._tick_lock.locked():
            self._ticks_skipped += 1
            return 0
        await self._tick_lock.acquire()
        self._ticks_started += 1
        completed = 0
        failed = False
        try:
            failed = await self._enqueue_scheduled() or failed
            batches, batches_failed = await self._drain_batches()
            failed = failed or batches_failed
            completed, runs_failed = await self._drain_runs()
            failed = failed or runs_failed
            scans, scans_failed = await self._drain_scans()
            failed = failed or scans_failed
            self._ticks_completed += 1
            self._runs_completed += completed
            self._batches_advanced += batches
            self._scans_completed += scans
            # 只有整轮无错才清空，部分失败不能被同轮的成功掩盖
            if not failed:
                self._last_error_type = None
            return completed
        finally:
            self._last_tick_completed_at = datetime.now(UTC)
            self._tick_lock.release()

    async def _enqueue_scheduled(self) -> bool:
        """把到点的计划任务入队；单条失败只记录，不影响同轮其它任务。"""

        failed = False
        remaining = self._catch_up_limit
        try:
            now = datetime.now(UTC)
            task_ids = await asyncio.to_thread(
                self._service.list_due_task_ids,
                now=now,
                limit=self._schedule_limit,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 调度查询失败不能拖停执行队列
            self._last_error_type = type(exc).__name__
            self._logger.exception("辅种定时调度查询失败 error_type=%s", self._last_error_type)
            return True
        for task_id in task_ids:
            if remaining <= 0:
                # 全局背压：一次重启可能同时叫醒很多任务，全量补跑会在同几秒
                # 内对站点发起大量召回。剩下的任务下个 tick 继续。
                break
            try:
                run_ids = await asyncio.to_thread(
                    self._service.enqueue_scheduled_tasks,
                    task_id,
                    now=now,
                    budget=remaining,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单条计划失败不能拖停整轮
                failed = True
                self._last_error_type = type(exc).__name__
                self._logger.exception(
                    "辅种计划任务入队失败 task_id=%s error_type=%s",
                    task_id,
                    self._last_error_type,
                )
                continue
            if run_ids:
                self._schedules_enqueued += len(run_ids)
                remaining -= len(run_ids)
        return failed

    async def _drain_batches(self) -> tuple[int, bool]:
        """推进批次：扫描 → 派发 → 等执行 → 收尾，每轮只走一小步。

        批次排在执行之前：上轮派发出的子运行可能还要几十秒校验，先让批次
        把下一片源派发出去，整体吞吐不会卡在单个源的 Piece 校验上。
        """

        advanced = 0
        failed = False
        batch_ids = await asyncio.to_thread(
            self._service.list_runnable_batch_ids,
            limit=self._batch_limit,
            stale_seconds=self._stale_seconds,
        )
        for batch_id in batch_ids:
            claimed = False
            try:
                claimed = await asyncio.to_thread(
                    self._service.claim_batch,
                    batch_id,
                    stale_seconds=self._stale_seconds,
                )
                if not claimed:
                    continue
                await self._service.advance_batch(batch_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单条批次失败不能拖停整轮
                failed = True
                self._last_error_type = type(exc).__name__
                self._logger.exception(
                    "辅种批次推进失败 batch_id=%s error_type=%s",
                    batch_id,
                    self._last_error_type,
                )
                continue
            finally:
                # 批次会跨多个 tick，推进一步就释放认领，否则下个 tick 只能等到
                # 认领超时才能继续推同一批次。只释放自己认领到的批次：认领失败
                # 说明有别的执行者正持有它，清掉认领会破坏对方的互斥。
                if claimed:
                    await asyncio.to_thread(self._service.release_batch, batch_id)
            advanced += 1
        return advanced, failed

    async def _drain_runs(self) -> tuple[int, bool]:
        completed = 0
        failed = False
        run_ids = await asyncio.to_thread(
            self._service.list_runnable_run_ids,
            limit=self._run_limit,
            stale_seconds=self._stale_seconds,
        )
        for run_id in run_ids:
            try:
                claimed = await asyncio.to_thread(
                    self._service.claim_run,
                    run_id,
                    stale_seconds=self._stale_seconds,
                )
                if not claimed:
                    continue
                await self._service.execute_claimed_run(run_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单条运行失败不能拖停整轮
                failed = True
                self._last_error_type = type(exc).__name__
                self._logger.exception(
                    "辅种后台执行失败 run_id=%s error_type=%s",
                    run_id,
                    self._last_error_type,
                )
                continue
            completed += 1
        return completed, failed

    async def _drain_scans(self) -> tuple[int, bool]:
        """扫描排在执行之后：用户手点的立即执行优先，慢扫描不会挡住它。"""

        completed = 0
        failed = False
        scan_ids = await asyncio.to_thread(
            self._service.list_runnable_scan_ids,
            limit=self._scan_limit,
            stale_seconds=self._stale_seconds,
        )
        for scan_id in scan_ids:
            try:
                claimed = await asyncio.to_thread(
                    self._service.claim_scan_job,
                    scan_id,
                    stale_seconds=self._stale_seconds,
                )
                if not claimed:
                    continue
                await self._service.execute_claimed_scan(scan_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单条扫描失败不能拖停整轮
                failed = True
                self._last_error_type = type(exc).__name__
                self._logger.exception(
                    "辅种源种子扫描失败 scan_id=%s error_type=%s",
                    scan_id,
                    self._last_error_type,
                )
                continue
            completed += 1
        return completed, failed

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - driver 自身不能因为一次异常退出
                self._last_error_type = type(exc).__name__
                self._logger.exception(
                    "辅种 driver tick 失败 error_type=%s",
                    self._last_error_type,
                )
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval_seconds)
