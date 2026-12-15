from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.dependencies import (
    AccessPrincipal,
    require_admin_csrf_principal,
    require_admin_principal,
)
from backend.app.config import AppSettings
from backend.app.infrastructure.persistence.models import Downloader, Site
from backend.app.main import create_app


def test_cross_seeding_api_task_and_batch_skeleton(tmp_path: Path) -> None:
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
        # 作用域校验需要下载器与站点真实存在，先落最小记录
        with app.state.runtime.session_factory() as session:
            session.add(
                Downloader(
                    id="downloader-a",
                    name="下载器A",
                    type="QBITTORRENT",
                    base_url="http://127.0.0.1:8080",
                    # 停用的下载器不会被扫描（无凭据也会连接失败），仅用于通过作用域校验
                    enabled=False,
                )
            )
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
            session.add(
                Site(
                    id="site-ubits",
                    name="ubits",
                    type="UBITS",
                    base_url="https://ubits.club",
                    credential_kind="COOKIE",
                    enabled=True,
                )
            )
            session.commit()

        summary = client.get("/api/v1/cross-seeding/summary")
        assert summary.status_code == 200
        assert summary.json()["auto_approved"] is False

        sources = client.get("/api/v1/cross-seeding/sources")
        assert sources.status_code == 200
        assert sources.json() == []

        facets = client.get("/api/v1/cross-seeding/sources/facets")
        assert facets.status_code == 200
        assert facets.json() == {"total": 0, "tags": [], "categories": [], "paths": []}

        scope = client.post(
            "/api/v1/cross-seeding/tasks/scope-preview",
            json={
                "source_downloader_ids": ["downloader-a"],
                "source_filters": {"tags": ["保种"]},
            },
        )
        assert scope.status_code == 200
        assert scope.json()["matched"] == 0
        assert scope.json()["samples"] == []

        created = client.post(
            "/api/v1/cross-seeding/tasks",
            json={
                "name": "电影A跨站辅种",
                "source_downloader_ids": ["downloader-a"],
                "source_filters": {"tags": ["保种"]},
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
        assert task["source_downloader_ids"] == ["downloader-a"]
        assert task["filter_summary"] == ["标签任一：保种"]
        assert task["max_adds_per_run"] == 50

        # 过滤器写错必须是稳定错误码，而不是笼统的 422
        bad_filter = client.post(
            "/api/v1/cross-seeding/tasks",
            json={
                "name": "坏过滤",
                "source_downloader_ids": ["downloader-a"],
                "source_filters": {"tags": {"mode": "MAYBE", "values": []}},
                "target_sites": ["mteam"],
            },
        )
        assert bad_filter.status_code == 422
        assert bad_filter.json()["code"] == "CROSS_SEED_FILTER_INVALID"

        empty_scope = client.post(
            "/api/v1/cross-seeding/tasks",
            json={"name": "空范围", "source_downloader_ids": [], "target_sites": ["mteam"]},
        )
        assert empty_scope.status_code == 422

        unknown_downloader = client.post(
            "/api/v1/cross-seeding/tasks",
            json={
                "name": "不存在的下载器",
                "source_downloader_ids": ["downloader-missing"],
                "target_sites": ["mteam"],
            },
        )
        assert unknown_downloader.status_code == 422
        assert "下载器不存在或已删除" in unknown_downloader.json()["detail"]

        unknown_site = client.post(
            "/api/v1/cross-seeding/tasks",
            json={
                "name": "未启用的站点",
                "source_downloader_ids": ["downloader-a"],
                "target_sites": ["nosuchsite"],
            },
        )
        assert unknown_site.status_code == 422
        assert "站点未启用或不存在" in unknown_site.json()["detail"]

        listing = client.get("/api/v1/cross-seeding/tasks")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

        updated = client.put(
            f"/api/v1/cross-seeding/tasks/{task['id']}",
            headers={"If-Match": "1"},
            json={"name": "电影A辅种计划", "dry_run": False, "max_adds_per_run": 5},
        )
        assert updated.status_code == 200
        assert updated.json()["version"] == 2
        assert updated.json()["name"] == "电影A辅种计划"
        # 局部更新只改显式字段，不得把召回策略与调度配置重置为默认值
        assert updated.json()["recall_strategy"] == "PIECES_FIRST"
        assert updated.json()["schedule_mode"] == "CRON"
        assert updated.json()["cron_expression"] == "0 4 * * *"
        assert updated.json()["dry_run"] is False
        assert updated.json()["max_adds_per_run"] == 5
        assert updated.json()["source_filters"]["tags"]["values"] == ["保种"]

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

        # 立即执行只入队一条批次：202 + batch_id 立即返回，扫描/召回/ADD 交给 driver。
        started = client.post(f"/api/v1/cross-seeding/tasks/{task['id']}/run")
        assert started.status_code == 202
        queued = started.json()
        assert queued["batch_id"]
        assert queued["status"] == "RUNNING"

        # 同一分钟内重复点击合并到同一批次，不会重复入队
        again = client.post(f"/api/v1/cross-seeding/tasks/{task['id']}/run")
        assert again.status_code == 202
        assert again.json()["batch_id"] == queued["batch_id"]

        batch = client.get(f"/api/v1/cross-seeding/batches/{queued['batch_id']}")
        assert batch.status_code == 200
        body = batch.json()
        assert body["task_id"] == task["id"]
        assert body["phase"] == "SCAN"
        assert body["runs"] == []
        assert body["item_total"] == 0

        batches = client.get("/api/v1/cross-seeding/batches")
        assert batches.status_code == 200
        assert batches.json()["total"] == 1
        assert (
            client.get("/api/v1/cross-seeding/batches", params={"task_id": "no-such-task"}).json()[
                "total"
            ]
            == 0
        )

        assert client.get(f"/api/v1/cross-seeding/batches/{queued['batch_id']}").status_code == 200
        assert client.get("/api/v1/cross-seeding/batches/no-such-batch").json()["code"] == (
            "CROSS_SEED_BATCH_NOT_FOUND"
        )

        runs = client.get("/api/v1/cross-seeding/runs")
        assert runs.status_code == 200
        # 子运行由 driver 扫描派发时才创建
        assert runs.json()["total"] == 0

        cleared = client.post("/api/v1/cross-seeding/cache/clear")
        assert cleared.status_code == 200
        assert cleared.json() == {"cleared": True, "plans_cleared": 0}

        preview = client.post(
            "/api/v1/cross-seeding/preview",
            json={"source_key": "missing-key", "target_sites": ["mteam"]},
        )
        assert preview.status_code == 422
        assert preview.json()["code"] == "CROSS_SEED_PLAN_INVALID"

        execute = client.post("/api/v1/cross-seeding/execute", json={"plan_digest": "x"})
        assert execute.status_code == 422
        assert execute.json()["code"] == "CROSS_SEED_PLAN_INVALID"

        # 删除同样要求 If-Match，且不能让历史批次一起消失
        no_match = client.delete(f"/api/v1/cross-seeding/tasks/{task['id']}")
        assert no_match.status_code == 428
        assert no_match.json()["code"] == "CROSS_SEED_VERSION_CONFLICT"

        deleted = client.delete(
            f"/api/v1/cross-seeding/tasks/{task['id']}", headers={"If-Match": "3"}
        )
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "id": task["id"]}

        assert client.get("/api/v1/cross-seeding/tasks").json()["total"] == 0
        batches_after = client.get("/api/v1/cross-seeding/batches")
        assert batches_after.status_code == 200
        assert batches_after.json()["total"] == 1
        assert batches_after.json()["items"][0]["task_id"] is None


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
