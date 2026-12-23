from __future__ import annotations

from datetime import UTC, datetime

from backend.app.application.onboarding import (
    ONBOARDING_TOUR_VERSION,
    OnboardingPreferenceView,
    OnboardingStateView,
    checklist_items,
    preference_view,
)


def test_checklist_has_expected_order_and_optional_flag() -> None:
    items = checklist_items({"site_ready": True})

    assert [item.key for item in items] == [
        "site_ready",
        "downloader_ready",
        "iyuu_ready",
        "unpack_task_created",
        "dry_run_completed",
        "publish_task_created",
        "publish_reviewed",
    ]
    assert [item.optional for item in items] == [
        False,
        False,
        True,
        False,
        False,
        False,
        False,
    ]
    assert items[0].completed is True
    assert all(item.completed is False for item in items[1:])
    assert all(item.title and item.hint and item.route for item in items)


def test_preference_view_defaults_when_row_absent() -> None:
    view = preference_view(None)

    assert view.tour_seen_version == 0
    assert view.checklist_collapsed is False
    assert view.checklist_hidden is False


def test_should_auto_start_only_before_current_tour_version_seen() -> None:
    def state(seen: int) -> OnboardingStateView:
        return OnboardingStateView(
            generated_at=datetime.now(UTC),
            tour_current_version=ONBOARDING_TOUR_VERSION,
            preferences=OnboardingPreferenceView(seen, False, False),
            checklist=checklist_items({}),
        )

    assert state(0).should_auto_start is True
    assert state(ONBOARDING_TOUR_VERSION - 1).should_auto_start is True
    assert state(ONBOARDING_TOUR_VERSION).should_auto_start is False
    assert state(ONBOARDING_TOUR_VERSION + 1).should_auto_start is False
