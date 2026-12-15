"""任务字段归一化：局部更新不得重置未提供的配置。"""

from __future__ import annotations

from typing import Any

import pytest

from backend.app.application.cross_seeding import _task_payload
from backend.app.application.errors import ApplicationError

_EXPLICIT_TASK: dict[str, Any] = {
    "name": "任务 A",
    "source_downloader_ids": ["dl-1", "dl-2"],
    "source_filters": {
        "tags": ["保种"],
        "paths": {"exclude": ["/downloads/tmp"]},
    },
    "target_sites": ["mteam"],
    "recall_strategy": "NAME_ONLY",
    "max_sources_per_run": 500,
    "max_adds_per_run": 20,
    "max_name_search_per_run": 10,
    "skip_seeded_sites": False,
    "only_new_since_last_run": False,
    "schedule_mode": "CRON",
    "cron_expression": "0 4 * * *",
    "dry_run": True,
    "notify": False,
}


def _created() -> dict[str, Any]:
    return _task_payload(dict(_EXPLICIT_TASK))


def test_create_keeps_explicit_values() -> None:
    values = _created()
    assert values["source_downloader_ids"] == ["dl-1", "dl-2"]
    assert values["source_filters"]["tags"]["values"] == ["保种"]
    assert values["source_filters"]["paths"]["exclude"] == ["/downloads/tmp"]
    assert values["max_sources_per_run"] == 500
    assert values["max_adds_per_run"] == 20
    assert values["max_name_search_per_run"] == 10
    assert values["skip_seeded_sites"] is False
    assert values["only_new_since_last_run"] is False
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
            "source_downloader_ids": ["dl-1"],
            "target_sites": ["mteam"],
        }
    )
    assert values["source_filters"]["hashes"] == []
    assert values["source_filters"]["tags"]["values"] == []
    assert values["max_sources_per_run"] == 2000
    assert values["max_adds_per_run"] == 50
    assert values["max_name_search_per_run"] == 20
    assert values["skip_seeded_sites"] is True
    # 首次批次必须全量，后续只跑新增（由批次扫描判断「上次成功批次」）
    assert values["only_new_since_last_run"] is True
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


def test_scope_requires_downloaders() -> None:
    with pytest.raises(ApplicationError):
        _task_payload({"name": "空范围", "source_downloader_ids": [], "target_sites": ["mteam"]})


def test_invalid_filter_is_rejected_with_stable_code() -> None:
    with pytest.raises(ApplicationError) as excinfo:
        _task_payload(
            {
                "name": "坏过滤",
                "source_downloader_ids": ["dl-1"],
                "source_filters": {"tags": {"mode": "MAYBE", "values": []}},
                "target_sites": ["mteam"],
            }
        )
    assert excinfo.value.code == "CROSS_SEED_FILTER_INVALID"


def test_budget_bounds_are_enforced() -> None:
    with pytest.raises(ApplicationError):
        _task_payload(
            {
                "name": "越界",
                "source_downloader_ids": ["dl-1"],
                "source_filters": {},
                "target_sites": ["mteam"],
                "max_adds_per_run": 0,
            }
        )
