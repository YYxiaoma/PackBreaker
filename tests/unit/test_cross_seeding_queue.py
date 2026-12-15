"""跨站辅种：源种子落库与后台执行队列。

这两块是「重启即丢」与「同步阻塞 HTTP」的修复，用例必须覆盖：
扫描结果跨实例可见、重扫保留人工状态、执行只入队不阻塞、
driver 认领后排他、失败隔离、试运行不写下载器。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding import CrossSeedService
from backend.app.application.cross_seeding_driver import CrossSeedDriver
from backend.app.application.cross_seeding_sources import ScanOutcome
from backend.app.application.errors import ApplicationError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import (
    CrossSeedRun,
    CrossSeedSource,
    CrossSeedSourceState,
    CrossSeedTask,
    Site,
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
        self.filters: list[Any] = []

    async def scan(self, **_kwargs: Any) -> list[dict[str, Any]]:
        self.calls += 1
        return list(self.items)

    async def scan_with_stats(
        self,
        *,
        downloader_ids: Any = None,
        source_filter: Any = None,
        max_export: Any = None,
    ) -> ScanOutcome:
        self.calls += 1
        self.filters.append(source_filter)
        scope = tuple(downloader_ids or ()) if downloader_ids else ("downloader-a",)
        return ScanOutcome(
            items=list(self.items),
            filtered={},
            downloader_ids=scope,
            considered=len(self.items),
            matched=len(self.items),
        )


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
        allow_name_search: bool = True,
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
        self,
        factory: sessionmaker[Session],
        *,
        fail_run_ids: set[str] | None = None,
        fail_all: bool = False,
        result: str = "SUCCESS",
        error_code: str | None = None,
    ) -> None:
        self._factory = factory
        self._fail = fail_run_ids or set()
        self._fail_all = fail_all
        self._result = result
        self._error_code = error_code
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
        if self._fail_all or run_id in self._fail:
            raise RuntimeError("synthetic failure")
        with self._factory() as session:
            run = session.get(CrossSeedRun, run_id)
            assert run is not None
            run.status = "COMPLETED"
            run.result = self._result
            run.error_code = self._error_code
            run.finished_at = datetime.now(UTC)
            session.commit()
        return {"run_id": run_id, "result": self._result}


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
        "source_downloader_ids": ["downloader-a"],
        "target_sites": ["mteam"],
        "strategy": "AUTO",
        "dry_run": False,
    }


def _task_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "电影A辅种",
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
    """注入测试替身；服务对端口只做鸭子类型调用。"""

    for name, value in parts.items():
        if value is not None:
            setattr(service, f"_{name}", value)


def _service(factory: sessionmaker[Session]) -> CrossSeedService:
    return CrossSeedService(factory)


def _boot(
    tmp_path: Path, items: list[dict[str, Any]] | None = None
) -> tuple[CrossSeedService, _FakeMatching, _FakeExecution]:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner(items or [_source("k1", "电影A", 100)]))
    matching = _FakeMatching(_plan())
    execution = _FakeExecution(factory)
    _wire(service, matching=matching, execution=execution)
    asyncio.run(service.scan_sources())
    return service, matching, execution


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


def test_rescan_in_one_scope_keeps_sources_of_other_downloaders(tmp_path: Path) -> None:
    """范围化扫描不能把「没扫到的下载器」的源当成消失删掉。"""

    factory = _factory(tmp_path)
    service = _service(factory)
    other = {**_source("k9", "电影Z", 300), "downloader_id": "downloader-b"}
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), other]))
    asyncio.run(service.scan_sources())

    # 只扫 downloder-a：k9 属于 downloder-b，应原样保留
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    asyncio.run(service.scan_sources())

    assert {item["source_key"] for item in service.list_sources()} == {"k1", "k9"}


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


def test_run_task_now_creates_batch_without_executing(tmp_path: Path) -> None:
    service, matching, execution = _boot(tmp_path)
    task = service.create_task(_task_payload())

    result = asyncio.run(service.run_task_now(task["id"]))
    assert result["status"] == "RUNNING"
    # HTTP 侧既不召回也不执行：先落批次，等 driver 推进
    assert execution.calls == []
    assert matching.calls == []

    batch = service.get_batch(result["batch_id"])
    assert batch["status"] == "RUNNING"
    assert batch["phase"] == "SCAN"
    assert batch["task_id"] == task["id"]
    assert batch["runs"] == []
    assert batch["item_total"] == 0

    # 同一分钟内重复点击合并到同一条批次
    again = asyncio.run(service.run_task_now(task["id"]))
    assert again["batch_id"] == result["batch_id"]


def test_driver_scans_dispatches_and_executes_each_source(tmp_path: Path) -> None:
    service, matching, execution = _boot(
        tmp_path, [_source("k1", "电影A", 100), _source("k2", "电影B", 200)]
    )
    task = service.create_task(_task_payload())
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4, batch_limit=2)
    asyncio.run(driver.run_once())  # 扫描 + 派发 + 执行子运行
    asyncio.run(driver.run_once())  # 收尾批次

    batch = service.get_batch(batch_id)
    assert batch["status"] == "COMPLETED"
    assert batch["result"] == "SUCCESS"
    assert batch["stats"]["sources"] == 2
    assert batch["stats"]["runs"] == 2
    assert batch["stats"]["added"] == 2
    assert sorted(call["source_key"] for call in matching.calls) == ["k1", "k2"]
    assert len(execution.calls) == 2


def test_driver_dry_run_batch_skips_downloader_writes(tmp_path: Path) -> None:
    service, _matching, execution = _boot(tmp_path)
    task = service.create_task(_task_payload(dry_run=True))
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert batch["result"] == "DRY_RUN"
    assert batch["status"] == "COMPLETED"
    assert execution.calls == []
    assert batch["runs"][0]["result"] == "DRY_RUN"


def test_failed_run_is_isolated_and_batch_still_finishes(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()))
    _wire(service, execution=_FakeExecution(factory, fail_all=True))
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload())
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    # 执行链抛异常也必须把运行收敛，否则批次永远等不到收尾
    assert batch["status"] == "COMPLETED"
    assert batch["stats"]["failed"] == 1
    assert batch["runs"][0]["error_code"] == "CROSS_SEED_EXECUTION_FAILED"
    # 失败运行仍可重试：批次收尾不吞掉错误
    assert batch["result"] == "FAILED"


def test_missing_task_aborts_batch_instead_of_spinning(tmp_path: Path) -> None:
    service, _matching, _execution = _boot(tmp_path)
    task = service.create_task(_task_payload())
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    with service._session_factory() as session:  # noqa: SLF001 - 测试直接删任务
        session.delete(session.get(CrossSeedTask, task["id"]))
        session.commit()

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert batch["status"] == "FAILED"
    assert batch["error_code"] == "CROSS_SEED_TASK_NOT_FOUND"


def test_filtered_batch_scan_does_not_prune_unmatched_sources(tmp_path: Path) -> None:
    """带过滤的批次扫描结果是子集，不能把被过滤掉的源当「消失」删掉。"""

    service, matching, _execution = _boot(
        tmp_path, [_source("k1", "电影A", 100), _source("k2", "电影B", 200)]
    )
    assert len(service.list_sources()) == 2
    task = service.create_task(_task_payload(source_filters={"hashes": ["k1" * 8]}))
    # 真实扫描器会按过滤条件只返回命中的子集；这里用只含 k1 的假扫描器模拟
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert batch["stats"]["matched"] == 1
    # 没被这次过滤命中的 k2 仍在库里
    keys = {item["source_key"] for item in service.list_sources()}
    assert {"k1", "k2"} <= keys
    assert [call["source_key"] for call in matching.calls] == ["k1"]


def test_already_seeded_source_is_skipped_by_ledger(tmp_path: Path) -> None:
    service, matching, _execution = _boot(tmp_path)
    task = service.create_task(_task_payload())
    with service._session_factory() as session:  # noqa: SLF001
        session.add(
            CrossSeedSourceState(
                source_key="k1",
                target_site_key="mteam",
                status="ADDED",
                attempts=1,
                last_attempt_at=datetime.now(UTC),
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        session.commit()
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert matching.calls == []
    assert batch["skip_reasons"]["ALREADY_SEEDED"] == 1
    assert batch["status"] == "COMPLETED"


def test_name_search_budget_zero_disables_name_layer(tmp_path: Path) -> None:
    service, _matching, _execution = _boot(tmp_path)
    task = service.create_task(_task_payload(max_name_search_per_run=0))
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert batch["runs"][0]["allow_name_search"] is False


def test_add_budget_marks_remaining_sources(tmp_path: Path) -> None:
    service, _matching, _execution = _boot(
        tmp_path, [_source("k1", "电影A", 100), _source("k2", "电影B", 200)]
    )
    task = service.create_task(_task_payload(max_adds_per_run=1))
    batch_id = asyncio.run(service.run_task_now(task["id"]))["batch_id"]

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())

    batch = service.get_batch(batch_id)
    assert len(batch["runs"]) == 1
    assert batch["skip_reasons"]["ADD_BUDGET"] == 1


def test_batch_items_record_not_new_sources_after_first_success(tmp_path: Path) -> None:
    """首次全量、后续只跑新增：上一次成功批次之前入库的源不再派发。"""

    service, _matching, _execution = _boot(
        tmp_path, [_source("k1", "电影A", 100), _source("k2", "电影B", 200)]
    )
    task = service.create_task(_task_payload(only_new_since_last_run=True))
    first = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())
    assert service.get_batch(first)["stats"]["runs"] == 2

    # 第二轮：只有新增的 k3 该被派发（直接建批次，避开同分钟幂等合并）
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k3", "电影C", 300)]))
    second, _reused = service._create_batch(  # noqa: SLF001 - 测试需要独立的批次窗口
        task=service.get_task(task["id"]),
        trigger_label="第二轮",
        trigger_kind="MANUAL",
        idempotency_key="test-second-batch",
        window_start=None,
        window_end=None,
    )
    asyncio.run(driver.run_once())

    batch = service.get_batch(second)
    assert [run["source_key"] for run in batch["runs"]] == ["k3"]
    assert batch["skip_reasons"]["NOT_NEW"] >= 1


class _NotifySink:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str | None]] = []

    def record_product_event(
        self,
        event_type: Any,
        *,
        subject_id: str,
        detail: str | None = None,
        occurred_at: Any = None,
    ) -> int:
        _ = occurred_at
        self.events.append((str(getattr(event_type, "value", event_type)), subject_id, detail))
        return 1


def test_batch_result_publishes_product_notification(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    sink = _NotifySink()
    service = CrossSeedService(factory, notification_service=sink)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()), execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload(name="电影A通知", notify=True))
    asyncio.run(service.run_task_now(task["id"]))

    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    assert sink.events == [("CROSS_SEED_BATCH_RESULT", "电影A通知", None)]


def test_dry_run_and_notify_off_do_not_publish_notification(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    sink = _NotifySink()
    service = CrossSeedService(factory, notification_service=sink)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()), execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    driver = CrossSeedDriver(service, interval_seconds=1.0)

    dry_task = service.create_task(_task_payload(name="试运行任务", dry_run=True))
    asyncio.run(service.run_task_now(dry_task["id"]))
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    quiet_task = service.create_task(_task_payload(name="静音任务", notify=False))
    asyncio.run(service.run_task_now(quiet_task["id"]))
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())

    assert sink.events == []


def test_source_denied_name_search_is_retried_in_next_batch(tmp_path: Path) -> None:
    """名称召回被预算拒绝且无候选的源，下一批要重新捡起，不被「只跑新增」吞掉。"""

    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)]))
    matching = _FakeMatching(_plan())
    execution = _FakeExecution(factory, result="SKIPPED", error_code="CROSS_SEED_NO_CANDIDATE")
    _wire(service, matching=matching, execution=execution)
    asyncio.run(service.scan_sources())
    task = service.create_task(
        _task_payload(only_new_since_last_run=True, max_name_search_per_run=1)
    )
    first = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())
    assert service.get_batch(first)["status"] == "COMPLETED"

    # k1 拿到名称召回机会（allow=True），k2 被拒且无候选 → k2 应被标记补跑
    with factory() as session:
        row_k1 = session.get(CrossSeedSource, "k1")
        row_k2 = session.get(CrossSeedSource, "k2")
        assert row_k1 is not None and row_k1.deferred_at is None
        assert row_k2 is not None and row_k2.deferred_at is not None

    second, _ = service._create_batch(  # noqa: SLF001
        task=service.get_task(task["id"]),
        trigger_label="第二轮",
        trigger_kind="MANUAL",
        idempotency_key="test-deferred-second",
        window_start=None,
        window_end=None,
    )
    asyncio.run(driver.run_once())
    batch = service.get_batch(second)
    # 只跑新增模式：k1 记 NOT_NEW，k2 因补跑标记被重新派发并拿到名称召回名额
    assert [run["source_key"] for run in batch["runs"]] == ["k2"]
    assert batch["skip_reasons"]["NOT_NEW"] == 1
    assert batch["runs"][0]["allow_name_search"] is True
    with factory() as session:
        row_k2_after = session.get(CrossSeedSource, "k2")
        assert row_k2_after is not None and row_k2_after.deferred_at is None


def test_site_unavailable_run_defers_source_for_next_batch(tmp_path: Path) -> None:
    """站点取种失败属于环境问题：源要登记补跑，下一批即使只跑新增也会重试。"""

    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(
        service,
        matching=_FakeMatching(_plan()),
        execution=_FakeExecution(
            factory, result="FAILED", error_code="CROSS_SEED_SITE_UNAVAILABLE"
        ),
    )
    asyncio.run(service.scan_sources())
    task = service.create_task(_task_payload(only_new_since_last_run=True))
    first = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    driver = CrossSeedDriver(service, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    asyncio.run(driver.run_once())
    assert service.get_batch(first)["status"] == "COMPLETED"

    with factory() as session:
        row = session.get(CrossSeedSource, "k1")
        assert row is not None and row.deferred_at is not None

    second, _ = service._create_batch(  # noqa: SLF001
        task=service.get_task(task["id"]),
        trigger_label="第二轮",
        trigger_kind="MANUAL",
        idempotency_key="test-failed-site-second",
        window_start=None,
        window_end=None,
    )
    asyncio.run(driver.run_once())
    batch = service.get_batch(second)
    assert [run["source_key"] for run in batch["runs"]] == ["k1"]


def test_add_budget_skipped_sources_are_retried_in_next_batch(tmp_path: Path) -> None:
    """被 ADD 预算挤掉的源没被评估过：不能因为「只跑新增」在下一批消失。"""

    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100), _source("k2", "电影B", 200)]))
    _wire(service, matching=_FakeMatching(_plan()), execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    task = service.create_task(
        _task_payload(only_new_since_last_run=True, max_adds_per_run=1, max_name_search_per_run=2)
    )
    first = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4)
    for _ in range(4):
        asyncio.run(driver.run_once())
    batch1 = service.get_batch(first)
    assert batch1["status"] == "COMPLETED"
    assert batch1["skip_reasons"]["ADD_BUDGET"] == 1
    assert [run["source_key"] for run in batch1["runs"]] == ["k1"]
    with factory() as session:
        row = session.get(CrossSeedSource, "k2")
        assert row is not None and row.deferred_at is not None

    second, _ = service._create_batch(  # noqa: SLF001
        task=service.get_task(task["id"]),
        trigger_label="第二轮",
        trigger_kind="MANUAL",
        idempotency_key="test-add-budget-second",
        window_start=None,
        window_end=None,
    )
    for _ in range(3):
        asyncio.run(driver.run_once())
    batch2 = service.get_batch(second)
    assert [run["source_key"] for run in batch2["runs"]] == ["k2"]


def test_dry_run_batch_does_not_advance_only_new_baseline(tmp_path: Path) -> None:
    """试运行批次不产生真实动作，关掉试运行后的第一批正式执行必须照常跑。"""

    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    _wire(service, matching=_FakeMatching(_plan()), execution=_FakeExecution(factory))
    asyncio.run(service.scan_sources())
    task = service.create_task(
        _task_payload(only_new_since_last_run=True, dry_run=True, max_name_search_per_run=2)
    )
    first = asyncio.run(service.run_task_now(task["id"]))["batch_id"]
    driver = CrossSeedDriver(service, interval_seconds=1.0, run_limit=4)
    for _ in range(4):
        asyncio.run(driver.run_once())
    assert service.get_batch(first)["result"] == "DRY_RUN"

    current = service.get_task(task["id"])
    service.update_task(task["id"], expected_version=current["version"], payload={"dry_run": False})
    second, _ = service._create_batch(  # noqa: SLF001
        task=service.get_task(task["id"]),
        trigger_label="转正式执行",
        trigger_kind="MANUAL",
        idempotency_key="test-dry-baseline",
        window_start=None,
        window_end=None,
    )
    for _ in range(3):
        asyncio.run(driver.run_once())
    batch2 = service.get_batch(second)
    assert [run["source_key"] for run in batch2["runs"]] == ["k1"]


class _DriverPortStub:
    """只够 run_once 跑一轮的最小端口替身。"""

    def __init__(self) -> None:
        self.released: list[str] = []
        self.advanced: list[str] = []

    def list_due_task_ids(self, *, now: Any, limit: int = 10) -> tuple[str, ...]:
        return ()

    def enqueue_scheduled_tasks(self, task_id: str, *, now: Any, budget: int) -> tuple[str, ...]:
        return ()

    def enqueue_scheduled_task(self, task_id: str, *, now: Any) -> str | None:
        return None

    def list_runnable_batch_ids(
        self, *, limit: int = 2, stale_seconds: int = 600
    ) -> tuple[str, ...]:
        return ("b1",)

    def claim_batch(self, batch_id: str, *, stale_seconds: int = 600) -> bool:
        return False

    def release_batch(self, batch_id: str) -> None:
        self.released.append(batch_id)

    async def advance_batch(self, batch_id: str) -> dict[str, Any] | None:
        self.advanced.append(batch_id)
        return None

    def list_runnable_run_ids(self, *, limit: int = 4, stale_seconds: int = 600) -> tuple[str, ...]:
        return ()

    def claim_run(self, run_id: str, *, stale_seconds: int = 600) -> bool:
        return False

    async def execute_claimed_run(self, run_id: str) -> dict[str, Any] | None:
        return None

    def list_runnable_scan_ids(
        self, *, limit: int = 1, stale_seconds: int = 600
    ) -> tuple[str, ...]:
        return ()

    def claim_scan_job(self, scan_id: str, *, stale_seconds: int = 600) -> bool:
        return False

    async def execute_claimed_scan(self, scan_id: str) -> dict[str, Any] | None:
        return None


def test_driver_does_not_release_batch_it_failed_to_claim() -> None:
    port = _DriverPortStub()
    driver = CrossSeedDriver(port, interval_seconds=1.0)
    asyncio.run(driver.run_once())
    assert port.released == []
    assert port.advanced == []


class _FakeDownloaderService:
    def __init__(self, ids: tuple[str, ...]) -> None:
        self._ids = ids

    def list_downloaders(self) -> list[Any]:
        from types import SimpleNamespace

        return [SimpleNamespace(id=item) for item in self._ids]


def test_task_scope_rejects_unknown_downloader_and_disabled_site(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = CrossSeedService(
        factory,
        downloader_service=_FakeDownloaderService(("dl-ok",)),  # type: ignore[arg-type]
        site_service=object(),
    )
    with factory() as session:
        session.add(
            Site(
                id="site-mteam",
                name="mteam",
                type="MTEAM",
                base_url="https://kp.m-team.cc",
                credential_kind="API_KEY",
                enabled=True,
            )
        )
        session.commit()

    with pytest.raises(ApplicationError) as bad_downloader:
        service.create_task(_task_payload(source_downloader_ids=["dl-missing"]))
    assert bad_downloader.value.code == "CROSS_SEED_PLAN_INVALID"
    assert "下载器不存在或已删除" in bad_downloader.value.detail

    with pytest.raises(ApplicationError) as bad_site:
        service.create_task(_task_payload(source_downloader_ids=["dl-ok"], target_sites=["nope"]))
    assert "站点未启用或不存在" in bad_site.value.detail

    created = service.create_task(
        _task_payload(source_downloader_ids=["dl-ok"], target_sites=["mteam"])
    )
    assert created["source_downloader_ids"] == ["dl-ok"]


def test_enqueue_scan_only_reuses_jobs_that_cover_requested_scope(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([]))

    first = service.enqueue_scan(downloader_ids=["dl-a"])
    again = service.enqueue_scan(downloader_ids=["dl-a"])
    assert again["scan_id"] == first["scan_id"]

    other = service.enqueue_scan(downloader_ids=["dl-b"])
    assert other["scan_id"] != first["scan_id"]

    full = service.enqueue_scan(downloader_ids=[])
    assert full["scan_id"] not in {first["scan_id"], other["scan_id"]}

    # 全量扫描覆盖任意下载器子集，复用全量任务而不是再排一条
    covered = service.enqueue_scan(downloader_ids=["dl-c"])
    assert covered["scan_id"] == full["scan_id"]


def test_list_batches_paginates_in_sql(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    _wire(service, scanner=_FakeScanner([_source("k1", "电影A", 100)]))
    task = service.create_task(_task_payload())
    for index in range(3):
        service._create_batch(  # noqa: SLF001
            task=task,
            trigger_label=f"批次{index}",
            trigger_kind="MANUAL",
            idempotency_key=f"paging-{index}",
            window_start=None,
            window_end=None,
        )

    second = service.list_batches(page=2, page_size=2)
    assert second["total"] == 3
    assert second["page"] == 2
    assert len(second["items"]) == 1

    clamped = service.list_batches(page=0, page_size=99999)
    assert clamped["page"] == 1
    assert clamped["page_size"] == 200
    assert clamped["total"] == 3
