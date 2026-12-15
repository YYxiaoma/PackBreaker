"""跨站辅种：定时调度与扫描任务队列。

这两块解决「计划任务永远不触发」与「扫描同步阻塞 HTTP」：``next_run_at`` 在
写库时固化，driver 每轮把到点任务入队；扫描改成可认领的后台任务。用例要覆盖
排期计算、暂停/改名不误排、同分钟不重复入队、扫描成功与失败都收敛。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding import CrossSeedService
from backend.app.application.cross_seeding_driver import CrossSeedDriver
from backend.app.application.cross_seeding_sources import ScanOutcome
from backend.app.application.errors import ApplicationError
from backend.app.domain.cross_seeding import (
    CrossSeedScheduleMode,
    next_schedule_at,
)
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import (
    CrossSeedBatch,
    CrossSeedRun,
    CrossSeedScanJob,
    CrossSeedTask,
)


def _factory(tmp_path: Path) -> sessionmaker[Session]:
    # 必须是文件库：driver 用 asyncio.to_thread 在别的线程跑，内存库连接不共享
    engine = create_sqlite_engine(tmp_path / "cross-seed-schedule.db")
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _source(key: str, name: str, size: int) -> dict[str, Any]:
    return {
        "source_key": key,
        "downloader_id": "downloader-a",
        "downloader_name": "主力下载器",
        "torrent_hash": key * 8,
        "site_key": "mteam",
        "name": name,
        "size_bytes": size,
        "save_path": f"/downloads/{name}",
        "strategies": ["PIECES_HASH", "NAME"],
        "seeded_sites": ["mteam"],
        "status": "SCANNED",
        "member_count": 1,
        "fingerprint": {"total_size": size},
    }


class _FakeScanner:
    def __init__(self, items: list[dict[str, Any]], *, error: Exception | None = None) -> None:
        self.items = items
        self.error = error
        self.calls = 0

    async def scan(self, **_kwargs: Any) -> list[dict[str, Any]]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.items)

    async def scan_with_stats(
        self,
        *,
        downloader_ids: Any = None,
        source_filter: Any = None,
        max_export: Any = None,
    ) -> ScanOutcome:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ScanOutcome(
            items=list(self.items),
            filtered={},
            downloader_ids=("downloader-a",),
            considered=len(self.items),
            matched=len(self.items),
        )


class _FakeMatching:
    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        self.calls = 0

    async def build_preview(
        self,
        source: dict[str, Any],
        target_sites: list[str],
        *,
        strategy: str,
        dry_run: bool,
        allow_name_search: bool = True,
    ) -> dict[str, Any]:
        self.calls += 1
        return {**self.plan, "dry_run": dry_run, "source_key": source.get("source_key")}


class _FakeExecution:
    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory
        self.calls: list[str] = []

    async def execute_candidates(
        self, *, run_id: str, source: dict[str, Any], candidates: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.calls.append(run_id)
        with self._factory() as session:
            run = session.get(CrossSeedRun, run_id)
            assert run is not None
            run.status = "COMPLETED"
            run.result = "SUCCESS"
            session.commit()
        return {"run_id": run_id, "result": "SUCCESS"}


def _plan() -> dict[str, Any]:
    return {
        "plan_digest": "digest-schedule",
        "candidates": [
            {
                "site_key": "mteam",
                "remote_torrent_id": "2001",
                "title": "Movie.B.2024.1080p",
                "info_hash": "c" * 40,
                "strategy": "PIECES_HASH",
                "status": "PENDING",
                "confidence": "HIGH",
                "evidence": {},
            }
        ],
        "source_downloader_ids": ["downloader-a"],
        "target_sites": ["mteam"],
        "strategy": "AUTO",
        "dry_run": False,
    }


def _task_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "电影B辅种",
        "source_downloader_ids": ["downloader-a"],
        "target_sites": ["mteam"],
        "recall_strategy": "AUTO",
        "schedule_mode": "MANUAL",
        "dry_run": False,
        "notify": False,
    }
    payload.update(overrides)
    return payload


def _wire(service: CrossSeedService, **parts: Any) -> None:
    for name, value in parts.items():
        if value is not None:
            setattr(service, f"_{name}", value)


def _service(factory: sessionmaker[Session]) -> CrossSeedService:
    return CrossSeedService(factory, timezone="Asia/Shanghai")


def _shift_next_run(factory: sessionmaker[Session], task_id: str, *, delta_minutes: int) -> None:
    """把排期改到过去，模拟「已到点」。"""

    with factory() as session:
        row = session.get(CrossSeedTask, task_id)
        assert row is not None
        row.next_run_at = datetime.now(UTC) + timedelta(minutes=delta_minutes)
        session.commit()


def test_next_schedule_at_handles_cron_interval_and_manual() -> None:
    after = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)

    manual = next_schedule_at(CrossSeedScheduleMode.MANUAL, after=after, timezone="Asia/Shanghai")
    interval = next_schedule_at(
        CrossSeedScheduleMode.INTERVAL,
        after=after,
        timezone="Asia/Shanghai",
        interval_minutes=30,
    )
    # 每天 04:00（Asia/Shanghai）= 前一天 20:00 UTC
    cron = next_schedule_at(
        CrossSeedScheduleMode.CRON,
        after=after,
        timezone="Asia/Shanghai",
        cron_expression="0 4 * * *",
    )

    assert manual is None
    assert interval == after + timedelta(minutes=30)
    assert cron is not None
    assert cron > after
    assert (cron.hour, cron.minute) == (20, 0)


def test_create_task_arms_next_run_and_rename_keeps_it(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)

    task = service.create_task(_task_payload(schedule_mode="CRON", cron_expression="0 4 * * *"))
    assert task["next_run_at"] is not None
    armed_at = task["next_run_at"]

    renamed = service.update_task(
        task["id"],
        expected_version=task["version"],
        payload={"name": "改个名字"},
    )
    # 改名不该把排期往后推，否则每天 4 点的任务会被随手一次编辑挤掉
    assert renamed["next_run_at"] == armed_at

    paused = service.update_task(
        task["id"],
        expected_version=renamed["version"],
        payload={"status": "PAUSED"},
    )
    assert paused["next_run_at"] is None
    assert service.list_due_task_ids(limit=10) == ()

    resumed = service.update_task(
        task["id"],
        expected_version=paused["version"],
        payload={"status": "ENABLED"},
    )
    assert resumed["next_run_at"] is not None


def test_cron_without_future_occurrence_is_rejected(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)

    # 2 月 31 日永远不会到来：能过格式校验却排不出下一次，
    # 若允许入库，调度器每分钟都会认为它到点。
    with pytest.raises(ApplicationError) as error:
        service.create_task(_task_payload(schedule_mode="CRON", cron_expression="0 0 31 2 *"))
    assert error.value.code == "CROSS_SEED_PLAN_INVALID"


def test_manual_task_never_gets_a_schedule(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)

    task = service.create_task(_task_payload())
    assert task["next_run_at"] is None
    assert service.list_due_task_ids(limit=10) == ()


def test_due_task_enqueues_once_and_advances(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(schedule_mode="INTERVAL", interval_minutes=15))
    _shift_next_run(factory, task["id"], delta_minutes=-1)

    due = service.list_due_task_ids(limit=10)
    assert due == (task["id"],)

    batch_id = service.enqueue_scheduled_task(task["id"])
    assert batch_id is not None
    # 同一分钟内再触发一次：排期已推到下一个窗口，不重复入队
    assert service.enqueue_scheduled_task(task["id"]) is None

    with factory() as session:
        batches = session.scalars(select(CrossSeedBatch)).all()
        assert len(batches) == 1
        assert batches[0].status == "RUNNING"
        assert batches[0].phase == "SCAN"
        assert batches[0].task_id == task["id"]
        # 逐源运行由 driver 扫描派发时创建，入队阶段一条都没有
        assert session.scalars(select(CrossSeedRun)).all() == []
        row = session.get(CrossSeedTask, task["id"])
        assert row is not None
        assert row.last_run_at is not None
        assert row.next_run_at is not None
        assert row.next_run_at > datetime.now(UTC)

    assert service.list_due_task_ids(limit=10) == ()


def test_driver_enqueues_due_task_and_executes_it(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    matching = _FakeMatching(_plan())
    execution = _FakeExecution(factory)
    _wire(
        service,
        scanner=_FakeScanner([_source("k1", "电影A", 100)]),
        matching=matching,
        execution=execution,
    )
    task = service.create_task(_task_payload(schedule_mode="INTERVAL", interval_minutes=15))
    _shift_next_run(factory, task["id"], delta_minutes=-1)

    driver = CrossSeedDriver(service, interval_seconds=5.0)
    assert asyncio.run(driver.run_once()) == 1
    assert driver.state.schedules_enqueued == 1
    assert matching.calls == 1
    assert len(execution.calls) == 1
    # 再推一轮让批次收尾（派发完 → 等执行 → 聚合）
    asyncio.run(driver.run_once())

    with factory() as session:
        runs = session.scalars(select(CrossSeedRun)).all()
        assert len(runs) == 1
        assert runs[0].result == "SUCCESS"
        batch = session.scalars(select(CrossSeedBatch)).one()
        assert batch.status == "COMPLETED"
        assert batch.result == "SUCCESS"
        row = session.get(CrossSeedTask, task["id"])
        assert row is not None and row.next_run_at is not None
        assert row.last_result == "SUCCESS"
        assert service.get_run(runs[0].id)["candidates"][0]["preview_id"] == "mteam:2001"


def test_stuck_run_is_aborted_when_services_unavailable(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(
        service,
        scanner=_FakeScanner([_source("k1", "电影A", 100)]),
        matching=_FakeMatching(_plan()),
        execution=_FakeExecution(factory),
    )
    task = service.create_task(_task_payload())
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    asyncio.run(service.advance_batch(batch_id))
    run_id = service.get_batch(batch_id)["runs"][0]["id"]

    # 站点/下载器服务在派发之后不可用：不能静默返回 None，
    # 否则运行记录会永远停在 RUNNING，用户看不到任何失败。
    service._execution = None
    asyncio.run(service.execute_claimed_run(run_id))

    detail = service.get_run(run_id)
    assert detail["status"] == "COMPLETED"
    assert detail["result"] == "FAILED"
    assert detail["error_code"] == "CROSS_SEED_SITE_UNAVAILABLE"


def test_scan_job_runs_in_background_and_reports_counts(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    scanner = _FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)])
    _wire(service, scanner=scanner)

    job = service.enqueue_scan()
    assert job["status"] == "PENDING"
    # 连点两次复用同一条扫描任务
    assert service.enqueue_scan()["scan_id"] == job["scan_id"]

    assert service.list_runnable_scan_ids(limit=5) == (job["scan_id"],)
    assert service.claim_scan_job(job["scan_id"]) is True
    assert service.claim_scan_job(job["scan_id"]) is False

    done = asyncio.run(service.execute_claimed_scan(job["scan_id"]))
    assert done is not None
    assert done["status"] == "COMPLETED"
    assert done["scanned"] == 2
    assert done["added"] == 2
    assert done["removed"] == 0
    assert len(service.list_sources()) == 2
    assert service.list_runnable_scan_ids(limit=5) == ()

    # 第二次扫描只更新已有源，不再重复计数
    job2 = service.enqueue_scan()
    assert job2["scan_id"] != job["scan_id"]
    assert service.claim_scan_job(job2["scan_id"]) is True
    done2 = asyncio.run(service.execute_claimed_scan(job2["scan_id"]))
    assert done2 is not None
    assert done2["added"] == 0


def test_scan_job_failure_is_recorded_not_stuck(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([], error=RuntimeError("downloader down")))

    job = service.enqueue_scan()
    assert service.claim_scan_job(job["scan_id"]) is True
    done = asyncio.run(service.execute_claimed_scan(job["scan_id"]))

    assert done is not None
    assert done["status"] == "FAILED"
    assert done["error_code"] == "CROSS_SEED_SCAN_FAILED"
    assert "downloader down" in (done["error_detail"] or "")
    with factory() as session:
        assert session.scalar(select(CrossSeedScanJob.id)) == job["scan_id"]


def test_auto_execute_flag_follows_enabled_scheduled_tasks(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    assert service.summary()["auto_approved"] is False
    assert service.settings()["auto_approved"] is False

    # 只生成计划（试运行）的定时任务不算自动执行
    dry = service.create_task(
        _task_payload(schedule_mode="CRON", cron_expression="0 5 * * *", dry_run=True)
    )
    assert service.summary()["auto_approved"] is False

    live = service.create_task(
        _task_payload(
            name="会真写下载器",
            schedule_mode="CRON",
            cron_expression="0 4 * * *",
        )
    )
    assert service.summary()["auto_approved"] is True
    assert service.settings()["auto_approved"] is True

    paused = service.update_task(
        live["id"], expected_version=live["version"], payload={"status": "PAUSED"}
    )
    assert paused["status"] == "PAUSED"
    assert service.summary()["auto_approved"] is False

    # 试运行任务即便启用也不产生写操作，标记保持关闭
    assert dry["status"] == "ENABLED"
    assert service.settings()["auto_approved"] is False


def test_delete_task_preserves_history_and_checks_version(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, matching=_FakeMatching(_plan()), execution=_FakeExecution(factory))
    task = service.create_task(_task_payload())
    result = asyncio.run(service.run_task_now(task["id"]))

    with pytest.raises(ApplicationError) as stale:
        service.delete_task(task["id"], expected_version=999)
    assert stale.value.code == "CROSS_SEED_VERSION_CONFLICT"

    assert service.delete_task(task["id"], expected_version=task["version"]) == {
        "deleted": True,
        "id": task["id"],
    }
    assert service.list_tasks()["total"] == 0
    detail = service.get_batch(result["batch_id"])
    assert detail["task_id"] is None  # 外键置空，执行记录保留
    assert detail["status"] == "RUNNING"  # 已入队的批次不被删除操作掐断


def test_execute_cannot_flip_dry_run_of_a_preview(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    service._plans["dry-plan"] = {
        "plan_digest": "dry-plan",
        "candidates": [],
        "source_downloader_ids": ["downloader-a"],
        "target_sites": ["mteam"],
        "strategy": "AUTO",
        "dry_run": True,
    }

    with pytest.raises(ApplicationError) as error:
        asyncio.run(service.execute({"plan_digest": "dry-plan", "dry_run": False}))
    assert error.value.code == "CROSS_SEED_PLAN_INVALID"
