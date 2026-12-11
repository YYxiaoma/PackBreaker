"""跨站辅种：源种子落库与后台执行队列。

这两块是「重启即丢」与「同步阻塞 HTTP」的修复，用例必须覆盖：
扫描结果跨实例可见、重扫保留人工状态、执行只入队不阻塞、
driver 认领后排他、失败隔离、试运行不写下载器。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding import CrossSeedService
from backend.app.application.cross_seeding_driver import CrossSeedDriver
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import (
    CrossSeedCandidate,
    CrossSeedRun,
    CrossSeedSource,
)


def _factory(tmp_path: Path) -> sessionmaker[Session]:
    # 必须是文件库：driver 用 asyncio.to_thread 在别的线程跑，内存库连接不共享
    engine = create_sqlite_engine(tmp_path / "cross-seed.db")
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
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.calls = 0

    async def scan(self) -> list[dict[str, Any]]:
        self.calls += 1
        return list(self.items)


class _FakeMatching:
    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        self.calls: list[dict[str, Any]] = []

    async def build_preview(
        self,
        source: dict[str, Any],
        target_sites: list[str],
        *,
        strategy: str,
        dry_run: bool,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "source_key": source.get("source_key"),
                "target_sites": target_sites,
                "strategy": strategy,
                "dry_run": dry_run,
            }
        )
        return {**self.plan, "dry_run": dry_run}


class _FakeExecution:
    def __init__(
        self, factory: sessionmaker[Session], *, fail_run_ids: set[str] | None = None
    ) -> None:
        self._factory = factory
        self._fail = fail_run_ids or set()
        self.calls: list[dict[str, Any]] = []

    async def execute_candidates(
        self, *, run_id: str, source: dict[str, Any], candidates: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "run_id": run_id,
                "source_key": source.get("source_key"),
                "candidate_ids": [item["id"] for item in candidates],
            }
        )
        if run_id in self._fail:
            raise RuntimeError("synthetic failure")
        with self._factory() as session:
            run = session.get(CrossSeedRun, run_id)
            assert run is not None
            run.status = "COMPLETED"
            run.result = "SUCCESS"
            session.commit()
        return {"run_id": run_id, "result": "SUCCESS"}


def _plan() -> dict[str, Any]:
    return {
        "plan_digest": "digest-1",
        "candidates": [
            {
                "site_key": "mteam",
                "remote_torrent_id": "1001",
                "title": "Movie.A.2024.1080p",
                "info_hash": "a" * 40,
                "pieces_hash": "b" * 40,
                "strategy": "PIECES_HASH",
                "status": "PENDING",
                "confidence": "HIGH",
                "evidence": {},
                "size_delta_bytes": 0,
                "reason": None,
            }
        ],
        "source_key": "k1",
        "target_sites": ["mteam"],
        "strategy": "AUTO",
        "dry_run": False,
    }


def _task_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "电影A辅种",
        "source_key": "k1",
        "source_downloader_id": "downloader-a",
        "source_torrent_hash": "a" * 40,
        "source_torrent_name": "Movie.A.2024.1080p",
        "source_save_path": "/downloads/Movie.A.2024",
        "target_sites": ["mteam"],
        "recall_strategy": "AUTO",
        "schedule_mode": "MANUAL",
        "dry_run": False,
        "notify": False,
    }
    payload.update(overrides)
    return payload


def _wire(service: CrossSeedService, **parts: Any) -> None:
    """注入测试替身；服务对端口只做鸭子类型调用。"""

    for name, value in parts.items():
        if value is not None:
            setattr(service, f"_{name}", value)


def _service(factory: sessionmaker[Session]) -> CrossSeedService:
    return CrossSeedService(factory)


def test_scanned_sources_persist_across_instances(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)]))

    result = asyncio.run(service.scan_sources())
    assert result == {"accepted": True, "scanned": 2, "message": "已扫描 2 组可辅种源种子"}

    # 新实例 = 模拟进程重启：源列表必须还在
    restarted = _service(factory)
    items = restarted.list_sources()
    assert [item["source_key"] for item in items] == ["k2", "k1"]
    assert restarted.summary()["source_count"] == 2
    assert restarted.list_sources(keyword="电影b")[0]["source_key"] == "k2"


def test_rescan_preserves_manual_status_and_drops_missing_sources(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)]))
    asyncio.run(service.scan_sources())

    with factory() as session:
        row = session.get(CrossSeedSource, "k1")
        assert row is not None
        row.status = "IGNORED"
        session.commit()

    # 第二轮：k2 已从下载器移除，k1 仍在
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    asyncio.run(service.scan_sources())

    items = {item["source_key"]: item for item in service.list_sources()}
    assert set(items) == {"k1"}
    assert items["k1"]["status"] == "IGNORED"


def test_empty_scan_does_not_wipe_source_list(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)]))
    asyncio.run(service.scan_sources())

    # 下载器临时不可用会返回空列表，不能据此清空源种子
    _wire(service, scanner=_FakeScanner([]))
    result = asyncio.run(service.scan_sources())
    assert result["scanned"] == 0
    assert len(service.list_sources()) == 2


def test_run_task_now_enqueues_without_executing(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    matching = _FakeMatching(_plan())
    _wire(service, matching=matching)
    execution = _FakeExecution(factory)
    _wire(service, execution=execution)
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload())

    result = asyncio.run(service.run_task_now(task["id"]))
    assert result["status"] == "RUNNING"
    assert result["result"] is None
    # 关键：HTTP 侧不再同步跑执行链
    assert execution.calls == []
    # 召回也推迟到 driver（否则计划任务仍会阻塞请求）
    assert matching.calls == []

    run = service.get_run(result["run_id"])
    assert run["status"] == "RUNNING"
    assert run["task_id"] == task["id"]

    # 同一分钟内重复点击合并到同一条运行记录
    again = asyncio.run(service.run_task_now(task["id"]))
    assert again["run_id"] == result["run_id"]


def test_claim_run_is_exclusive_within_stale_window(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()))
    _wire(service, execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload())
    run_id = asyncio.run(service.run_task_now(task["id"]))["run_id"]

    assert service.list_runnable_run_ids(limit=4) == (run_id,)
    assert service.claim_run(run_id) is True
    assert service.claim_run(run_id) is False


def test_driver_claims_builds_plan_and_executes(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    matching = _FakeMatching(_plan())
    execution = _FakeExecution(factory)
    _wire(service, matching=matching)
    _wire(service, execution=execution)
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload())
    run_id = asyncio.run(service.run_task_now(task["id"]))["run_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4, stale_seconds=600)
    completed = asyncio.run(driver.run_once())

    assert completed == 1
    assert [call["source_key"] for call in matching.calls] == ["k1"]
    assert execution.calls[0]["run_id"] == run_id
    detail = service.get_run(run_id)
    assert detail["status"] == "COMPLETED"
    assert detail["result"] == "SUCCESS"
    # 候选由 driver 召回后落库，预览 id 与执行 id 一致
    assert [item["remote_torrent_id"] for item in detail["candidates"]] == ["1001"]

    with factory() as session:
        stored = session.scalars(
            select(CrossSeedCandidate).where(CrossSeedCandidate.run_id == run_id)
        ).all()
        assert len(stored) == 1


def test_driver_dry_run_task_skips_downloader_writes(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()))
    execution = _FakeExecution(factory)
    _wire(service, execution=execution)
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload(dry_run=True))
    run_id = asyncio.run(service.run_task_now(task["id"]))["run_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    detail = service.get_run(run_id)
    assert detail["result"] == "DRY_RUN"
    assert detail["status"] == "COMPLETED"
    assert execution.calls == []


def test_driver_isolates_failed_run_and_keeps_it_retryable(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()))
    _wire(service, execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    first = service.create_task(_task_payload(name="任务一"))
    second = service.create_task(_task_payload(name="任务二"))
    first_run = asyncio.run(service.run_task_now(first["id"]))["run_id"]
    second_run = asyncio.run(service.run_task_now(second["id"]))["run_id"]
    _wire(service, execution=_FakeExecution(factory, fail_run_ids={first_run}))

    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4)
    asyncio.run(driver.run_once())

    # 第一条抛错不能拖停第二条
    assert service.get_run(second_run)["status"] == "COMPLETED"
    assert driver.state.last_error_type == "RuntimeError"
    # 失败的那条保持未收尾，认领超时后会被重新推进，不会永久卡死
    failed = service.get_run(first_run)
    assert failed["status"] == "RUNNING"
    assert failed["finished_at"] is None


def test_missing_task_aborts_run_instead_of_spinning(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()))
    _wire(service, execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload())
    run_id = asyncio.run(service.run_task_now(task["id"]))["run_id"]

    with factory() as session:
        row = session.get(CrossSeedRun, run_id)
        assert row is not None
        row.task_id = None
        session.commit()

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    detail = service.get_run(run_id)
    assert detail["status"] == "COMPLETED"
    assert detail["result"] == "FAILED"
    assert detail["error_code"] == "CROSS_SEED_TASK_NOT_FOUND"
