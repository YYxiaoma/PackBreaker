"""跨站辅种：索引分批全量刷新的后台驱动。

IYUU 单批最多 200 个 hash，且对连续请求敏感，所以全量刷新只能是「分片推进」
而不是一次性打完。这个驱动按配置的间隔醒来推进一步：每步把
``refresh_batch_size`` 个源种子提交给索引，进度落在配置行上，进程重启后
从 cursor 接着跑，扫到队尾自动开始新一轮。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any, Protocol

from backend.app.application.cross_seeding_index_settings import (
    IndexRuntimeConfig,
    refresh_due,
)
from backend.app.infrastructure.persistence.models import utc_now


class CrossSeedIndexRefreshService(Protocol):
    def runtime_config(self) -> IndexRuntimeConfig: ...

    def get(self) -> dict[str, Any]: ...

    async def refresh_slice(self, *, batch_size: int | None = None) -> dict[str, Any]: ...


class CrossSeedIndexRefreshDriver:
    def __init__(
        self,
        service: CrossSeedIndexRefreshService,
        *,
        check_interval_seconds: float = 60.0,
        logger: logging.Logger | None = None,
    ) -> None:
        self._service = service
        self._check_interval = max(5.0, float(check_interval_seconds))
        self._logger = logger or logging.getLogger("packbreaker.cross_seed_index_driver")
        self._tick_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._runner is not None and not self._runner.done()

    def start(self) -> None:
        if self.running:
            return
        self._stop_event.clear()
        self._runner = asyncio.create_task(
            self._run_loop(), name="packbreaker-cross-seed-index-driver"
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

    async def run_once(self) -> dict[str, Any] | None:
        if self._tick_lock.locked():
            return None
        await self._tick_lock.acquire()
        try:
            config = await asyncio.to_thread(self._service.runtime_config)
            view = await asyncio.to_thread(self._service.get)
            if not refresh_due(config, last_at=view.get("refresh_last_at"), now=utc_now()):
                return None
            result = await self._service.refresh_slice(batch_size=config.refresh_batch_size)
            self._logger.info(
                "索引分批刷新完成 requested=%s hits=%s processed=%s/%s",
                result.get("requested"),
                result.get("hits"),
                result.get("processed"),
                result.get("total"),
            )
            return result
        except Exception as exc:  # noqa: BLE001 - 驱动不能因为一次失败就退出
            self._logger.warning("索引分批刷新失败 error=%s", type(exc).__name__)
            return None
        finally:
            self._tick_lock.release()

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._check_interval)
            except TimeoutError:
                if self._stop_event.is_set():
                    return
                await self.run_once()
