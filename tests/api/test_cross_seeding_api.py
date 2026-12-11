from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.dependencies import (
    AccessPrincipal,
    require_admin_csrf_principal,
    require_admin_principal,
)
from backend.app.config import AppSettings
from backend.app.main import create_app


def test_cross_seeding_api_task_and_run_skeleton(tmp_path: Path) -> None:
    settings = AppSettings(
        config_dir=(tmp_path / "config").resolve(),
        data_dir=(tmp_path / "data").resolve(),
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(settings=settings)
    principal = AccessPrincipal(kind="admin_session", subject_id="synthetic")
    app.dependency_overrides[require_admin_principal] = lambda: principal
    app.dependency_overrides[require_admin_csrf_principal] = lambda: principal

    with TestClient(app, base_url="https://testserver") as client:
        summary = client.get("/api/v1/cross-seeding/summary")
        assert summary.status_code == 200
        assert summary.json()["auto_approved"] is False

        sources = client.get("/api/v1/cross-seeding/sources")
        assert sources.status_code == 200
        assert sources.json() == []

        created = client.post(
            "/api/v1/cross-seeding/tasks",
            json={
                "name": "电影A跨站辅种",
                "source_downloader_id": "downloader-a",
                "source_torrent_hash": "a" * 40,
                "source_torrent_name": "Movie.A.2024.1080p",
                "source_save_path": "/downloads/Movie.A.2024",
                "target_sites": ["mteam", "ubits"],
                "recall_strategy": "PIECES_FIRST",
                "schedule_mode": "CRON",
                "cron_expression": "0 4 * * *",
                "dry_run": True,
            },
        )
        assert created.status_code == 201
        task = created.json()
        assert task["version"] == 1
        assert task["source_key"]

        listing = client.get("/api/v1/cross-seeding/tasks")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        updated = client.put(
            f"/api/v1/cross-seeding/tasks/{task['id']}",
            headers={"If-Match": "1"},
            json={"name": "电影A辅种计划", "dry_run": False},
        )
        assert updated.status_code == 200
        assert updated.json()["version"] == 2
        assert updated.json()["name"] == "电影A辅种计划"
        # 局部更新只改显式字段，不得把召回策略与调度配置重置为默认值
        assert updated.json()["recall_strategy"] == "PIECES_FIRST"
        assert updated.json()["schedule_mode"] == "CRON"
        assert updated.json()["cron_expression"] == "0 4 * * *"
        assert updated.json()["dry_run"] is False

        conflict = client.put(
            f"/api/v1/cross-seeding/tasks/{task['id']}",
            headers={"If-Match": "1"},
            json={"name": "过期版本"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "CROSS_SEED_VERSION_CONFLICT"

        # 暂停是最常用的局部操作，同样不得丢失调度与策略配置
        paused = client.put(
            f"/api/v1/cross-seeding/tasks/{task['id']}",
            headers={"If-Match": "2"},
            json={"status": "PAUSED"},
        )
        assert paused.status_code == 200
        assert paused.json()["status"] == "PAUSED"
        assert paused.json()["recall_strategy"] == "PIECES_FIRST"
        assert paused.json()["schedule_mode"] == "CRON"
        assert paused.json()["cron_expression"] == "0 4 * * *"
        assert paused.json()["dry_run"] is False

        # 立即执行只入队：202 + run_id 立即返回，真实 ADD 交给后台 driver。
        # 这样前端不会再因为几十 GB 的 Piece 校验超时而重复点击。
        started = client.post(f"/api/v1/cross-seeding/tasks/{task['id']}/run")
        assert started.status_code == 202
        queued = started.json()
        assert queued["run_id"]
        assert queued["status"] == "RUNNING"
        assert queued["result"] is None

        # 同一分钟内重复点击合并到同一运行记录，不会重复入队
        again = client.post(f"/api/v1/cross-seeding/tasks/{task['id']}/run")
        assert again.status_code == 202
        assert again.json()["run_id"] == queued["run_id"]

        run_detail = client.get(f"/api/v1/cross-seeding/runs/{queued['run_id']}")
        assert run_detail.status_code == 200
        assert run_detail.json()["task_id"] == task["id"]
        assert run_detail.json()["source"] == "TASK"
        assert run_detail.json()["status"] in {"RUNNING", "COMPLETED"}

        runs = client.get("/api/v1/cross-seeding/runs")
        assert runs.status_code == 200
        assert runs.json()["total"] == 1

        by_task = client.get("/api/v1/cross-seeding/runs", params={"task_id": task["id"]})
        assert by_task.status_code == 200
        assert by_task.json()["total"] == 1
        other_task = client.get("/api/v1/cross-seeding/runs", params={"task_id": "no-such-task"})
        assert other_task.json()["total"] == 0

        cleared = client.post("/api/v1/cross-seeding/cache/clear")
        assert cleared.status_code == 200
        assert cleared.json() == {"cleared": True, "plans_cleared": 0}

        preview = client.post(
            "/api/v1/cross-seeding/preview",
            json={"source_key": task["source_key"], "target_sites": ["mteam"]},
        )
        assert preview.status_code == 422
        assert preview.json()["code"] == "CROSS_SEED_PLAN_INVALID"

        execute = client.post("/api/v1/cross-seeding/execute", json={"plan_digest": "x"})
        assert execute.status_code == 422
        assert execute.json()["code"] == "CROSS_SEED_PLAN_INVALID"

        # 删除同样要求 If-Match，且不能让历史执行记录一起消失
        no_match = client.delete(f"/api/v1/cross-seeding/tasks/{task['id']}")
        assert no_match.status_code == 428
        assert no_match.json()["code"] == "CROSS_SEED_VERSION_CONFLICT"

        deleted = client.delete(
            f"/api/v1/cross-seeding/tasks/{task['id']}", headers={"If-Match": "3"}
        )
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "id": task["id"]}

        assert client.get("/api/v1/cross-seeding/tasks").json()["total"] == 0
        runs_after = client.get("/api/v1/cross-seeding/runs")
        assert runs_after.status_code == 200
        assert runs_after.json()["total"] == 1
        assert runs_after.json()["items"][0]["task_id"] is None


def test_cross_seeding_index_settings_api(tmp_path: Path) -> None:
    """IYUU 配置：Token 只回「已配置」，保存即热生效，清除后回落到未配置。"""

    settings = AppSettings(
        config_dir=(tmp_path / "config").resolve(),
        data_dir=(tmp_path / "data").resolve(),
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(settings=settings)
    principal = AccessPrincipal(kind="admin_session", subject_id="synthetic")
    app.dependency_overrides[require_admin_principal] = lambda: principal
    app.dependency_overrides[require_admin_csrf_principal] = lambda: principal

    with TestClient(app, base_url="https://testserver") as client:
        initial = client.get("/api/v1/cross-seeding/index/settings")
        assert initial.status_code == 200
        body = initial.json()
        assert body["enabled"] is False
        assert body["token_configured"] is False
        assert body["connection_status"] == "UNTESTED"
        assert "token" not in body
        assert client.get("/api/v1/cross-seeding/index/status").json()["enabled"] is False

        saved = client.put(
            "/api/v1/cross-seeding/index/settings",
            json={
                "enabled": True,
                "token_action": "SET",
                "token": "IYUU-TEST-TOKEN-1234",
                "base_url": "https://2025.iyuu.cn",
                "batch_size": 150,
                "sid_map": {"1": "mteam"},
                "auto_refresh_enabled": True,
                "refresh_interval_minutes": 60,
                "refresh_batch_size": 120,
                "expected_version": body["version"],
            },
        )
        assert saved.status_code == 200
        data = saved.json()
        assert data["token_configured"] is True
        assert data["batch_size"] == 150
        assert data["sid_map"] == {"1": "mteam"}
        assert data["version"] == body["version"] + 1
        # 明文绝不能出现在响应里
        assert "IYUU-TEST-TOKEN-1234" not in saved.text

        # 保存后 provider 立即生效，无需重启
        assert client.get("/api/v1/cross-seeding/index/status").json()["providers"] == ["iyuu"]

        # 空库推进一片：不触网，只回进度
        refreshed = client.post("/api/v1/cross-seeding/index/refresh?limit=10")
        assert refreshed.status_code == 200
        progress = refreshed.json()
        assert progress["requested"] == 0
        assert progress["total"] == 0
        assert progress["processed"] == 0

        invalid = client.put(
            "/api/v1/cross-seeding/index/settings",
            json={
                "token_action": "SET",
                "token": "IYUU-TEST-TOKEN-1234",
                "base_url": "http://not-https.test",
            },
        )
        assert invalid.status_code == 422
        assert invalid.json()["code"] == "CROSS_SEED_INDEX_SETTING_INVALID"

        stale = client.put(
            "/api/v1/cross-seeding/index/settings",
            json={"token_action": "KEEP", "expected_version": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "CROSS_SEED_INDEX_SETTING_CONFLICT"

        cleared = client.put(
            "/api/v1/cross-seeding/index/settings",
            json={"token_action": "CLEAR", "enabled": False},
        )
        assert cleared.status_code == 200
        assert cleared.json()["token_configured"] is False
        assert client.get("/api/v1/cross-seeding/index/status").json()["enabled"] is False
