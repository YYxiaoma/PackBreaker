"""跨站辅种：停机多窗口补跑。

进程停机跨过的调度窗口不应该被折叠成一次运行，也不能在重启瞬间集中爆发。
用例覆盖默认 ``SINGLE`` 合并、``PER_WINDOW`` 背压续跑、窗口幂等、手动执行
吃掉当前窗口、暂停恢复不补，以及回看时长之外的窗口只记账不补跑。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding import CrossSeedService
from backend.app.domain.cross_seeding import (
    CrossSeedCatchUpMode,
    CrossSeedRunTrigger,
    CrossSeedScheduleMode,
    scan_schedule_windows,
)
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import CrossSeedRun, CrossSeedTask

_ANCHOR = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _factory(tmp_path: Path) -> sessionmaker[Session]:
    engine = create_sqlite_engine(tmp_path / "cross-seed-catch-up.db")
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _service(factory: sessionmaker[Session]) -> CrossSeedService:
    return CrossSeedService(factory, timezone="Asia/Shanghai")


def _task_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "电影B辅种",
        "source_key": "k1",
        "source_downloader_id": "downloader-a",
        "source_torrent_hash": "a" * 40,
        "source_torrent_name": "Movie.B.2024.1080p",
        "source_save_path": "/downloads/Movie.B.2024",
        "target_sites": ["mteam"],
        "recall_strategy": "AUTO",
        "schedule_mode": "INTERVAL",
        "interval_minutes": 30,
        "dry_run": False,
        "notify": False,
    }
    payload.update(overrides)
    return payload


def _rewind(
    factory: sessionmaker[Session],
    task_id: str,
    *,
    last_window_at: datetime | None,
    next_run_at: datetime,
) -> None:
    """模拟停机：把「已消费窗口」和「下次触发」都拨回过去。"""

    with factory() as session:
        row = session.get(CrossSeedTask, task_id)
        assert row is not None
        row.last_window_at = last_window_at
        row.next_run_at = next_run_at
        session.commit()


def _runs(factory: sessionmaker[Session]) -> list[CrossSeedRun]:
    with factory() as session:
        return list(session.scalars(select(CrossSeedRun).order_by(CrossSeedRun.started_at)).all())


def test_single_merges_missed_windows_and_reports_dropped(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(catch_up_max_windows=3))
    # 上次消费到 23:30，本该在 00:00 触发；停机到 02:15，漏了 5 个窗口
    _rewind(
        factory,
        task["id"],
        last_window_at=_ANCHOR - timedelta(minutes=30),
        next_run_at=_ANCHOR,
    )

    run_ids = service.enqueue_scheduled_tasks(
        task["id"], now=_ANCHOR + timedelta(minutes=135), budget=4
    )

    assert len(run_ids) == 1
    runs = _runs(factory)
    assert len(runs) == 1
    assert runs[0].trigger_kind == CrossSeedRunTrigger.CATCH_UP.value
    assert runs[0].catch_up_windows == 3
    assert runs[0].schedule_window_start == _ANCHOR
    assert runs[0].schedule_window_end == _ANCHOR + timedelta(minutes=60)

    detail = service.get_task(task["id"])
    # 5 个窗口只补 3 个，其余 2 个记为丢弃
    assert detail["last_catch_up"] == {
        "missed": 5,
        "enqueued": 1,
        "dropped": 2,
        "at": (_ANCHOR + timedelta(minutes=135)).isoformat(),
    }
    assert detail["last_window_at"] == _ANCHOR + timedelta(minutes=120)
    assert detail["next_run_at"] is not None and detail["next_run_at"] > _ANCHOR + timedelta(
        minutes=135
    )


def test_per_window_respects_budget_and_resumes_without_losing_windows(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(catch_up_mode="PER_WINDOW", catch_up_max_windows=6))
    now = _ANCHOR + timedelta(minutes=135)
    _rewind(
        factory,
        task["id"],
        last_window_at=_ANCHOR - timedelta(minutes=30),
        next_run_at=_ANCHOR,
    )

    first = service.enqueue_scheduled_tasks(task["id"], now=now, budget=2)
    assert len(first) == 2
    assert service.get_task(task["id"])["last_catch_up"]["pending"] == 3

    second = service.enqueue_scheduled_tasks(task["id"], now=now, budget=2)
    assert len(second) == 2
    third = service.enqueue_scheduled_tasks(task["id"], now=now, budget=2)
    assert len(third) == 1

    runs = _runs(factory)
    assert len(runs) == 5
    ordered = sorted(runs, key=lambda row: row.schedule_window_start or _ANCHOR)
    assert [run.schedule_window_start for run in ordered] == [
        _ANCHOR + timedelta(minutes=30 * index) for index in range(5)
    ]
    assert all(run.trigger_kind == CrossSeedRunTrigger.CATCH_UP.value for run in runs)
    assert all(run.catch_up_windows == 1 for run in runs)
    assert service.get_task(task["id"])["last_catch_up"]["pending"] == 0


def test_catch_up_is_idempotent_after_restart(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(catch_up_max_windows=6))
    now = _ANCHOR + timedelta(minutes=135)
    _rewind(
        factory,
        task["id"],
        last_window_at=_ANCHOR - timedelta(minutes=30),
        next_run_at=_ANCHOR,
    )

    service.enqueue_scheduled_tasks(task["id"], now=now, budget=4)
    # 模拟「入队后写回锚点前崩溃」：把锚点和排期拨回停机状态
    _rewind(
        factory,
        task["id"],
        last_window_at=_ANCHOR - timedelta(minutes=30),
        next_run_at=_ANCHOR,
    )
    service.enqueue_scheduled_tasks(task["id"], now=now, budget=4)

    assert len(_runs(factory)) == 1


def test_none_mode_keeps_single_schedule_run(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(catch_up_mode="NONE"))
    _rewind(factory, task["id"], last_window_at=None, next_run_at=_ANCHOR)

    run_ids = service.enqueue_scheduled_tasks(
        task["id"], now=_ANCHOR + timedelta(minutes=135), budget=4
    )

    assert len(run_ids) == 1
    runs = _runs(factory)
    assert len(runs) == 1
    assert runs[0].trigger_kind == CrossSeedRunTrigger.SCHEDULE.value
    assert runs[0].catch_up_windows == 1
    assert service.get_task(task["id"])["last_catch_up"] is None


def test_manual_run_consumes_current_window(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    # 立即执行只入队，不会调用召回与执行服务；这里只需要它们非空。
    service._matching = object()  # type: ignore[assignment]
    service._execution = object()  # type: ignore[assignment]
    task = service.create_task(_task_payload())

    import asyncio

    asyncio.run(service.run_task_now(task["id"]))
    detail = service.get_task(task["id"])
    assert detail["last_window_at"] is not None
    # 入队后排期已推到未来，紧接着的调度 tick 不会再补一次
    assert service.enqueue_scheduled_tasks(task["id"]) == ()
    assert len(_runs(factory)) == 1


def test_pause_and_resume_do_not_backfill_paused_window(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload())
    _rewind(
        factory,
        task["id"],
        last_window_at=_ANCHOR - timedelta(minutes=30),
        next_run_at=_ANCHOR,
    )

    paused = service.update_task(
        task["id"],
        expected_version=task["version"],
        payload={"status": "PAUSED"},
    )
    assert paused["last_window_at"] is None
    assert paused["next_run_at"] is None

    resumed = service.update_task(
        task["id"],
        expected_version=paused["version"],
        payload={"status": "ENABLED"},
    )
    assert resumed["last_window_at"] is None
    assert resumed["next_run_at"] is not None


def test_windows_older_than_lookback_are_dropped_not_backfilled(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload(catch_up_max_windows=6, catch_up_lookback_minutes=60))
    # 停机 5 小时：只有最近 1 小时内的窗口值得补
    now = _ANCHOR + timedelta(hours=5)
    _rewind(factory, task["id"], last_window_at=_ANCHOR, next_run_at=_ANCHOR)

    service.enqueue_scheduled_tasks(task["id"], now=now, budget=4)

    runs = _runs(factory)
    assert len(runs) == 1
    window_start = runs[0].schedule_window_start
    assert window_start is not None
    assert window_start >= now - timedelta(minutes=60)
    summary = service.get_task(task["id"])["last_catch_up"]
    assert summary is not None and summary["dropped"] > 0


def test_scan_schedule_windows_handles_clock_skew_and_truncation() -> None:
    future = _ANCHOR + timedelta(hours=1)
    empty = scan_schedule_windows(
        CrossSeedScheduleMode.INTERVAL,
        anchor=future,
        now=_ANCHOR,
        timezone="Asia/Shanghai",
        interval_minutes=30,
    )
    assert empty.windows == () and empty.scanned_through is None

    scan = scan_schedule_windows(
        CrossSeedScheduleMode.INTERVAL,
        anchor=_ANCHOR,
        now=_ANCHOR + timedelta(minutes=135),
        timezone="Asia/Shanghai",
        interval_minutes=30,
        max_windows=3,
    )
    assert len(scan.windows) == 3
    assert scan.truncated == 2
    assert scan.scanned_through == _ANCHOR + timedelta(minutes=120)
    assert list(scan.windows) == [_ANCHOR + timedelta(minutes=30 * index) for index in range(3)]


def test_catch_up_mode_defaults_to_single(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    service = _service(factory)
    task = service.create_task(_task_payload())

    assert task["catch_up_mode"] == CrossSeedCatchUpMode.SINGLE.value
    assert task["catch_up_max_windows"] == 6
    assert task["catch_up_lookback_minutes"] == 1440
    assert task["last_window_at"] is None
