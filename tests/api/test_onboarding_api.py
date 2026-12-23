"""新手引导接口契约测试：只读聚合、偏好持久化与权限边界。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.dependencies import CSRF_COOKIE
from backend.app.application.onboarding import ONBOARDING_TOUR_VERSION
from backend.app.config import AppSettings
from backend.app.infrastructure.persistence.models import (
    CrossSeedBatch,
    CrossSeedIndexSetting,
    CrossSeedRun,
    Downloader,
    OnboardingPreference,
    PublishItem,
    PublishSource,
    PublishTask,
    SecretRecord,
    Site,
    UnpackDefinition,
    new_uuid,
)
from backend.app.main import create_app

_PASSWORD = "synthetic correct horse battery staple"


def _authenticated_client(tmp_path: Path) -> tuple[TestClient, FastAPI]:
    settings = AppSettings(
        config_dir=(tmp_path / "config").resolve(),
        data_dir=(tmp_path / "data").resolve(),
        seeding_health_enabled=False,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(settings=settings)
    client = TestClient(app, base_url="https://testserver")
    client.__enter__()
    setup = client.post("/api/v1/auth/setup", json={"username": "admin", "password": _PASSWORD})
    assert setup.status_code == 201
    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": _PASSWORD})
    assert login.status_code == 200
    return client, app


def _csrf(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(CSRF_COOKIE)
    assert token is not None
    return {"X-CSRF-Token": token}


def _items(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in body["checklist"]["items"]}


def _completed_keys(body: dict[str, Any]) -> list[str]:
    return [key for key, item in _items(body).items() if item["completed"]]


def _site(*, name: str, status: str, enabled: bool, now: datetime) -> Site:
    return Site(
        id=new_uuid(),
        name=name,
        type="MTEAM",
        base_url="https://synthetic-site.example.invalid",
        credential_kind="API_KEY",
        secret_id=None,
        capabilities={},
        connection_status=status,
        enabled=enabled,
        version=1,
        last_test_at=now,
        created_at=now,
        updated_at=now,
    )


def _downloader(*, name: str, status: str, enabled: bool, now: datetime) -> Downloader:
    return Downloader(
        id=new_uuid(),
        name=name,
        type="QBITTORRENT",
        base_url="http://synthetic-downloader.example.invalid:8080",
        secret_id=None,
        monitor_rules={},
        path_mappings=[],
        capabilities={},
        connection_status=status,
        path_mapping_status=status,
        enabled=enabled,
        version=1,
        last_test_at=now,
        created_at=now,
        updated_at=now,
    )


def _batch(*, dry_run: bool, key: str, now: datetime) -> CrossSeedBatch:
    return CrossSeedBatch(
        id=new_uuid(),
        task_id=None,
        trigger_label="synthetic onboarding dry run",
        trigger_kind="MANUAL",
        status="RUNNING",
        phase="SCAN",
        dry_run=dry_run,
        downloader_ids=[],
        target_sites=[],
        stats={},
        skip_reasons={},
        idempotency_key=key,
        started_at=now,
        created_at=now,
        updated_at=now,
    )


def _run(
    *, result: str, key: str, now: datetime, dry_run_batch_id: str | None = None
) -> CrossSeedRun:
    return CrossSeedRun(
        id=new_uuid(),
        task_id=None,
        batch_id=dry_run_batch_id,
        source="MANUAL",
        trigger_label="synthetic onboarding single run",
        source_key=f"synthetic-source-{key}",
        source_torrent_name="synthetic torrent",
        source_site_key=None,
        target_site_key="synthetic-site",
        strategy="AUTO",
        status="COMPLETED",
        result=result,
        duration_ms=0,
        idempotency_key=key,
        trigger_kind="MANUAL",
        catch_up_windows=1,
        started_at=now,
        finished_at=now,
        created_at=now,
        updated_at=now,
    )


def test_onboarding_endpoints_require_admin_session(tmp_path: Path) -> None:
    settings = AppSettings(
        config_dir=(tmp_path / "config").resolve(),
        data_dir=(tmp_path / "data").resolve(),
        seeding_health_enabled=False,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    client = TestClient(create_app(settings=settings), base_url="https://testserver")
    client.__enter__()
    try:
        assert client.get("/api/v1/onboarding").status_code == 401
        assert (
            client.put("/api/v1/onboarding/preferences", json={"tour_seen_version": 1}).status_code
            == 401
        )
    finally:
        client.__exit__(None, None, None)


def test_get_onboarding_defaults_without_side_effects(tmp_path: Path) -> None:
    client, app = _authenticated_client(tmp_path)
    try:
        response = client.get("/api/v1/onboarding")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["tour"] == {
            "current_version": ONBOARDING_TOUR_VERSION,
            "seen_version": 0,
            "should_auto_start": True,
        }
        assert body["preferences"] == {"checklist_collapsed": False, "checklist_hidden": False}
        items = _items(body)
        assert list(items) == [
            "site_ready",
            "downloader_ready",
            "iyuu_ready",
            "unpack_task_created",
            "dry_run_completed",
            "publish_task_created",
            "publish_reviewed",
        ]
        assert items["iyuu_ready"]["optional"] is True
        assert all(item["completed"] is False for item in items.values())
        assert body["checklist"]["completed_count"] == 0
        assert body["checklist"]["total_count"] == 7
        assert body["checklist"]["all_completed"] is False

        with app.state.runtime.session_factory() as session:
            assert session.get(OnboardingPreference, "default") is None
    finally:
        client.__exit__(None, None, None)


def test_checklist_reflects_real_progress(tmp_path: Path) -> None:
    client, app = _authenticated_client(tmp_path)
    try:
        now = datetime.now(UTC)
        with app.state.runtime.session_factory() as session:
            session.add(_site(name="synthetic failed site", status="FAILED", enabled=True, now=now))
            session.add(
                _downloader(
                    name="synthetic disabled downloader", status="OK", enabled=False, now=now
                )
            )
            session.add(_batch(dry_run=False, key="onboarding-not-dry-run", now=now))
            session.commit()

        partial = client.get("/api/v1/onboarding").json()
        assert _completed_keys(partial) == []
        assert partial["checklist"]["completed_count"] == 0

        secret_id = new_uuid()
        with app.state.runtime.session_factory() as session:
            session.add(_site(name="synthetic ready site", status="OK", enabled=True, now=now))
            session.add(
                _downloader(name="synthetic ready downloader", status="OK", enabled=True, now=now)
            )
            session.add(
                SecretRecord(
                    id=secret_id,
                    kind="cross_seed_index_token",
                    ciphertext="synthetic-ciphertext",
                    key_version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            setting = session.get(CrossSeedIndexSetting, "default")
            if setting is None:
                setting = CrossSeedIndexSetting(
                    id="default",
                    enabled=True,
                    token_secret_id=secret_id,
                    base_url="https://2025.iyuu.cn",
                    batch_size=200,
                    sid_map={},
                    auto_refresh_enabled=False,
                    refresh_interval_minutes=30,
                    refresh_batch_size=200,
                    refresh_cursor=None,
                    refresh_processed=0,
                    refresh_total=0,
                    refresh_last_result={},
                    connection_status="OK",
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(setting)
            else:
                setting.token_secret_id = secret_id
                setting.enabled = True
                setting.updated_at = now
            session.add(
                UnpackDefinition(
                    id=new_uuid(),
                    name="synthetic onboarding task",
                    trigger_kind="MANUAL",
                    task_kind="MANUAL",
                    status="PENDING_EXECUTION",
                    source_kind="DIRECTORY",
                    execution_scope_kind="ALL_MATCHING_MEDIA",
                    source_config={},
                    file_filter={},
                    site_ids=[],
                    output_config={},
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(_batch(dry_run=True, key="onboarding-dry-run", now=now))
            publish_task_id = new_uuid()
            publish_source_id = new_uuid()
            session.add(
                PublishTask(
                    id=publish_task_id,
                    type="ONE_SEED_MULTI_SITE",
                    title="synthetic publish task",
                    status="COMPLETED",
                    options={},
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                PublishSource(
                    id=publish_source_id,
                    task_id=publish_task_id,
                    ordinal=1,
                    source_kind="LOCAL_MEDIA",
                    name="synthetic movie",
                    created_at=now,
                    updated_at=now,
                    data_state="READY",
                    file_manifest=[],
                    local_evidence={},
                    source_flags={},
                    site_params={},
                    torrent_build_progress={},
                )
            )
            session.flush()
            session.add(
                PublishItem(
                    id=new_uuid(),
                    task_id=publish_task_id,
                    source_id=publish_source_id,
                    target_site_id=new_uuid(),
                    target_site_code="HDTIME",
                    status="SEEDING",
                    idempotency_key="synthetic-publish-item",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.commit()

        complete = client.get("/api/v1/onboarding").json()
        assert _completed_keys(complete) == [
            "site_ready",
            "downloader_ready",
            "iyuu_ready",
            "unpack_task_created",
            "dry_run_completed",
            "publish_task_created",
            "publish_reviewed",
        ]
        assert complete["checklist"]["completed_count"] == 7
        assert complete["checklist"]["total_count"] == 7
        assert complete["checklist"]["all_completed"] is True
    finally:
        client.__exit__(None, None, None)


def test_checklist_accepts_single_run_dry_run_without_batch(tmp_path: Path) -> None:
    client, app = _authenticated_client(tmp_path)
    try:
        now = datetime.now(UTC)
        with app.state.runtime.session_factory() as session:
            session.add(_run(result="SUCCESS", key="onboarding-real-run", now=now))
            session.commit()

        non_dry = client.get("/api/v1/onboarding").json()
        assert _completed_keys(non_dry) == []

        with app.state.runtime.session_factory() as session:
            session.add(_run(result="DRY_RUN", key="onboarding-single-dry-run", now=now))
            session.commit()

        single_dry = client.get("/api/v1/onboarding").json()
        assert _completed_keys(single_dry) == ["dry_run_completed"]
        assert single_dry["checklist"]["completed_count"] == 1
        assert single_dry["checklist"]["all_completed"] is False
    finally:
        client.__exit__(None, None, None)


def test_preferences_partial_update_and_persistence(tmp_path: Path) -> None:
    client, app = _authenticated_client(tmp_path)
    try:
        path = "/api/v1/onboarding/preferences"
        missing_csrf = client.put(path, json={"tour_seen_version": 1})
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "CSRF_INVALID"

        first = client.put(
            path,
            json={"tour_seen_version": ONBOARDING_TOUR_VERSION},
            headers=_csrf(client),
        )
        assert first.status_code == 200
        assert first.json()["tour"]["seen_version"] == ONBOARDING_TOUR_VERSION
        assert first.json()["tour"]["should_auto_start"] is False
        assert first.json()["preferences"] == {
            "checklist_collapsed": False,
            "checklist_hidden": False,
        }

        second = client.put(path, json={"checklist_collapsed": True}, headers=_csrf(client))
        assert second.status_code == 200
        assert second.json()["tour"]["seen_version"] == ONBOARDING_TOUR_VERSION
        assert second.json()["preferences"] == {
            "checklist_collapsed": True,
            "checklist_hidden": False,
        }

        third = client.put(path, json={"checklist_hidden": True}, headers=_csrf(client))
        assert third.status_code == 200
        assert third.json()["preferences"] == {
            "checklist_collapsed": True,
            "checklist_hidden": True,
        }

        reloaded = client.get("/api/v1/onboarding").json()
        assert reloaded["tour"]["seen_version"] == ONBOARDING_TOUR_VERSION
        assert reloaded["tour"]["should_auto_start"] is False
        assert reloaded["preferences"] == {
            "checklist_collapsed": True,
            "checklist_hidden": True,
        }

        invalid = client.put(path, json={"tour_seen_version": -1}, headers=_csrf(client))
        assert invalid.status_code == 422
        too_new = client.put(
            path, json={"tour_seen_version": ONBOARDING_TOUR_VERSION + 1}, headers=_csrf(client)
        )
        assert too_new.status_code == 422
        overflow = client.put(path, json={"tour_seen_version": 10**20}, headers=_csrf(client))
        assert overflow.status_code == 422

        with app.state.runtime.session_factory() as session:
            row = session.get(OnboardingPreference, "default")
            assert row is not None
            assert row.version == 3
    finally:
        client.__exit__(None, None, None)
