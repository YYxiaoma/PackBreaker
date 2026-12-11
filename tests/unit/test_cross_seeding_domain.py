from __future__ import annotations

from dataclasses import replace

from backend.app.domain.cross_seeding import (
    ContentFingerprint,
    CrossSeedRecallStrategy,
    CrossSeedScheduleMode,
    CrossSeedStrategyUsed,
    recall_order,
    validate_schedule,
)


def test_recall_order_always_ends_with_name() -> None:
    assert recall_order(CrossSeedRecallStrategy.AUTO) == (
        CrossSeedStrategyUsed.KNOWN_MAPPING,
        CrossSeedStrategyUsed.PIECES_HASH,
        CrossSeedStrategyUsed.NAME,
    )
    assert recall_order(CrossSeedRecallStrategy.NAME_ONLY) == (CrossSeedStrategyUsed.NAME,)


def test_validate_schedule_manual_needs_no_period() -> None:
    assert validate_schedule(CrossSeedScheduleMode.MANUAL) == (True, "")


def test_validate_schedule_cron_and_interval() -> None:
    assert validate_schedule(CrossSeedScheduleMode.CRON, cron_expression="0 4 * * *") == (
        True,
        "0 4 * * *",
    )
    assert validate_schedule(CrossSeedScheduleMode.CRON, cron_expression="*/5 * * * *")[0]
    assert not validate_schedule(CrossSeedScheduleMode.CRON, cron_expression="0 4 * *")[0]
    assert validate_schedule(CrossSeedScheduleMode.INTERVAL, interval_minutes=360)[0]
    assert not validate_schedule(CrossSeedScheduleMode.INTERVAL, interval_minutes=1)[0]


def test_content_fingerprint_key_is_stable_and_ignores_hash() -> None:
    first = ContentFingerprint(
        torrent_hash="hash-a",
        pieces_hash="a" * 40,
        v2_merkle_root=None,
        piece_length=1 << 20,
        total_size=4096,
        file_count=2,
        file_signature="a.mkv:1024|b.srt:3072",
    )
    second = replace(first, torrent_hash="hash-b")
    assert first.content_key == second.content_key
    changed = replace(first, pieces_hash="b" * 40)
    assert changed.content_key != first.content_key
