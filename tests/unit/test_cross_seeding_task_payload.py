"""任务字段归一化：局部更新不得重置未提供的配置。"""

from __future__ import annotations

from typing import Any

import pytest

from backend.app.application.cross_seeding import _task_payload
from backend.app.application.errors import ApplicationError

_EXPLICIT_TASK: dict[str, Any] = {
    "name": "任务 A",
    "source_downloader_id": "dl-1",
    "source_torrent_hash": "hash-1",
    "source_torrent_name": "Movie.A.2024.1080p",
    "source_save_path": "/downloads/Movie.A.2024",
    "target_sites": ["mteam"],
    "recall_strategy": "NAME_ONLY",
    "schedule_mode": "CRON",
    "cron_expression": "0 4 * * *",
    "dry_run": True,
    "notify": False,
}


def _created() -> dict[str, Any]:
    return _task_payload(dict(_EXPLICIT_TASK))


def test_create_keeps_explicit_values() -> None:
    values = _created()
    assert values["recall_strategy"] == "NAME_ONLY"
    assert values["schedule_mode"] == "CRON"
    assert values["cron_expression"] == "0 4 * * *"
    assert values["dry_run"] is True
    assert values["notify"] is False
    assert values["status"] == "ENABLED"


def test_create_defaults_when_optional_fields_omitted() -> None:
    values = _task_payload(
        {
            "name": "任务 B",
            "source_downloader_id": "dl-1",
            "source_torrent_hash": "hash-1",
            "source_torrent_name": "Movie.B",
            "source_save_path": "/downloads/Movie.B",
            "target_sites": ["mteam"],
        }
    )
    assert values["recall_strategy"] == "AUTO"
    assert values["schedule_mode"] == "MANUAL"
    assert values["cron_expression"] is None
    assert values["interval_minutes"] is None
    assert values["dry_run"] is False
    assert values["notify"] is True


def test_partial_status_update_does_not_reset_configuration() -> None:
    values = _task_payload({"status": "PAUSED"}, partial=True, current=_created())
    assert values == {"status": "PAUSED"}


def test_partial_name_update_does_not_reset_configuration() -> None:
    values = _task_payload({"name": "改名"}, partial=True, current=_created())
    assert values == {"name": "改名"}


def test_partial_dry_run_false_is_written() -> None:
    values = _task_payload({"dry_run": False}, partial=True, current=_created())
    assert values == {"dry_run": False}


def test_partial_notify_true_is_written() -> None:
    values = _task_payload({"notify": True}, partial=True, current=_created())
    assert values == {"notify": True}


def test_partial_strategy_update_only_touches_strategy() -> None:
    values = _task_payload({"recall_strategy": "AUTO"}, partial=True, current=_created())
    assert values == {"recall_strategy": "AUTO"}


def test_switching_to_manual_clears_period_fields() -> None:
    values = _task_payload({"schedule_mode": "MANUAL"}, partial=True, current=_created())
    assert values["schedule_mode"] == "MANUAL"
    assert values["cron_expression"] is None
    assert values["interval_minutes"] is None


def test_switching_to_interval_writes_interval_only() -> None:
    values = _task_payload(
        {"schedule_mode": "INTERVAL", "interval_minutes": 360},
        partial=True,
        current=_created(),
    )
    assert values["schedule_mode"] == "INTERVAL"
    assert values["interval_minutes"] == 360
    assert values["cron_expression"] is None


def test_switching_to_cron_keeps_cron_and_clears_interval() -> None:
    current = _created()
    current["schedule_mode"] = "INTERVAL"
    current["interval_minutes"] = 360
    current["cron_expression"] = None
    values = _task_payload(
        {"schedule_mode": "CRON", "cron_expression": "*/30 * * * *"},
        partial=True,
        current=current,
    )
    assert values["cron_expression"] == "*/30 * * * *"
    assert values["interval_minutes"] is None


def test_partial_cron_update_requires_valid_expression() -> None:
    with pytest.raises(ApplicationError):
        _task_payload({"cron_expression": "0 4 * *"}, partial=True, current=_created())


def test_partial_strategy_update_rejects_unknown_value() -> None:
    with pytest.raises(ApplicationError):
        _task_payload({"recall_strategy": "BOGUS"}, partial=True, current=_created())
