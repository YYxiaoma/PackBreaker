from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.publish import (
    AiReviseProposal,
    CreateTaskInput,
    PublishSeedError,
    PublishService,
    SourceInput,
    SubmitOutcome,
    _write_checkpoint_atomic,
    read_asset_file,
)
from backend.app.application.secrets import SecretStore
from backend.app.domain.publish import (
    PublishItemStatus,
    PublishReviewDecision,
    PublishSourceKind,
    PublishTaskType,
)
from backend.app.infrastructure.adapters.publish_nexusphp import PublishSiteError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.models import (
    Downloader,
    PublishAsset,
    PublishDraft,
    PublishItem,
    PublishJournal,
    PublishQueueEntry,
    PublishSource,
    PublishTask,
    Site,
    SitePublishSetting,
    new_uuid,
    utc_now,
)
from backend.app.infrastructure.publish_media import GeneratedScreenshot, MediaAnalysis
from backend.app.infrastructure.publish_ptgen import MetadataFetchResult
from backend.app.infrastructure.torrent_writer import build_torrent, summarize_torrent


def test_update_settings_rejects_invalid_sections(tmp_path: Path) -> None:
    service, _factory, _site_id, _calls = _setup(tmp_path)
    before = service.get_settings()
    invalid_payloads: list[dict[str, Any]] = [
        {"seeding": None},
        {"queue": {"site_concurrency": 0}},
        {"screenshots": {"default_count": 11}},
        {"seeding": {"verify_mode": "BAD"}},
        {"ai": {"timeout_seconds": 1}},
        {"screenshots": {"unknown_key": True}},
    ]
    for payload in invalid_payloads:
        with pytest.raises(Exception) as caught:
            service.update_settings(payload)
        assert getattr(caught.value, "code", "") == "PUBLISH_INVALID_INPUT"
    assert service.get_settings()["queue"] == before["queue"]


def test_ready_source_primitives(tmp_path: Path) -> None:
    service, factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    item = detail["items"][0]
    source = service.get_source_detail(item["source_id"])
    source_id = item["source_id"]

    # 已提交/已发布条目的来源不允许重新预检覆盖状态。
    with factory() as session:
        row = session.get(PublishItem, item["id"])
        assert row is not None
        row.status = PublishItemStatus.SUBMITTED.value
        row.submitted_at = utc_now()
        session.commit()
    with pytest.raises(Exception) as caught:
        asyncio.run(service.rerun_precheck(source_id))
    assert getattr(caught.value, "code", "") == "PUBLISH_TASK_LOCKED"
    with factory() as session:
        row = session.get(PublishItem, item["id"])
        assert row is not None
        assert row.status == PublishItemStatus.SUBMITTED.value
        row.status = PublishItemStatus.PENDING_REVIEW.value
        row.submitted_at = None
        session.commit()

    # 空列表代表“明确不选截图”，不能被默认勾选回填。
    shot = source["draft"]["screenshots"][0]
    patched = service.patch_draft(
        source_id, expected_revision=1, fields={"selected_screenshot_ids": []}
    )
    assert patched["fields"]["selected_screenshot_ids"] == []
    refreshed = service.get_source_detail(source_id)
    assert refreshed["draft"]["fields"]["selected_screenshot_ids"] == []
    assert all(shot_item["selected"] is False for shot_item in refreshed["draft"]["screenshots"])
    with factory() as session:
        assets = list(
            session.scalars(select(PublishAsset).where(PublishAsset.source_id == source_id))
        )
        assert assets and all(asset.selected is False for asset in assets)

    # 复用来源时复制资产文件并重写海报 URL；删除旧任务不影响新任务。
    old_asset = next(asset for asset in assets if asset.kind == "SCREENSHOT")
    poster_url = f"/api/v1/publish/sources/{source_id}/assets/{old_asset.id}"
    service.patch_draft(
        source_id,
        expected_revision=2,
        fields={"poster": poster_url, "selected_screenshot_ids": [shot["id"]]},
    )
    new_task_id = new_uuid()
    new_source_id = new_uuid()
    now = utc_now()
    with factory() as session:
        session.add(
            PublishTask(
                id=new_task_id,
                type=PublishTaskType.ONE_SEED_MULTI_SITE.value,
                title="reuse",
                status="ANALYZING",
                options={},
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            PublishSource(
                id=new_source_id,
                task_id=new_task_id,
                ordinal=1,
                source_kind=PublishSourceKind.PUBLISHED_SEED.value,
                name="reuse",
                total_size=4096,
                file_manifest=[],
                local_root=None,
                local_evidence={},
                data_state="PENDING",
                source_flags={},
                site_params={},
                torrent_build_progress={},
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    reused = service._reuse_published_source(source_id, new_source_id)  # noqa: SLF001
    assert reused is not None
    fields, copied_assets = reused
    assert copied_assets and copied_assets[0].file_path != old_asset.file_path
    copied_path = service._resolve_rel(copied_assets[0].file_path)  # noqa: SLF001
    assert copied_path is not None and copied_path.is_file()
    assert fields["poster"] == (
        f"/api/v1/publish/sources/{new_source_id}/assets/{copied_assets[0].id}"
    )
    service.delete_task(task_id, purge_assets=True)
    assert copied_path.is_file()


def test_cleanup_expired_artifacts_keeps_reused_file(tmp_path: Path) -> None:
    service, factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    source_id = detail["items"][0]["source_id"]
    with factory() as session:
        asset = session.scalar(
            select(PublishAsset).where(PublishAsset.source_id == source_id).limit(1)
        )
        assert asset is not None
        shared_path = asset.file_path
        new_task_id = new_uuid()
        new_source_id = new_uuid()
        now = utc_now()
        session.add(
            PublishTask(
                id=new_task_id,
                type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE.value,
                title="live",
                status="ANALYZING",
                options={},
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            PublishSource(
                id=new_source_id,
                task_id=new_task_id,
                ordinal=1,
                source_kind=PublishSourceKind.LOCAL_MEDIA.value,
                name="live",
                total_size=1,
                file_manifest=[],
                local_root=None,
                local_evidence={},
                data_state="PENDING",
                source_flags={},
                site_params={},
                torrent_build_progress={},
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            PublishAsset(
                id=new_uuid(),
                source_id=new_source_id,
                kind=asset.kind,
                ordinal=99,
                file_path=shared_path,
                selected=True,
                created_at=now,
            )
        )
        old_task = session.get(PublishTask, task_id)
        assert old_task is not None
        old_task.status = "COMPLETED"
        old_task.finished_at = now - timedelta(days=90)
        session.commit()
    stats = service.cleanup_expired_artifacts(now=utc_now())
    assert stats["assets_deleted"] >= 1
    resolved = service._resolve_rel(shared_path)  # noqa: SLF001
    assert resolved is not None and resolved.is_file()


class FakeSecrets:
    def get(self, secret_id: str, *, expected_kind: str | None = None) -> bytes:
        del secret_id, expected_kind
        return b"c_secure_pass=cookie"


class FakeClient:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls

    async def submit_upload(
        self,
        *,
        title: str,
        subtitle: str,
        description: str,
        category: str,
        resolution: str,
        medium: str,
        torrent_bytes: bytes,
        torrent_filename: str,
    ) -> SubmitOutcome:
        self.calls.append(
            {
                "title": title,
                "filename": torrent_filename,
                "bytes": len(torrent_bytes),
                "description": description,
            }
        )
        return SubmitOutcome(
            remote_url="https://site.example/details.php?id=1001",
            remote_torrent_id="1001",
        )


def _precheck_handler(request: httpx2.Request) -> httpx2.Response:
    path = request.url.path
    if path.endswith("/upload.php"):
        return httpx2.Response(
            200,
            text=(
                '<html><body><form action="upload.php" method="post" '
                'enctype="multipart/form-data">'
                '<input type="hidden" name="formhash" value="x">'
                '<input type="file" name="file">'
                '<select name="type"><option value="1">电影</option></select>'
                "</form></body></html>"
            ),
        )
    if path.endswith("/torrents.php"):
        return httpx2.Response(
            200,
            text='<html><body><table class="torrents"><tr><td>暂无</td></tr></table></body></html>',
        )
    if path.endswith("/details.php"):
        return httpx2.Response(
            200,
            text='<html><body><div id="kdescr">正常资源，无转载限制</div></body></html>',
        )
    return httpx2.Response(404, text="not found")


def _setup(
    tmp_path: Path,
    *,
    ai: bool = False,
    metadata_fetcher: Any | None = None,
    image_host_provider: str = "none",
    image_host_transport: httpx2.AsyncBaseTransport | None = None,
    precheck_transport: httpx2.AsyncBaseTransport | None = None,
    publisher_factory: Any | None = None,
    publisher_transport: httpx2.AsyncBaseTransport | None = None,
    analyzer_holder: dict[str, bool] | None = None,
) -> tuple[PublishService, sessionmaker[Session], str, list[dict[str, Any]]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)
    now = utc_now()
    site_id = new_uuid()
    with factory() as session:
        session.add(
            Site(
                id=site_id,
                name="测试PT",
                type="HDTIME",
                base_url="https://site.example",
                credential_kind="COOKIE",
                secret_id="secret-1",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            SitePublishSetting(
                site_id=site_id,
                site_code="HDTIME",
                profile_name="HDTime",
                enabled=True,
                updated_at=now,
            )
        )
        session.add(
            Downloader(
                id="dl-1",
                name="qb",
                type="QBITTORRENT",
                base_url="http://qb.example",
                secret_id=None,
                monitor_rules={},
                path_mappings=[],
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    calls: list[dict[str, Any]] = []
    analyzer_holder = analyzer_holder or {"ran": False}

    def analyzer(
        local_root: Path,
        manifest: Sequence[tuple[str, int]],
        source_name: str,
        out_dir: Path,
        *,
        screenshot_count: int,
    ) -> MediaAnalysis:
        del manifest, source_name, screenshot_count
        analyzer_holder["ran"] = True
        out_dir.mkdir(parents=True, exist_ok=True)
        shot = out_dir / "screenshot-01.jpg"
        shot.write_bytes(b"\xff\xd8" + b"0" * 100)
        return MediaAnalysis(
            title="测试影片 (2024) 2160p",
            media_info="General\nComplete name : /secret/path.mkv\nVideo\nHEVC",
            fields={"resolution": "2160p", "video_codec": "HEVC", "medium": "Blu-ray"},
            screenshots=(GeneratedScreenshot(str(shot), 1, shot.stat().st_size),),
        )

    async def reviewer(payload: dict[str, Any]) -> AiReviseProposal:
        del payload
        return AiReviseProposal(
            summary="修正标题",
            changes=(
                {
                    "field": "title",
                    "value": "【AI】测试影片 (2024) 2160p",
                    "reason": "规范化标题",
                },
            ),
            model="fake-model",
        )

    async def default_metadata_stub(*_args: Any, **_kwargs: Any) -> MetadataFetchResult:
        return MetadataFetchResult(status="NO_LINKS", message="stub")

    service = PublishService(
        factory,
        cast(SecretStore, FakeSecrets()),
        data_root=tmp_path / "data",
        media_analyzer=analyzer,
        publisher_factory=publisher_factory
        or (
            None
            if publisher_transport is not None
            else lambda *, base_url, cookie, timeout: FakeClient(calls)
        ),
        ai_reviewer=cast(Any, reviewer) if ai else None,
        metadata_fetcher=metadata_fetcher or default_metadata_stub,
        precheck_transport=precheck_transport or httpx2.MockTransport(_precheck_handler),
        publisher_transport=publisher_transport,
        image_host_transport=image_host_transport,
        local_media_roots=(tmp_path,),
    )
    service.update_settings({"image_host": {"provider": image_host_provider}})
    if ai:
        service.update_settings({"ai": {"enabled": True}})
    return service, factory, site_id, calls


def _movie_dir(tmp_path: Path) -> Path:
    root = tmp_path / "movie"
    root.mkdir()
    (root / "Test.Movie.2024.2160p.mkv").write_bytes(b"x" * 4096)
    return root


def test_local_media_create_review_publish_flow(tmp_path: Path) -> None:
    service, factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    assert detail["status"] == "PENDING_REVIEW"
    item = detail["items"][0]
    assert item["status"] == PublishItemStatus.PENDING_REVIEW.value
    source = service.get_source_detail(item["source_id"])
    assert source["source"]["data_state"] == "READY"
    assert source["draft"]["revision"] == 1
    assert "Complete name" not in source["draft"]["fields"]["media_info"]
    assert len(source["draft"]["screenshots"]) == 1
    source_items = source["items"]
    assert any(
        precheck["kind"] == "ADMISSION" and precheck["status"] == "PASS"
        for precheck in source_items[0]["prechecks"]
    )

    patched = service.patch_draft(
        item["source_id"],
        expected_revision=1,
        fields={"title": "手工修改标题"},
    )
    assert patched["revision"] == 2
    assert patched["fields"]["title"] == "手工修改标题"
    try:
        service.patch_draft(item["source_id"], expected_revision=1, fields={"title": "stale"})
        raise AssertionError("旧 revision 应冲突")
    except Exception as exc:
        assert getattr(exc, "code", "") == "PUBLISH_VERSION_CONFLICT"

    reviewed = service.review_items(
        item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
    )
    assert reviewed["items"] == [item["id"]]
    asyncio.run(service.process_pending())
    after = service.get_task(task_id)
    assert after["items"][0]["status"] == PublishItemStatus.SUBMITTED.value
    assert after["items"][0]["remote_url"] == "https://site.example/details.php?id=1001"
    assert len(calls) == 1 and calls[0]["title"] == "手工修改标题"
    queue = service.task_queue(task_id)
    assert queue["records"][0]["item_status"] == PublishItemStatus.SUBMITTED.value
    with factory() as session:
        journal = list(session.query(PublishJournal).all())
        assert any(row.action == "SUBMIT" and row.result == "OK" for row in journal)
        assert not any((row.response_summary or "").find("cookie") >= 0 for row in journal)


def test_ai_auto_revision_annotates_fields(tmp_path: Path) -> None:
    service, _factory, site_id, _calls = _setup(tmp_path, ai=True)
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA, local_path=str(_movie_dir(tmp_path))
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    detail = service.get_source_detail(item["source_id"])
    assert detail["draft"]["revision"] == 2
    assert detail["draft"]["fields"]["title"] == "【AI】测试影片 (2024) 2160p"
    change = detail["draft"]["ai_changes"]["title"]
    assert change["status"] == "applied"
    assert "规范化标题" in change["reason"]
    assert detail["ai_reviews"][0]["status"] == "APPLIED"


def test_origin_return_blocks_review(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    detail = service.get_task(task_id)
    item = detail["items"][0]
    with factory() as session:
        source = session.get(PublishSource, item["source_id"])
        assert source is not None
        source.source_site_id = site_id
        session.commit()
    asyncio.run(service.rerun_precheck(item["source_id"]))
    refreshed = service.get_source_detail(item["source_id"])
    origin = [p for p in refreshed["items"][0]["prechecks"] if p["kind"] == "ORIGIN_RETURN"][0]
    assert origin["status"] == "BLOCK"
    try:
        service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
        raise AssertionError("被拦截的条目不应允许发布")
    except Exception as exc:
        assert getattr(exc, "code", "") == "PUBLISH_PRECONDITION_FAILED"


def test_local_media_metadata_enrichment_and_refresh(tmp_path: Path) -> None:
    calls: list[str] = []

    async def fetcher(title: str, **kwargs: Any) -> MetadataFetchResult:
        del kwargs
        calls.append(title)
        return MetadataFetchResult(
            status="OK",
            message="来自 测试节点",
            intro="❁ 片　　名:　测试影片\n❁ 简　　介:　人工智能生成的剧情简介",
            poster_url="https://img.example/poster.jpg",
            links={
                "douban": "https://movie.douban.com/subject/1234567/",
                "imdb": "https://www.imdb.com/title/tt1234567/",
                "tmdb": "",
            },
            node_id="mypt",
            node_name="测试节点",
        )

    service, _factory, site_id, _calls = _setup(tmp_path, metadata_fetcher=fetcher)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    source_id = detail["items"][0]["source_id"]
    source = service.get_source_detail(source_id)
    fields = source["draft"]["fields"]
    assert "人工智能生成的剧情简介" in fields["description"]
    assert fields["douban"] == "https://movie.douban.com/subject/1234567/"
    assert fields["imdb"] == "https://www.imdb.com/title/tt1234567/"
    assert fields["poster"] == "https://img.example/poster.jpg"
    assert fields["metadata"]["status"] == "OK"
    assert fields["metadata"]["node_id"] == "mypt"
    assert calls

    refreshed = asyncio.run(service.refresh_source_metadata(source_id, expected_revision=1))
    assert refreshed["ok"] is True
    assert refreshed["revision"] == 2
    assert len(calls) == 2


def test_precheck_dupe_and_transfer_forbidden_block_publish(tmp_path: Path) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        path = request.url.path
        if host == "source.example" and path.endswith("/details.php"):
            return httpx2.Response(
                200, text='<html><body><td id="kdescr">本资源禁止转载，请勿转载</td></body></html>'
            )
        if host == "site.example" and path.endswith("/torrents.php"):
            table = (
                '<html><body><table class="torrents"><tr>'
                "<td><table><tr><td>"
                '<a href="details.php?id=88" title="测试影片 (2024) 2160p">x</a>'
                "</td></tr></table></td>"
                "<td>100.00<br>GB</td></tr></table></body></html>"
            )
            return httpx2.Response(200, text=table)
        return _precheck_handler(request)

    service, factory, site_id, _calls = _setup(
        tmp_path, precheck_transport=httpx2.MockTransport(handler)
    )
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    source_site_id = new_uuid()
    now = utc_now()
    with factory() as session:
        session.add(
            Site(
                id=source_site_id,
                name="来源PT",
                type="HDHOME",
                base_url="https://source.example",
                credential_kind="COOKIE",
                secret_id="secret-src",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        source = session.get(PublishSource, item["source_id"])
        assert source is not None
        source.source_kind = "SEEDING_TORRENT"
        source.source_site_id = source_site_id
        source.source_torrent_id = "42"
        source.total_size = 100 * 1024**3
        session.commit()
    detail = asyncio.run(service.rerun_precheck(item["source_id"]))
    prechecks = {entry["kind"]: entry for entry in detail["items"][0]["prechecks"]}
    assert prechecks["ORIGIN_RETURN"]["status"] == "PASS"
    assert prechecks["DUPE"]["status"] == "BLOCK"
    assert prechecks["DUPE"]["code"] == "DUPE_SAME_CONTENT"
    assert "details.php?id=88" in prechecks["DUPE"]["message"]
    assert prechecks["NO_TRANSFER"]["status"] == "BLOCK"
    assert prechecks["NO_TRANSFER"]["code"] == "NO_TRANSFER_FORBIDDEN"
    try:
        service.review_items(
            item_ids=[item["id"]],
            decision=PublishReviewDecision.APPROVE,
            skip_dupe=True,
        )
        raise AssertionError("禁转拦截不应允许通过（即使跳过 Dupe）")
    except Exception as exc:
        assert getattr(exc, "code", "") == "PUBLISH_PRECONDITION_FAILED"


def test_publish_uploads_screenshots_to_image_host(tmp_path: Path) -> None:
    upload_calls: list[str] = []

    def upload_handler(request: httpx2.Request) -> httpx2.Response:
        upload_calls.append(str(request.url))
        return httpx2.Response(
            200, json={"data": {"links": {"url": "https://img.example/shot1.jpg"}}}
        )

    service, factory, site_id, calls = _setup(
        tmp_path,
        image_host_provider="generic_http",
        image_host_transport=httpx2.MockTransport(upload_handler),
    )
    service.update_settings(
        {
            "image_host": {
                "provider": "generic_http",
                "endpoint": "https://img.example/upload",
                "field_name": "file",
                "block_publish_on_failure": True,
            },
            "seeding": {"auto_seed": False, "default_downloader_id": None},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    asyncio.run(service.process_pending())
    after = service.get_task(task_id)
    assert after["items"][0]["status"] == PublishItemStatus.SUBMITTED.value
    assert len(upload_calls) == 1
    assert len(calls) == 1
    assert "[img]https://img.example/shot1.jpg[/img]" in calls[0]["description"]
    with factory() as session:
        asset = session.query(PublishAsset).first()
        assert asset is not None
        assert asset.upload_url == "https://img.example/shot1.jpg"
        assert asset.upload_provider == "generic_http"
        journal = list(session.query(PublishJournal).all())
        assert not any("cookie" in (row.response_summary or "") for row in journal)


def test_publish_blocks_when_image_host_fails(tmp_path: Path) -> None:
    def fail_handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(500, text="image host down")

    service, _factory, site_id, calls = _setup(
        tmp_path,
        image_host_provider="generic_http",
        image_host_transport=httpx2.MockTransport(fail_handler),
    )
    service.update_settings(
        {
            "image_host": {
                "provider": "generic_http",
                "endpoint": "https://img.example/upload",
                "max_retries": 0,
                "block_publish_on_failure": True,
            },
            "seeding": {"auto_seed": False, "default_downloader_id": None},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    asyncio.run(service.process_pending())
    after = service.get_task(task_id)
    failed = after["items"][0]
    assert failed["status"] == PublishItemStatus.FAILED.value
    assert failed["reason_code"] == "PUBLISH_IMAGE_HOST_FAILED"
    assert calls == []


# ---------------------------------------------------------------------------
# P1 验收补充：一种多站部分成功、未知结果回查、同 hash 追加 tracker、截图重取
# ---------------------------------------------------------------------------


def test_one_seed_multi_site_partial_success_independent(tmp_path: Path) -> None:
    calls: list[str] = []

    class BehaviorClient:
        def __init__(self, base_url: str) -> None:
            self._base_url = base_url

        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            calls.append(self._base_url)
            if "one.example" in self._base_url:
                return SubmitOutcome(
                    remote_url="https://one.example/details.php?id=1",
                    remote_torrent_id="1",
                )
            if "two.example" in self._base_url:
                raise PublishSiteError("PUBLISH_SITE_DUPLICATE", "目标站已存在相同种子")
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT",
                "站点返回 HTTP 502，提交结果未知",
                unknown_result=True,
            )

    service, factory, _site_id, _calls = _setup(
        tmp_path,
        publisher_factory=lambda *, base_url, cookie, timeout: BehaviorClient(base_url),
    )
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    now = utc_now()
    target_ids: list[str] = []
    with factory() as session:
        for slug, name in (("one", "站点一"), ("two", "站点二"), ("three", "站点三")):
            site_id = new_uuid()
            target_ids.append(site_id)
            session.add(
                Site(
                    id=site_id,
                    name=name,
                    type="HDTIME",
                    base_url=f"https://{slug}.example",
                    credential_kind="COOKIE",
                    secret_id="secret-1",
                    capabilities={},
                    connection_status="OK",
                    enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                SitePublishSetting(
                    site_id=site_id,
                    site_code="HDTIME",
                    profile_name="HDTime",
                    enabled=True,
                    updated_at=now,
                )
            )
        session.commit()
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=tuple(target_ids),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    items = service.get_task(task_id)["items"]
    assert len(items) == 3
    for item in items:
        service.review_items(
            item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
        )
    asyncio.run(service.process_pending())
    refreshed = service.get_task(task_id)
    by_site = {item["target_site_name"]: item for item in refreshed["items"]}
    assert by_site["站点一"]["status"] == PublishItemStatus.SUBMITTED.value
    assert "one.example/details.php?id=1" in by_site["站点一"]["remote_url"]
    assert by_site["站点二"]["status"] == PublishItemStatus.FAILED.value
    assert by_site["站点二"]["reason_code"] == "PUBLISH_SITE_DUPLICATE"
    assert by_site["站点三"]["status"] == PublishItemStatus.NEEDS_MANUAL.value
    assert by_site["站点三"]["reason_code"] == "PUBLISH_SITE_UNKNOWN_RESULT"
    assert len(calls) == 3
    queue = service.task_queue(task_id)
    assert queue["counts"]["success"] == 1
    assert queue["counts"]["existing"] == 1
    assert queue["counts"]["needs_manual"] == 1
    records = {record["target_site_name"]: record for record in queue["records"]}
    assert records["站点三"]["can_reconcile"] is True
    assert records["站点三"]["can_retry"] is False
    assert records["站点一"]["can_re_add_seed"] is False


def test_unknown_result_only_reconciles_and_never_retries_upload(tmp_path: Path) -> None:
    calls: list[str] = []

    class UnknownClient:
        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            calls.append("submit")
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT", "站点超时，提交结果未知", unknown_result=True
            )

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/torrents.php"):
            table = (
                '<html><body><table class="torrents"><tr>'
                "<td><table><tr><td>"
                '<a href="details.php?id=88" title="测试影片 (2024) 2160p">x</a>'
                "</td></tr></table></td>"
                "<td>1.00<br>KB</td></tr></table></body></html>"
            )
            return httpx2.Response(200, text=table)
        return _precheck_handler(request)

    service, factory, site_id, _ = _setup(
        tmp_path,
        publisher_factory=lambda **_: UnknownClient(),
        precheck_transport=httpx2.MockTransport(handler),
    )
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "prechecks": {"dupe_enabled": False},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    asyncio.run(service.process_pending())
    after = service.get_task(task_id)["items"][0]
    assert after["status"] == PublishItemStatus.NEEDS_MANUAL.value
    assert after["reason_code"] == "PUBLISH_SITE_UNKNOWN_RESULT"
    assert len(calls) == 1
    with pytest.raises(Exception) as caught:
        service.retry_item(item["id"])
    assert getattr(caught.value, "code", "") == "PUBLISH_SITE_UNKNOWN_RESULT"
    assert len(calls) == 1

    result = asyncio.run(service.reconcile_item(item["id"]))
    assert result["result"] == "SUBMITTED"
    assert "details.php?id=88" in result["remote_url"]
    assert len(calls) == 1  # 回查只读，不重复上传
    reconciled = service.get_task(task_id)["items"][0]
    assert reconciled["status"] == PublishItemStatus.SUBMITTED.value
    assert "details.php?id=88" in reconciled["remote_url"]
    with factory() as session:
        journals = list(session.query(PublishJournal).all())
        assert any(row.action == "VERIFY_RESULT" and row.result == "OK" for row in journals)


def test_unknown_result_reconcile_not_found_keeps_manual(tmp_path: Path) -> None:
    class UnknownClient:
        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT", "站点超时，提交结果未知", unknown_result=True
            )

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/torrents.php"):
            return httpx2.Response(
                200,
                text=(
                    '<html><body><table class="torrents"><tr><td>暂无</td></tr>'
                    "</table></body></html>"
                ),
            )
        return _precheck_handler(request)

    service, _factory, site_id, _ = _setup(
        tmp_path,
        publisher_factory=lambda **_: UnknownClient(),
        precheck_transport=httpx2.MockTransport(handler),
    )
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "prechecks": {"dupe_enabled": False},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    asyncio.run(service.process_pending())
    result = asyncio.run(service.reconcile_item(item["id"]))
    assert result["result"] == "NOT_FOUND"
    after = service.get_task(task_id)["items"][0]
    assert after["status"] == PublishItemStatus.NEEDS_MANUAL.value
    assert after["reason_code"] == "PUBLISH_SITE_UNKNOWN_RESULT"


def test_stale_item_revision_cannot_publish(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    with factory() as session:
        draft = session.get(PublishDraft, item["source_id"])
        assert draft is not None
        draft.revision += 1
        draft.fields = {**draft.fields, "title": "新标题"}
        session.commit()
    with pytest.raises(Exception) as caught:
        service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    assert getattr(caught.value, "code", "") == "PUBLISH_VERSION_CONFLICT"


def test_local_media_missing_path_reports_stable_code(tmp_path: Path) -> None:
    service, _factory, site_id, _ = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(tmp_path / "missing-dir"),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    detail = service.get_task(task_id)
    assert detail["items"][0]["status"] == PublishItemStatus.NEEDS_FIX.value
    assert detail["items"][0]["reason_code"] == "PUBLISH_LOCAL_PATH_NOT_FOUND"


def test_regenerate_screenshots_bumps_revision_and_replaces_assets(tmp_path: Path) -> None:
    service, _factory, site_id, _ = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    source_id = item["source_id"]
    before = service.get_source_detail(source_id)
    old_rev = before["draft"]["revision"]
    old_ids = [shot["id"] for shot in before["draft"]["screenshots"]]
    assert old_ids
    refreshed = asyncio.run(service.regenerate_screenshots(source_id, expected_revision=old_rev))
    assert refreshed["draft"]["revision"] == old_rev + 1
    new_ids = [shot["id"] for shot in refreshed["draft"]["screenshots"]]
    assert new_ids and not set(new_ids) & set(old_ids)
    assert refreshed["draft"]["fields"]["selected_screenshot_ids"] == new_ids
    assert refreshed["items"][0]["source_revision"] == old_rev + 1
    assert refreshed["items"][0]["prechecks"]
    with pytest.raises(Exception) as caught:
        asyncio.run(service.regenerate_screenshots(source_id, expected_revision=old_rev))
    assert getattr(caught.value, "code", "") == "PUBLISH_VERSION_CONFLICT"


def test_default_seed_appends_tracker_when_same_hash_exists(tmp_path: Path) -> None:
    service, _factory, _site_id, _ = _setup(tmp_path)
    movie_dir = _movie_dir(tmp_path)
    built = build_torrent(movie_dir, ["Test.Movie.2024.2160p.mkv"], fmt="v1")
    expected_hash = summarize_torrent(built.torrent_bytes).infohash_v1

    class FakeAdapter:
        def __init__(self) -> None:
            self.trackers: list[tuple[str, tuple[str, ...]]] = []
            self.started: list[str] = []
            self.added: list[object] = []

        async def get_torrents(self, hashes: tuple[str, ...]) -> tuple[Any, ...]:
            assert hashes == (expected_hash,)
            return (type("State", (), {"save_path": "/remote/downloads/movie"})(),)

        async def add_trackers(self, torrent_hash: str, urls: tuple[str, ...]) -> None:
            self.trackers.append((torrent_hash, urls))

        async def start_torrent(self, torrent_hash: str) -> None:
            self.started.append(torrent_hash)

        async def add_torrent(self, request: object) -> Any:
            self.added.append(request)
            raise AssertionError("同 hash 已存在时不应再次加种")

    adapter = FakeAdapter()

    class FakeBinding:
        def __init__(self) -> None:
            self.adapter = adapter

        def container_path(self, remote_path: str) -> Path:
            return Path("/local") / Path(remote_path).name

        def remote_save_path(self, container_path: Path) -> str:
            return f"/remote/{container_path.name}"

    class FakeDownloaderService:
        def get(self, downloader_id: str) -> Any:
            assert downloader_id == "dl-1"
            return type("View", (), {"type": "qbittorrent"})()

        def qbittorrent_write_binding(self, downloader_id: str) -> FakeBinding:
            assert downloader_id == "dl-1"
            return FakeBinding()

    service._downloader_service = FakeDownloaderService()
    seed_hash, seed_path, mode = asyncio.run(
        service._default_seed(
            built.torrent_bytes,
            str(movie_dir),
            "dl-1",
            tracker_url="https://target.example/announce.php",
        )
    )
    assert seed_hash == expected_hash
    assert mode == "ADD_TRACKERS"
    assert seed_path == "/local/movie"
    assert adapter.trackers == [(expected_hash, ("https://target.example/announce.php",))]
    assert adapter.started == [expected_hash]
    assert adapter.added == []


# ---------------------------------------------------------------------------
# P2：一站多种（N 个已发布种子 → C 站）验收
# ---------------------------------------------------------------------------


def _add_publish_site(
    factory: sessionmaker[Session], site_id: str, name: str, base_url: str
) -> None:
    now = utc_now()
    with factory() as session:
        session.add(
            Site(
                id=site_id,
                name=name,
                type="HDTIME",
                base_url=base_url,
                credential_kind="COOKIE",
                secret_id="secret-1",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            SitePublishSetting(
                site_id=site_id,
                site_code="HDTIME",
                profile_name="HDTime",
                enabled=True,
                updated_at=now,
            )
        )
        session.commit()


def _named_movie_dir(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    root.mkdir()
    (root / f"{name}.2024.2160p.mkv").write_bytes(b"x" * 4096)
    return root


def _seed_published_source(
    tmp_path: Path,
    factory: sessionmaker[Session],
    source_site_id: str,
    movie_dir: Path,
    *,
    title: str,
    also_published_to: str | None = None,
) -> dict[str, Any]:
    built = build_torrent(movie_dir, [path.name for path in movie_dir.iterdir()], fmt="v1")
    summary = summarize_torrent(built.torrent_bytes)
    infohash = str(summary.infohash_v1 or summary.infohash_v2)
    published_dir = tmp_path / "data" / "published"
    published_dir.mkdir(parents=True, exist_ok=True)
    torrent_path = published_dir / f"{infohash}.torrent"
    torrent_path.write_bytes(built.torrent_bytes)
    asset_path = published_dir / f"{infohash}.jpg"
    asset_path.write_bytes(b"\xff\xd8" + b"0" * 64)
    now = utc_now()
    task_id = new_uuid()
    source_id = new_uuid()
    item_id = new_uuid()
    asset_id = new_uuid()
    manifest = [{"path": path, "length": length} for path, length in summary.files]
    with factory() as session:
        session.add(
            PublishTask(
                id=task_id,
                type=PublishTaskType.ONE_SEED_MULTI_SITE.value,
                title=title,
                status="COMPLETED",
                options={},
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            PublishSource(
                id=source_id,
                task_id=task_id,
                ordinal=1,
                source_kind=PublishSourceKind.PUBLISHED_SEED.value,
                source_site_id=source_site_id,
                source_infohash=infohash,
                working_infohash=infohash,
                name=title,
                total_size=sum(length for _, length in summary.files),
                file_manifest=manifest,
                local_root=str(movie_dir),
                local_evidence={"from_publish_item": item_id},
                data_state="READY",
                source_flags={},
                site_params={},
                torrent_artifact_path=str(torrent_path),
                torrent_build_state="READY",
                torrent_build_progress={},
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            PublishItem(
                id=item_id,
                task_id=task_id,
                source_id=source_id,
                target_site_id=source_site_id,
                target_site_code="HDTIME",
                status=PublishItemStatus.SUBMITTED.value,
                idempotency_key=new_uuid(),
                version=1,
                source_revision=1,
                override_fields={},
                derived_snapshot={},
                seed_hash=infohash,
                seed_path=str(movie_dir),
                published_torrent_path=str(torrent_path),
                submitted_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        if also_published_to:
            session.add(
                PublishItem(
                    id=new_uuid(),
                    task_id=task_id,
                    source_id=source_id,
                    target_site_id=also_published_to,
                    target_site_code="HDTIME",
                    status=PublishItemStatus.SUBMITTED.value,
                    idempotency_key=new_uuid(),
                    version=1,
                    source_revision=1,
                    override_fields={},
                    derived_snapshot={},
                    seed_hash=infohash,
                    published_torrent_path=str(torrent_path),
                    submitted_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        session.add(
            PublishDraft(
                source_id=source_id,
                revision=1,
                fields={
                    "title": title,
                    "subtitle": "复用副标题",
                    "description": "复用简介正文",
                    "category": "movie",
                    "resolution": "2160p",
                    "medium": "Blu-ray",
                    "video_codec": "HEVC",
                    "audio_codec": "TrueHD",
                    "selected_screenshot_ids": [asset_id],
                },
                ai_changes={},
                updated_by="publish",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            PublishAsset(
                id=asset_id,
                source_id=source_id,
                kind="SCREENSHOT",
                ordinal=1,
                file_path=str(asset_path),
                width=1920,
                height=1080,
                bytes=asset_path.stat().st_size,
                sha256="0" * 64,
                selected=True,
                origin="EXTRACTED",
                status="READY",
                created_at=now,
            )
        )
        session.commit()
    return {
        "infohash": infohash,
        "name": title,
        "source_id": source_id,
        "item_id": item_id,
        "asset_id": asset_id,
        "published_torrent_path": str(torrent_path),
    }


def test_published_source_candidates_group_sites(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    _add_publish_site(factory, new_uuid(), "C站", "https://c.example")
    prior = _seed_published_source(
        tmp_path, factory, site_id, _named_movie_dir(tmp_path, "seed-a"), title="Seed A"
    )
    candidates = service.source_candidates("published")
    match = next((item for item in candidates if item["infohash"] == prior["infohash"]), None)
    assert match is not None
    assert match["kind"] == "PUBLISHED_SEED"
    assert match["name"] == "Seed A"
    assert site_id in match["published_sites"]
    assert match["local_ready"] is True


def test_many_to_one_skips_existing_target_and_reuses_assets(tmp_path: Path) -> None:
    analyzer_holder: dict[str, bool] = {"ran": False}
    service, factory, site_id, _ = _setup(tmp_path, analyzer_holder=analyzer_holder)
    c_site_id = new_uuid()
    _add_publish_site(factory, c_site_id, "C站", "https://c.example")
    skipped = _seed_published_source(
        tmp_path,
        factory,
        site_id,
        _named_movie_dir(tmp_path, "seed-skip"),
        title="Seed Skip",
        also_published_to=c_site_id,
    )
    reused = _seed_published_source(
        tmp_path, factory, site_id, _named_movie_dir(tmp_path, "seed-reuse"), title="Seed Reuse"
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.MULTI_SEED_ONE_SITE,
            target_site_ids=(c_site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.PUBLISHED_SEED,
                    infohash=skipped["infohash"],
                    name=skipped["name"],
                ),
                SourceInput(
                    kind=PublishSourceKind.PUBLISHED_SEED,
                    infohash=reused["infohash"],
                    name=reused["name"],
                ),
            ),
        )
    )
    task = service.get_task(task_id)
    assert task["title"] == "1 个来源种子"
    assert len(task["items"]) == 1
    source_id = task["items"][0]["source_id"]
    with factory() as session:
        source = session.get(PublishSource, source_id)
        assert source is not None
        assert source.site_params["reuse_from_source_id"] == reused["source_id"]
        assert source.site_params["previous_publish_item_id"] == reused["item_id"]

    assert asyncio.run(service.process_pending()) >= 1
    assert analyzer_holder["ran"] is False
    detail = service.get_source_detail(source_id)
    assert detail["draft"]["fields"]["title"] == "Seed Reuse"
    assert detail["draft"]["fields"]["description"] == "复用简介正文"
    assert detail["draft"]["revision"] == 1
    assert len(detail["draft"]["screenshots"]) == 1
    assert detail["draft"]["screenshots"][0]["id"] != reused["asset_id"]
    with factory() as session:
        asset = session.query(PublishAsset).filter_by(source_id=source_id).one()
        assert asset.origin == "REUSED"
        assert asset.file_path.endswith(".jpg")
    assert detail["items"][0]["status"] == PublishItemStatus.PENDING_REVIEW.value
    assert detail["items"][0]["prechecks"]


def test_many_to_one_ten_seeds_partial_success(tmp_path: Path) -> None:
    calls: list[str] = []

    class CStationClient:
        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            title = str(kwargs.get("title") or "")
            calls.append(title)
            if "Seed 08" in title:
                raise PublishSiteError("PUBLISH_SITE_REJECTED", "站点拒绝该种子")
            return SubmitOutcome(
                remote_url="https://c.example/details.php?id=1", remote_torrent_id="1"
            )

    service, factory, site_id, _ = _setup(tmp_path, publisher_factory=lambda **_: CStationClient())
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    c_site_id = new_uuid()
    _add_publish_site(factory, c_site_id, "C站", "https://c.example")
    seeds = []
    for ordinal in range(1, 11):
        seeds.append(
            _seed_published_source(
                tmp_path,
                factory,
                site_id,
                _named_movie_dir(tmp_path, f"seed-{ordinal:02d}"),
                title=f"Seed {ordinal:02d}",
                also_published_to=c_site_id if ordinal == 10 else None,
            )
        )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.MULTI_SEED_ONE_SITE,
            target_site_ids=(c_site_id,),
            sources=tuple(
                SourceInput(
                    kind=PublishSourceKind.PUBLISHED_SEED,
                    infohash=seed["infohash"],
                    name=seed["name"],
                )
                for seed in seeds
            ),
        )
    )
    processed = 0
    for _ in range(10):
        batch = asyncio.run(service.process_pending())
        processed += batch
        if batch == 0:
            break
    assert processed >= 9
    task = service.get_task(task_id)
    assert len(task["items"]) == 9
    for item in task["items"]:
        service.review_items(
            item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
        )
    processed = 0
    for _ in range(10):
        batch = asyncio.run(service.process_pending())
        processed += batch
        if batch == 0:
            break
    assert processed >= 9
    refreshed = service.get_task(task_id)
    by_title = {item["target_site_name"]: item for item in refreshed["items"]}
    assert len(by_title) == 1
    statuses = [item["status"] for item in refreshed["items"]]
    assert statuses.count(PublishItemStatus.SUBMITTED.value) == 8
    assert statuses.count(PublishItemStatus.FAILED.value) == 1
    assert len(calls) == 9
    queue = service.task_queue(task_id)
    assert queue["counts"]["success"] == 8
    assert queue["counts"]["failed"] == 1


# ---------------------------------------------------------------------------
# P2：B 路自制制种控制与确认门禁
# ---------------------------------------------------------------------------


def _create_local_media_task(
    service: PublishService, tmp_path: Path, site_id: str
) -> tuple[str, dict[str, Any]]:
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    return task_id, service.get_task(task_id)["items"][0]


def test_review_blocked_while_torrent_build_not_ready(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    task_id, item = _create_local_media_task(service, tmp_path, site_id)
    with factory() as session:
        source = session.get(PublishSource, item["source_id"])
        assert source is not None
        source.torrent_build_state = "BUILDING"
        source.torrent_build_progress = {"percent": 42, "eta_seconds": 30}
        session.commit()
    with pytest.raises(Exception) as caught:
        service.review_items(
            item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
        )
    assert getattr(caught.value, "code", "") == "PUBLISH_TORRENT_BUILD_NOT_READY"
    detail = service.get_source_detail(item["source_id"])
    assert detail["source"]["torrent_build_progress"]["eta_seconds"] == 30
    assert task_id


def test_pause_resume_and_cancel_build(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False}})
    _task_id, item = _create_local_media_task(service, tmp_path, site_id)
    source_id = item["source_id"]

    with factory() as session:
        source = session.get(PublishSource, source_id)
        assert source is not None
        source.torrent_build_state = "BUILDING"
        session.commit()
    paused = service.pause_build(source_id)
    assert paused["source"]["torrent_build_state"] == "PAUSED"
    assert "paused_at" in paused["source"]["torrent_build_progress"]

    resumed = service.resume_build(source_id)
    assert resumed["source"]["torrent_build_state"] == "QUEUED"
    assert resumed["source"]["data_state"] == "PENDING"
    assert resumed["items"][0]["status"] == PublishItemStatus.ANALYZING.value

    with factory() as session:
        source = session.get(PublishSource, source_id)
        assert source is not None
        source.torrent_build_state = "BUILDING"
        session.commit()
    canceled = service.cancel_build(source_id)
    assert canceled["source"]["torrent_build_state"] == "CANCELED"
    assert canceled["source"]["error_code"] == "PUBLISH_TORRENT_BUILD_CANCELED"
    assert canceled["items"][0]["status"] == PublishItemStatus.FAILED.value


def test_custom_site_dispatch_uses_dedicated_adapter(tmp_path: Path) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/api/torrent/createOredit":
            return httpx2.Response(200, json={"data": {"id": 777}})
        return httpx2.Response(404, text="not found")

    service, factory, _site_id, _calls = _setup(
        tmp_path, publisher_transport=httpx2.MockTransport(handler)
    )
    service.update_settings({"seeding": {"auto_seed": False}})
    mteam_site_id = new_uuid()
    now = utc_now()
    with factory() as session:
        session.add(
            Site(
                id=mteam_site_id,
                name="M-Team",
                type="MTEAM",
                base_url="https://mteam.example",
                credential_kind="COOKIE",
                secret_id="secret-1",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            SitePublishSetting(
                site_id=mteam_site_id,
                site_code="MTEAM",
                profile_name="M-Team",
                enabled=True,
                updated_at=now,
            )
        )
        session.commit()
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(mteam_site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
    )
    assert asyncio.run(service.process_pending()) >= 1
    refreshed = service.get_task(task_id)["items"][0]
    assert refreshed["status"] == PublishItemStatus.SUBMITTED.value
    detail = service.get_source_detail(item["source_id"])
    assert detail["items"][0]["remote_torrent_id"] == "777"
    assert any(request.url.path == "/api/torrent/createOredit" for request in seen)


def test_catalog_marks_unconfigured_site_unsupported(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    now = utc_now()
    unsupported_id = new_uuid()
    with factory() as session:
        session.add(
            Site(
                id=unsupported_id,
                name="PTTime测试",
                type="PTTIME",
                base_url="https://pttime.example",
                credential_kind="COOKIE",
                secret_id="secret-2",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    catalog = service.catalog()
    items = {item["site_id"]: item for item in catalog["items"]}
    assert items[site_id]["adapter_ready"] is True
    assert items[site_id]["live_verified"] is False
    assert items[unsupported_id]["adapter_ready"] is False
    added = next(item for item in catalog["catalog"] if item["code"] == "PTTIME")
    assert added["adapter_ready"] is False
    disabled_id = new_uuid()
    with factory() as session:
        session.add(
            Site(
                id=disabled_id,
                name="停用站点",
                type="HDTIME",
                base_url="https://disabled.example",
                credential_kind="COOKIE",
                secret_id="secret-3",
                capabilities={},
                connection_status="OK",
                enabled=False,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    items = {item["site_id"]: item for item in service.catalog()["items"]}
    assert items[disabled_id]["enabled"] is False
    assert items[site_id]["enabled"] is True
    with pytest.raises(Exception) as caught:
        service.create_task(
            CreateTaskInput(
                type=PublishTaskType.ONE_SEED_MULTI_SITE,
                target_site_ids=(unsupported_id,),
                sources=(
                    SourceInput(
                        kind=PublishSourceKind.SEEDING_TORRENT,
                        infohash="a" * 40,
                        name="unsupported",
                    ),
                ),
            )
        )
    assert getattr(caught.value, "code", "") == "PUBLISH_SITE_UNSUPPORTED"
    with pytest.raises(Exception) as caught:
        service.create_task(
            CreateTaskInput(
                type=PublishTaskType.ONE_SEED_MULTI_SITE,
                target_site_ids=(disabled_id,),
                sources=(
                    SourceInput(
                        kind=PublishSourceKind.SEEDING_TORRENT,
                        infohash="a" * 40,
                        name="disabled",
                    ),
                ),
            )
        )
    assert getattr(caught.value, "code", "") == "PUBLISH_INVALID_INPUT"


def test_publish_storage_root_uses_config_and_migrates_legacy(tmp_path: Path) -> None:
    _service, factory, site_id, _ = _setup(tmp_path)
    config_root = tmp_path / "config"
    legacy_shot = (
        tmp_path / "data" / "publish" / "legacy-task" / "legacy-source" / "screenshots" / "a.jpg"
    )
    legacy_shot.parent.mkdir(parents=True)
    legacy_shot.write_bytes(b"legacy")

    service = PublishService(
        factory,
        cast(SecretStore, FakeSecrets()),
        data_root=tmp_path / "data",
        config_root=config_root,
        local_media_roots=(tmp_path,),
    )
    migrated_shot = (
        config_root / "publish" / "legacy-task" / "legacy-source" / "screenshots" / "a.jpg"
    )
    assert migrated_shot.is_file()
    assert migrated_shot.read_bytes() == b"legacy"
    assert not legacy_shot.exists()
    assert not (tmp_path / "data" / "publish" / "legacy-task").exists()

    # 迁移后新建任务也落在 config/publish 下，数据库相对路径按 config 根解析。
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    source_id = service.get_task(task_id)["items"][0]["source_id"]
    expected_dir = config_root / "publish" / task_id / source_id
    assert expected_dir.is_dir()
    assert not (tmp_path / "data" / "publish" / task_id).exists()
    assert service._resolve_rel(f"publish/{task_id}/{source_id}") == expected_dir

    # 兼容读取：迁移窗口内仍留在旧 data_root/publish 的文件也能被解析到。
    late_legacy = tmp_path / "data" / "publish" / "late-task" / "late-source" / "shot.jpg"
    late_legacy.parent.mkdir(parents=True)
    late_legacy.write_bytes(b"late")
    assert service._resolve_rel("publish/late-task/late-source/shot.jpg") == late_legacy


def test_cleanup_expired_artifacts_removes_old_screenshots(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    service.update_settings(
        {
            "screenshots": {"asset_retention_days": 1},
            "retention": {"record_days": 60, "journal_days": 60},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    source_id = service.get_task(task_id)["items"][0]["source_id"]
    shot = next((service._publish_root / task_id / source_id / "screenshots").glob("*.jpg"))
    now = utc_now()
    old = now - timedelta(days=5)
    with factory() as session:
        task = session.get(PublishTask, task_id)
        assert task is not None
        task.status = "COMPLETED"
        task.finished_at = old
        task.updated_at = old
        session.commit()

    stats = service.cleanup_expired_artifacts(now=now)
    assert stats["assets_deleted"] == 1
    assert stats["files_deleted"] == 1
    assert stats["tasks_deleted"] == 0
    assert not shot.exists()
    with factory() as session:
        assert session.query(PublishAsset).filter_by(source_id=source_id).count() == 0
        assert session.get(PublishTask, task_id) is not None


def test_cleanup_expired_artifacts_removes_records_journals_and_orphans(tmp_path: Path) -> None:
    service, factory, site_id, _ = _setup(tmp_path)
    service.update_settings(
        {
            "screenshots": {"asset_retention_days": 60},
            "retention": {"record_days": 1, "journal_days": 1},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    item_id = service.get_task(task_id)["items"][0]["id"]
    now = utc_now()
    old = now - timedelta(days=5)
    journal_id = new_uuid()
    with factory() as session:
        task = session.get(PublishTask, task_id)
        assert task is not None
        task.status = "FAILED"
        task.finished_at = old
        task.updated_at = old
        session.add(
            PublishJournal(
                id=journal_id,
                item_id=item_id,
                action="SUBMIT",
                attempt=1,
                intent_at=old,
                result="OK",
                request_summary="",
                response_summary="",
                created_at=old,
            )
        )
        session.commit()
    task_dir = service._publish_root / task_id
    assert task_dir.is_dir()
    orphan = service._publish_root / "orphan-task"
    (orphan / "nested").mkdir(parents=True)
    (orphan / "nested" / "file.txt").write_text("orphan", encoding="utf-8")
    old_ts = (now - timedelta(days=2)).timestamp()
    os.utime(orphan, (old_ts, old_ts))

    stats = service.cleanup_expired_artifacts(now=now)
    assert stats["tasks_deleted"] == 1
    assert stats["journals_deleted"] >= 1
    assert stats["orphan_dirs_deleted"] >= 2
    assert not task_dir.exists()
    assert not orphan.exists()
    with factory() as session:
        assert session.get(PublishTask, task_id) is None
        assert session.get(PublishJournal, journal_id) is None


def test_write_checkpoint_atomic_handles_concurrent_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "build-checkpoint.json"
    barrier = threading.Barrier(2)
    original_replace = Path.replace

    def synchronized_replace(self: Path, dst: Path) -> Path:
        if self.name.endswith(".tmp"):
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait(timeout=5)
        return original_replace(self, dst)

    monkeypatch.setattr(Path, "replace", synchronized_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda index: _write_checkpoint_atomic(target, {"index": index}), range(2)))
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["index"] in {0, 1}
    assert list(tmp_path.glob("*.tmp")) == []


def test_pick_default_seed_downloader_prefers_qb_then_enabled_then_random(
    tmp_path: Path,
) -> None:
    service, factory, _site_id, _calls = _setup(tmp_path)
    now = utc_now()
    earlier = now - timedelta(days=2)
    with factory() as session:
        session.add_all(
            [
                Downloader(
                    id="dl-tr-early",
                    name="tr-early",
                    type="TRANSMISSION",
                    base_url="http://tr1.example",
                    secret_id=None,
                    monitor_rules={},
                    path_mappings=[],
                    capabilities={},
                    connection_status="OK",
                    enabled=True,
                    version=1,
                    created_at=earlier,
                    updated_at=earlier,
                ),
                Downloader(
                    id="dl-qb-off",
                    name="qb-off",
                    type="QBITTORRENT",
                    base_url="http://qb2.example",
                    secret_id=None,
                    monitor_rules={},
                    path_mappings=[],
                    capabilities={},
                    connection_status="OK",
                    enabled=False,
                    version=1,
                    created_at=earlier - timedelta(days=1),
                    updated_at=earlier,
                ),
                Downloader(
                    id="dl-tr-late",
                    name="tr-late",
                    type="TRANSMISSION",
                    base_url="http://tr2.example",
                    secret_id=None,
                    monitor_rules={},
                    path_mappings=[],
                    capabilities={},
                    connection_status="OK",
                    enabled=True,
                    version=1,
                    created_at=now - timedelta(days=1),
                    updated_at=now,
                ),
            ]
        )
        session.commit()
    with factory() as session:
        assert service._pick_default_seed_downloader(session) == "dl-1"
        assert service._pick_default_seed_downloader(session, "dl-qb-off") == "dl-1"
        assert service._pick_default_seed_downloader(session, "dl-tr-early") == "dl-tr-early"
        qb = session.get(Downloader, "dl-1")
        assert qb is not None
        qb.enabled = False
        session.commit()
    with factory() as session:
        assert service._pick_default_seed_downloader(session) == "dl-tr-early"
        session.query(Downloader).update({"enabled": False})
        session.commit()
    with factory() as session:
        all_ids = {item.id for item in session.query(Downloader).all()}
        assert service._pick_default_seed_downloader(session) in all_ids


def _create_multi_site_task(
    service: PublishService,
    tmp_path: Path,
    target_site_ids: tuple[str, ...],
) -> str:
    return service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=target_site_ids,
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )


def test_queue_wave_schedule_respects_max_sites_and_interval(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "queue": {
                "wave_interval_minutes": 10,
                "max_sites_per_wave": 2,
                "site_concurrency": 1,
                "max_submit_retries": 0,
            },
        }
    )
    target_ids = [site_id]
    for index in range(4):
        new_id = new_uuid()
        _add_publish_site(factory, new_id, f"并发站{index + 2}", f"https://w{index}.example")
        target_ids.append(new_id)
    task_id = _create_multi_site_task(service, tmp_path, tuple(target_ids))
    asyncio.run(service.process_pending())
    items = service.get_task(task_id)["items"]
    assert len(items) == 5
    service.review_items(
        item_ids=[item["id"] for item in items],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    records = service.task_queue(task_id)["records"]
    slots = sorted({record["scheduled_at"] for record in records})
    assert len(slots) == 3
    counts = [sum(1 for record in records if record["scheduled_at"] == slot) for slot in slots]
    assert counts == [2, 2, 1]
    times = [datetime.fromisoformat(slot) for slot in slots]
    assert times[1] - times[0] == timedelta(minutes=10)
    assert times[2] - times[1] == timedelta(minutes=10)


def test_queue_site_concurrency_runs_sites_in_parallel(tmp_path: Path) -> None:
    class ConcurrentClient:
        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.02)
            self.active -= 1
            return SubmitOutcome(
                remote_url="https://site.example/details.php?id=1",
                remote_torrent_id="1",
            )

    client = ConcurrentClient()
    service, factory, site_id, _calls = _setup(
        tmp_path, publisher_factory=lambda *, base_url, cookie, timeout: client
    )
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "queue": {
                "wave_interval_minutes": 0,
                "max_sites_per_wave": 0,
                "site_concurrency": 2,
                "max_submit_retries": 0,
            },
        }
    )
    target_ids = [site_id]
    for index in range(3):
        new_id = new_uuid()
        _add_publish_site(factory, new_id, f"并行站{index + 2}", f"https://p{index}.example")
        target_ids.append(new_id)
    task_id = _create_multi_site_task(service, tmp_path, tuple(target_ids))
    asyncio.run(service.process_pending())
    items = service.get_task(task_id)["items"]
    service.review_items(
        item_ids=[item["id"] for item in items],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    asyncio.run(service.process_pending())
    assert client.peak == 2
    assert all(
        item["status"] == PublishItemStatus.SUBMITTED.value
        for item in service.get_task(task_id)["items"]
    )


def test_retry_reuses_failed_queue_entry_and_hides_legacy_duplicates(
    tmp_path: Path,
) -> None:
    class RejectClient:
        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            raise PublishSiteError("PUBLISH_SITE_REJECTED", "站点拒绝提交")

    service, factory, site_id, _ = _setup(tmp_path, publisher_factory=lambda **_: RejectClient())
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "prechecks": {"dupe_enabled": False, "transfer_check_enabled": False},
            "queue": {
                "wave_interval_minutes": 0,
                "max_sites_per_wave": 0,
                "site_concurrency": 1,
                "max_submit_retries": 0,
            },
        }
    )
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    asyncio.run(service.process_pending())
    failed = service.task_queue(task_id)
    assert failed["counts"]["failed"] == 1
    assert len(failed["records"]) == 1
    original_entry_id = failed["records"][0]["entry_id"]

    result = service.retry_item(item["id"])
    assert result["entry_id"] == original_entry_id
    waiting = service.task_queue(task_id)
    assert len(waiting["records"]) == 1
    assert waiting["records"][0]["entry_id"] == original_entry_id
    assert waiting["records"][0]["state"] == "WAITING"
    assert waiting["records"][0]["item_status"] == PublishItemStatus.APPROVED.value
    with factory() as session:
        assert session.query(PublishQueueEntry).filter_by(item_id=item["id"]).count() == 1

    asyncio.run(service.process_pending())
    failed_again = service.task_queue(task_id)
    assert len(failed_again["records"]) == 1
    assert failed_again["records"][0]["state"] == "FAILED"
    assert failed_again["records"][0]["attempts"] == 2

    with factory() as session:
        now = utc_now()
        session.add(
            PublishQueueEntry(
                id=new_uuid(),
                task_id=task_id,
                item_id=item["id"],
                priority=0,
                state="FAILED",
                scheduled_at=now,
                finished_at=now,
                attempts=1,
                created_at=now,
                updated_at=now + timedelta(seconds=1),
            )
        )
        session.commit()
    deduped = service.task_queue(task_id)
    assert len(deduped["records"]) == 1
    assert deduped["counts"]["failed"] == 1

    service.retry_item(item["id"])
    after_retry = service.task_queue(task_id)
    assert len(after_retry["records"]) == 1
    assert after_retry["records"][0]["state"] == "WAITING"
    assert after_retry["counts"]["queued"] == 1
    assert after_retry["counts"]["failed"] == 0


def test_queue_submit_failure_auto_retry_only_for_safe_failure(tmp_path: Path) -> None:
    calls: list[str] = []

    class FlakyClient:
        def __init__(self) -> None:
            self.failed_once = False

        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            del kwargs
            calls.append("submit")
            if not self.failed_once:
                self.failed_once = True
                raise PublishSiteError("PUBLISH_SITE_UNREACHABLE", "站点不可达")
            return SubmitOutcome(
                remote_url="https://site.example/details.php?id=9",
                remote_torrent_id="9",
            )

    flaky = FlakyClient()
    service, factory, site_id, _calls = _setup(
        tmp_path, publisher_factory=lambda *, base_url, cookie, timeout: flaky
    )
    service.update_settings(
        {
            "seeding": {"auto_seed": False, "default_downloader_id": None},
            "queue": {
                "wave_interval_minutes": 0,
                "max_sites_per_wave": 0,
                "site_concurrency": 1,
                "max_submit_retries": 1,
            },
        }
    )
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    asyncio.run(service.process_pending())
    assert len(calls) == 1
    queue = service.task_queue(task_id)
    record = queue["records"][0]
    assert record["state"] == "WAITING"
    assert record["retry_scheduled"] is True
    assert record["attempts"] == 1
    refreshed = service.get_task(task_id)["items"][0]
    assert refreshed["status"] == PublishItemStatus.APPROVED.value
    with factory() as session:
        entry = session.query(PublishQueueEntry).filter_by(item_id=item["id"]).one()
        entry.scheduled_at = utc_now() - timedelta(seconds=1)
        entry.next_retry_at = entry.scheduled_at
        session.commit()
    asyncio.run(service.process_pending())
    assert len(calls) == 2
    final_item = service.get_task(task_id)["items"][0]
    assert final_item["status"] == PublishItemStatus.SUBMITTED.value
    assert final_item["reason_code"] is None


def test_expired_running_lease_with_pending_submit_needs_manual(tmp_path: Path) -> None:
    service, factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    old = utc_now() - timedelta(minutes=5)
    with factory() as session:
        entry = session.query(PublishQueueEntry).filter_by(item_id=item["id"]).one()
        entry.state = "RUNNING"
        entry.attempts = 1
        entry.started_at = old
        entry.lease_until = old
        db_item = session.get(PublishItem, item["id"])
        assert db_item is not None
        db_item.status = PublishItemStatus.PUBLISHING.value
        session.add(
            PublishJournal(
                id=new_uuid(),
                item_id=item["id"],
                action="SUBMIT",
                attempt=1,
                intent_at=old,
                result="PENDING",
                request_summary="POST upload.php",
                response_summary="",
                created_at=old,
            )
        )
        session.commit()
    asyncio.run(service.process_pending())
    assert calls == []
    refreshed = service.get_task(task_id)["items"][0]
    assert refreshed["status"] == PublishItemStatus.NEEDS_MANUAL.value
    assert refreshed["reason_code"] == "PUBLISH_SITE_UNKNOWN_RESULT"
    record = service.task_queue(task_id)["records"][0]
    assert record["state"] == "FAILED"


def test_seed_failure_schedules_compensation_and_exhausts(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    service.update_settings(
        {
            "seeding": {
                "auto_seed": True,
                "default_downloader_id": None,
                "retry_intervals_minutes": [5, 10],
            },
            "queue": {
                "wave_interval_minutes": 0,
                "max_sites_per_wave": 0,
                "site_concurrency": 1,
                "max_submit_retries": 0,
            },
        }
    )
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    asyncio.run(service.process_pending())
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]],
        decision=PublishReviewDecision.APPROVE,
        mode="QUEUE",
    )
    asyncio.run(service.process_pending())
    queue = service.task_queue(task_id)
    record = queue["records"][0]
    assert record["state"] == "WAITING"
    assert record["retry_scheduled"] is True
    assert record["seed_compensation"]["attempt"] == 1
    assert record["seed_compensation"]["max_attempts"] == 2
    assert record["seed_compensation"]["exhausted"] is False
    first_next = datetime.fromisoformat(record["next_retry_at"])
    assert first_next > utc_now() + timedelta(minutes=4)
    refreshed = service.get_task(task_id)["items"][0]
    assert refreshed["status"] == PublishItemStatus.APPROVED.value

    with factory() as session:
        entry = session.query(PublishQueueEntry).filter_by(item_id=item["id"]).one()
        entry.scheduled_at = utc_now() - timedelta(seconds=1)
        entry.next_retry_at = entry.scheduled_at
        session.commit()
    asyncio.run(service.process_pending())
    record = service.task_queue(task_id)["records"][0]
    assert record["seed_compensation"]["attempt"] == 2
    second_next = datetime.fromisoformat(record["next_retry_at"])
    assert second_next > utc_now() + timedelta(minutes=9)

    with factory() as session:
        entry = session.query(PublishQueueEntry).filter_by(item_id=item["id"]).one()
        entry.scheduled_at = utc_now() - timedelta(seconds=1)
        entry.next_retry_at = entry.scheduled_at
        session.commit()
    asyncio.run(service.process_pending())
    record = service.task_queue(task_id)["records"][0]
    assert record["state"] == "FAILED"
    assert record["seed_compensation"]["exhausted"] is True
    final_item = service.get_task(task_id)["items"][0]
    assert final_item["status"] == PublishItemStatus.NEEDS_MANUAL.value


def test_source_site_candidates_and_download_torrent(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.url.path}?{request.url.query.decode()}")
        if request.url.path.endswith("/torrents.php"):
            return httpx2.Response(
                200,
                text=(
                    '<html><body><table class="torrents"><tr>'
                    '<td><a href="details.php?id=123" title="测试种子 A">测试种子 A</a></td>'
                    "<td>1.5 GB</td></tr></table></body></html>"
                ),
            )
        if request.url.path.endswith("/download.php"):
            if request.url.params.get("id") == "123":
                return httpx2.Response(200, content=b"d4:name1:aee")
            return httpx2.Response(200, text="请输入验证码 captcha")
        return httpx2.Response(404, text="not found")

    transport = httpx2.MockTransport(handler)
    service, _factory, site_id, _calls = _setup(tmp_path, precheck_transport=transport)
    assert asyncio.run(service.source_site_candidates(site_id, "   ")) == []
    candidates = asyncio.run(service.source_site_candidates(site_id, "测试种子"))
    assert len(candidates) == 1
    first = candidates[0]
    assert first["kind"] == "SITE_TORRENT"
    assert first["site_id"] == site_id
    assert first["torrent_id"] == "123"
    assert first["name"] == "测试种子 A"
    assert first["size_bytes"] == int(1.5 * 1024**3)
    assert first["url"] == "https://site.example/details.php?id=123"

    from backend.app.infrastructure.adapters.publish_nexusphp import NexusPhpPublishClient

    client = NexusPhpPublishClient(
        base_url="https://site.example",
        cookie="c_secure_pass=cookie",
        transport=transport,
    )
    torrent_bytes = asyncio.run(client.download_torrent("123"))
    assert torrent_bytes.startswith(b"d")
    try:
        asyncio.run(client.download_torrent("999"))
        raise AssertionError("验证码页面不应被当作 .torrent")
    except PublishSiteError as exc:
        assert exc.code == "PUBLISH_SITE_CAPTCHA_REQUIRED"

    snapshot: dict[str, Any] = {"local_evidence": {}}
    artifact = tmp_path / "source.torrent"
    asyncio.run(service._download_source_site_torrent(snapshot, site_id, "123", artifact))
    assert artifact.read_bytes().startswith(b"d")
    assert snapshot["local_evidence"]["fetched_from_source_site"] == site_id
    assert snapshot["local_evidence"]["source_torrent_id"] == "123"


def test_derived_preview_and_item_override(tmp_path: Path) -> None:
    service, _factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    task = service.get_task(task_id)
    item = task["items"][0]
    item_id = item["id"]
    derived = service.get_item_derived(item_id)
    assert derived["override_active"] is False
    assert derived["derived"]["title"]
    assert derived["derived"]["form_field_count"] >= 0
    assert "description_format" in derived["derived"]

    saved = service.save_item_override(
        item_id,
        {"title": "单站覆盖标题", "tags": ["国配", "特效字幕"], "description": "覆盖简介"},
        revision=derived["current_draft_revision"],
    )
    assert saved["override_active"] is True
    assert saved["effective_fields"]["title"] == "单站覆盖标题"
    assert saved["derived"]["title"] == "单站覆盖标题"
    assert saved["override_fields"]["tags"] == ["国配", "特效字幕"]
    cleared = service.save_item_override(item_id, {})
    assert cleared["override_active"] is False
    assert cleared["override_fields"] == {}
    assert cleared["effective_fields"]["title"] != "单站覆盖标题"
    service.save_item_override(
        item_id,
        {"title": "单站覆盖标题", "description": "覆盖简介"},
        revision=cleared["current_draft_revision"],
    )
    try:
        service.save_item_override(item_id, {"title": "stale"}, revision=999)
        raise AssertionError("旧 revision 应冲突")
    except Exception as exc:
        assert getattr(exc, "code", "") == "PUBLISH_VERSION_CONFLICT"

    service.review_items(item_ids=[item_id], decision=PublishReviewDecision.APPROVE, mode="QUEUE")
    asyncio.run(service.process_pending())
    assert len(calls) == 1
    assert calls[0]["title"] == "单站覆盖标题"
    assert "覆盖简介" in str(calls[0]["description"])


def test_local_media_uses_local_cover_as_poster_fallback(tmp_path: Path) -> None:
    async def no_metadata(title: str, **kwargs: Any) -> MetadataFetchResult:
        del title, kwargs
        return MetadataFetchResult(status="NO_LINKS", message="no link")

    service, factory, site_id, _calls = _setup(tmp_path, metadata_fetcher=no_metadata)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    movie_dir = tmp_path / "movie_with_cover"
    movie_dir.mkdir()
    (movie_dir / "Test.Movie.2024.1080p.mkv").write_bytes(b"x" * 4096)
    cover_bytes = b"\xff\xd8\xff\xe0" + b"cover" * 100
    (movie_dir / "cover.jpg").write_bytes(cover_bytes)
    (movie_dir / "movie.nfo").write_text(
        "<movie><title>测试电影</title><imdbid>tt1234567</imdbid></movie>",
        encoding="utf-8",
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(movie_dir),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    source_id = detail["items"][0]["source_id"]
    source = service.get_source_detail(source_id)
    poster = str(source["draft"]["fields"]["poster"])
    assert poster.startswith(f"/api/v1/publish/sources/{source_id}/assets/")
    asset_id = poster.rsplit("/", 1)[-1]
    asset_path, media_type = read_asset_file(service, source_id, asset_id)
    assert media_type == "image/jpeg"
    assert asset_path.read_bytes() == cover_bytes
    with factory() as session:
        poster_assets = (
            session.query(PublishAsset)
            .filter(PublishAsset.source_id == source_id, PublishAsset.kind == "POSTER")
            .all()
        )
        assert len(poster_assets) == 1
        assert poster_assets[0].selected is True


def test_publish_uploads_local_poster_asset_to_image_host(tmp_path: Path) -> None:
    async def no_metadata(title: str, **kwargs: Any) -> MetadataFetchResult:
        del title, kwargs
        return MetadataFetchResult(status="NO_LINKS", message="no link")

    upload_count = 0

    def upload_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal upload_count
        del request
        upload_count += 1
        return httpx2.Response(
            200,
            json={"data": {"links": {"url": f"https://img.example/uploaded-{upload_count}.jpg"}}},
        )

    service, factory, site_id, calls = _setup(
        tmp_path,
        metadata_fetcher=no_metadata,
        image_host_provider="generic_http",
        image_host_transport=httpx2.MockTransport(upload_handler),
    )
    service.update_settings(
        {
            "image_host": {
                "provider": "generic_http",
                "endpoint": "https://img.example/upload",
                "field_name": "file",
                "block_publish_on_failure": True,
            },
            "seeding": {"auto_seed": False, "default_downloader_id": None},
        }
    )
    movie_dir = tmp_path / "movie_poster_upload"
    movie_dir.mkdir()
    (movie_dir / "Test.Movie.2024.1080p.mkv").write_bytes(b"x" * 4096)
    (movie_dir / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"poster" * 100)
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(movie_dir),
                    format="v1",
                    source_tag="TEST",
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    item_id = detail["items"][0]["id"]
    service.review_items(item_ids=[item_id], decision=PublishReviewDecision.APPROVE, mode="QUEUE")
    assert asyncio.run(service.process_pending()) >= 1
    assert upload_count == 2
    assert len(calls) == 1
    assert "[img]https://img.example/uploaded-2.jpg[/img]" in str(calls[0]["description"])
    with factory() as session:
        poster = session.query(PublishAsset).filter(PublishAsset.kind == "POSTER").one()
        assert poster.upload_url == "https://img.example/uploaded-2.jpg"
        assert poster.upload_provider == "generic_http"


def test_inspect_local_enforces_media_whitelist_and_excludes_escaping_symlinks(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    service, _factory, site_id, _calls = _setup(tmp_path)
    movie_dir = _movie_dir(tmp_path)
    ok = service.inspect_local_path(str(movie_dir))
    assert ok["exists"] is True
    assert ok["is_directory"] is True
    assert ok["file_count"] == 1
    assert ok["total_bytes"] == 4096
    assert ok["primary_video"] == "Test.Movie.2024.2160p.mkv"
    assert (
        service.inspect_local_path(str(movie_dir / "Test.Movie.2024.2160p.mkv"))["is_directory"]
        is False
    )

    outside = tmp_path_factory.mktemp("outside-media")
    secret = outside / "Secret.Movie.2024.mkv"
    secret.write_bytes(b"s" * 32)
    for raw in (
        str(outside),
        str(secret),
        str(movie_dir / ".." / "movie" / "Test.Movie.2024.2160p.mkv"),
    ):
        with pytest.raises(Exception) as caught:
            service.inspect_local_path(raw)
        assert getattr(caught.value, "code", "") == "PUBLISH_INVALID_INPUT"

    escape_dir = tmp_path / "escape-dir"
    escape_dir.symlink_to(outside, target_is_directory=True)
    escape_file = movie_dir / "leak.mkv"
    escape_file.symlink_to(secret)
    try:
        with pytest.raises(Exception) as caught:
            service.inspect_local_path(str(escape_dir))
        assert getattr(caught.value, "code", "") == "PUBLISH_INVALID_INPUT"
        safe = service.inspect_local_path(str(movie_dir))
        assert safe["file_count"] == 1
        assert safe["primary_video"] == "Test.Movie.2024.2160p.mkv"
        assert "leak.mkv" not in safe["ignored_samples"]
    finally:
        escape_file.unlink(missing_ok=True)
        escape_dir.unlink(missing_ok=True)

    with pytest.raises(Exception) as caught:
        service.create_task(
            CreateTaskInput(
                type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
                target_site_ids=(site_id,),
                sources=(
                    SourceInput(
                        kind=PublishSourceKind.LOCAL_MEDIA,
                        local_path=str(outside),
                    ),
                ),
            )
        )
    assert getattr(caught.value, "code", "") == "PUBLISH_INVALID_INPUT"
    publish_root = tmp_path / "data" / "publish"
    assert not publish_root.exists() or not any(publish_root.iterdir())


def test_list_tasks_paginates_and_searches_in_database(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    task_ids: list[str] = []
    for index in range(5):
        movie_dir = tmp_path / f"movie-list-{index}"
        movie_dir.mkdir()
        (movie_dir / "movie.mkv").write_bytes(b"x" * 16)
        task_ids.append(
            service.create_task(
                CreateTaskInput(
                    type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
                    target_site_ids=(site_id,),
                    title=f"分页任务{index:02d}",
                    sources=(
                        SourceInput(
                            kind=PublishSourceKind.LOCAL_MEDIA,
                            local_path=str(movie_dir),
                        ),
                    ),
                )
            )
        )
    base_time = utc_now()
    with factory() as session:
        for index, task_id in enumerate(task_ids):
            row = session.get(PublishTask, task_id)
            assert row is not None
            row.created_at = base_time + timedelta(minutes=index)
            row.updated_at = base_time + timedelta(minutes=index)
        session.commit()

    first_page = service.list_tasks(page=1, page_size=2)
    assert first_page["total"] == 5
    assert first_page["page"] == 1
    assert first_page["page_size"] == 2
    assert [item["title"] for item in first_page["items"]] == ["分页任务04", "分页任务03"]
    assert all("items" not in item for item in first_page["items"])
    assert first_page["items"][0]["target_sites"] == ["测试PT"]
    second_page = service.list_tasks(page=2, page_size=2)
    assert second_page["total"] == 5
    assert [item["title"] for item in second_page["items"]] == ["分页任务02", "分页任务01"]
    third_page = service.list_tasks(page=3, page_size=2)
    assert [item["title"] for item in third_page["items"]] == ["分页任务00"]
    assert service.list_tasks(page=4, page_size=2)["items"] == []

    assert [item["title"] for item in service.list_tasks(query="分页任务03")["items"]] == [
        "分页任务03"
    ]
    assert service.list_tasks(query="测试PT")["total"] == 5
    assert service.list_tasks(query="LOCAL_MEDIA_MULTI_SITE")["total"] == 5
    assert service.list_tasks(query="不存在的关键词")["total"] == 0


def test_create_task_cleans_artifacts_on_failure_and_drops_invalid_torrent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    movie_dir = _movie_dir(tmp_path)
    built = build_torrent(movie_dir, ["Test.Movie.2024.2160p.mkv"], fmt="v1")

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("create failed")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_find_published_item", boom)
        with pytest.raises(RuntimeError):
            service.create_task(
                CreateTaskInput(
                    type=PublishTaskType.ONE_SEED_MULTI_SITE,
                    target_site_ids=(site_id,),
                    sources=(
                        SourceInput(
                            kind=PublishSourceKind.PUBLISHED_SEED,
                            infohash="a" * 40,
                            torrent_bytes=built.torrent_bytes,
                        ),
                    ),
                )
            )
    publish_root = tmp_path / "data" / "publish"
    assert not publish_root.exists() or not any(publish_root.iterdir())
    with factory() as session:
        assert list(session.scalars(select(PublishTask))) == []

    invalid_task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.ONE_SEED_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.PUBLISHED_SEED,
                    infohash="b" * 40,
                    torrent_bytes=b"not-a-valid-torrent",
                ),
            ),
        )
    )
    assert not (publish_root / invalid_task_id / "source.torrent").exists()
    assert not list((publish_root / invalid_task_id).rglob("*.torrent"))
    with factory() as session:
        source = session.scalars(
            select(PublishSource).where(PublishSource.task_id == invalid_task_id)
        ).one()
        assert source.torrent_artifact_path is None


def test_partial_approval_keeps_pending_items_reviewable(tmp_path: Path) -> None:
    recorded: list[tuple[str, str]] = []

    class RecordingClient:
        def __init__(self, base_url: str) -> None:
            self.base_url = base_url

        async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
            recorded.append((self.base_url, str(kwargs["title"])))
            return SubmitOutcome(
                remote_url="https://site.example/details.php?id=1",
                remote_torrent_id="1",
            )

    service, factory, site_id, _calls = _setup(
        tmp_path,
        publisher_factory=lambda *, base_url, cookie, timeout: RecordingClient(base_url),
    )
    now = utc_now()
    site2_id = new_uuid()
    with factory() as session:
        session.add(
            Site(
                id=site2_id,
                name="测试PT2",
                type="HDTIME",
                base_url="https://site2.example",
                credential_kind="COOKIE",
                secret_id="secret-2",
                capabilities={},
                connection_status="OK",
                enabled=True,
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            SitePublishSetting(
                site_id=site2_id,
                site_code="HDTIME",
                profile_name="HDTime",
                enabled=True,
                updated_at=now,
            )
        )
        session.commit()
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id, site2_id),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    assert detail["locked"] is False
    assert len(detail["items"]) == 2
    first, second = detail["items"]
    source_id = first["source_id"]
    initial_revision = service.get_source_detail(source_id)["draft"]["revision"]
    service.patch_draft(
        source_id, expected_revision=initial_revision, fields={"title": "审核前标题"}
    )
    approved_revision = initial_revision + 1
    service.review_items(
        item_ids=[first["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
    )
    after_first = service.get_task(task_id)
    assert after_first["locked"] is False
    edited = service.patch_draft(
        source_id,
        expected_revision=approved_revision,
        fields={"title": "第二站新标题"},
    )
    assert edited["revision"] == approved_revision + 1
    after_edit = service.get_task(task_id)
    first_after = next(item for item in after_edit["items"] if item["id"] == first["id"])
    remaining = next(
        item
        for item in after_edit["items"]
        if item["status"] == PublishItemStatus.PENDING_REVIEW.value
    )
    assert first_after["id"] == first["id"]
    with factory() as session:
        first_row = session.get(PublishItem, first["id"])
        remaining_row = session.get(PublishItem, remaining["id"])
        assert first_row is not None and remaining_row is not None
        assert first_row.source_revision == approved_revision
        assert remaining_row.source_revision == edited["revision"]
    assert service.get_item_derived(first["id"])["effective_fields"]["title"] == "审核前标题"
    assert service.get_item_derived(remaining["id"])["effective_fields"]["title"] == "第二站新标题"
    result = service.review_items(
        item_ids=[remaining["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
    )
    assert result["items"] == [remaining["id"]]
    assert service.get_task(task_id)["locked"] is True
    with pytest.raises(Exception) as caught:
        service.patch_draft(source_id, expected_revision=edited["revision"], fields={"title": "x"})
    assert getattr(caught.value, "code", "") == "PUBLISH_TASK_LOCKED"
    assert asyncio.run(service.process_pending()) >= 2
    assert dict(recorded) == {
        "https://site.example": "审核前标题",
        "https://site2.example": "第二站新标题",
    }


def test_publish_local_poster_upload_failure_blocks_when_configured(tmp_path: Path) -> None:
    def fail_handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(500, text="image host down")

    service, _factory, site_id, calls = _setup(
        tmp_path,
        image_host_provider="generic_http",
        image_host_transport=httpx2.MockTransport(fail_handler),
    )
    service.update_settings(
        {
            "image_host": {
                "provider": "generic_http",
                "endpoint": "https://img.example/upload",
                "max_retries": 0,
                "block_publish_on_failure": True,
            },
            "seeding": {"auto_seed": False, "default_downloader_id": None},
        }
    )
    movie_dir = tmp_path / "movie_poster_block"
    movie_dir.mkdir()
    (movie_dir / "Test.Movie.2024.1080p.mkv").write_bytes(b"x" * 4096)
    (movie_dir / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"poster" * 100)
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(movie_dir),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    detail = service.get_task(task_id)
    item = detail["items"][0]
    revision = service.get_source_detail(item["source_id"])["draft"]["revision"]
    service.patch_draft(
        item["source_id"],
        expected_revision=revision,
        fields={"selected_screenshot_ids": []},
    )
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    assert asyncio.run(service.process_pending()) >= 1
    after = service.get_task(task_id)["items"][0]
    assert after["status"] == PublishItemStatus.FAILED.value
    assert after["reason_code"] == "PUBLISH_IMAGE_HOST_FAILED"
    assert calls == []


def test_publish_poster_upload_failure_degrades_to_public_url_when_not_blocking(
    tmp_path: Path,
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(
                200,
                content=b"\xff\xd8\xff\xe0" + b"poster" * 100,
                headers={"content-type": "image/jpeg"},
            )
        return httpx2.Response(500, text="image host down")

    service, _factory, site_id, calls = _setup(
        tmp_path,
        image_host_provider="generic_http",
        image_host_transport=httpx2.MockTransport(handler),
    )
    service.update_settings(
        {
            "image_host": {
                "provider": "generic_http",
                "endpoint": "https://img.example/upload",
                "max_retries": 0,
                "block_publish_on_failure": False,
            },
            "seeding": {"auto_seed": False, "default_downloader_id": None},
        }
    )
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    detail = service.get_source_detail(item["source_id"])
    service.patch_draft(
        item["source_id"],
        expected_revision=detail["draft"]["revision"],
        fields={
            "poster": "https://img.example/public-poster.jpg",
            "selected_screenshot_ids": [],
        },
    )
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    assert asyncio.run(service.process_pending()) >= 1
    after = service.get_task(task_id)["items"][0]
    assert after["status"] == PublishItemStatus.SUBMITTED.value
    assert len(calls) == 1
    assert "[img]https://img.example/public-poster.jpg[/img]" in str(calls[0]["description"])


def test_publish_without_image_host_keeps_public_poster_url(tmp_path: Path) -> None:
    service, _factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = service.create_task(
        CreateTaskInput(
            type=PublishTaskType.LOCAL_MEDIA_MULTI_SITE,
            target_site_ids=(site_id,),
            sources=(
                SourceInput(
                    kind=PublishSourceKind.LOCAL_MEDIA,
                    local_path=str(_movie_dir(tmp_path)),
                ),
            ),
        )
    )
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    detail = service.get_source_detail(item["source_id"])
    service.patch_draft(
        item["source_id"],
        expected_revision=detail["draft"]["revision"],
        fields={
            "poster": "https://img.example/no-host-poster.jpg",
            "selected_screenshot_ids": [],
        },
    )
    service.review_items(item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE)
    assert asyncio.run(service.process_pending()) >= 1
    after = service.get_task(task_id)["items"][0]
    assert after["status"] == PublishItemStatus.SUBMITTED.value
    assert len(calls) == 1
    assert "[img]https://img.example/no-host-poster.jpg[/img]" in str(calls[0]["description"])


def test_claim_skips_and_cancels_stale_entry_for_non_approved_item(
    tmp_path: Path,
) -> None:
    service, factory, site_id, calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    assert item["status"] == PublishItemStatus.PENDING_REVIEW.value
    with factory() as session:
        stale = PublishQueueEntry(
            task_id=task_id,
            item_id=item["id"],
            state="WAITING",
            scheduled_at=utc_now() - timedelta(minutes=1),
            updated_at=utc_now(),
        )
        session.add(stale)
        session.commit()
        stale_id = stale.id
    assert asyncio.run(service.process_pending()) == 0
    assert calls == []
    with factory() as session:
        entry = session.get(PublishQueueEntry, stale_id)
        assert entry is not None
        assert entry.state == "CANCELED"
        assert entry.finished_at is not None
        refreshed = session.get(PublishItem, item["id"])
        assert refreshed is not None
        assert refreshed.status == PublishItemStatus.PENDING_REVIEW.value


def test_re_add_seed_failure_cancels_waiting_entries(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    service.review_items(
        item_ids=[item["id"]], decision=PublishReviewDecision.APPROVE, mode="QUEUE"
    )
    assert asyncio.run(service.process_pending()) >= 1
    submitted = service.get_task(task_id)["items"][0]
    assert submitted["status"] == PublishItemStatus.SUBMITTED.value
    with factory() as session:
        waiting = PublishQueueEntry(
            task_id=task_id,
            item_id=item["id"],
            state="WAITING",
            scheduled_at=utc_now(),
            updated_at=utc_now(),
        )
        session.add(waiting)
        session.commit()
        waiting_id = waiting.id

    async def failing_seed(*_args: Any, **_kwargs: Any) -> tuple[str, str, str]:
        raise PublishSeedError("PUBLISH_DOWNLOADER_FAILED", "下载器不可用")

    service._default_seed = failing_seed  # type: ignore[method-assign]
    with pytest.raises(Exception) as caught:
        asyncio.run(service.re_add_seed(item["id"]))
    assert getattr(caught.value, "code", "") == "PUBLISH_DOWNLOADER_FAILED"
    with factory() as session:
        entry = session.get(PublishQueueEntry, waiting_id)
        assert entry is not None
        assert entry.state == "CANCELED"
        assert entry.finished_at is not None
        refreshed = session.get(PublishItem, item["id"])
        assert refreshed is not None
        assert refreshed.status == PublishItemStatus.NEEDS_MANUAL.value


def test_process_pending_excludes_paused_source(tmp_path: Path) -> None:
    analyzer_holder = {"ran": False}
    service, factory, site_id, _calls = _setup(tmp_path, analyzer_holder=analyzer_holder)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    with factory() as session:
        source = session.scalar(select(PublishSource).where(PublishSource.task_id == task_id))
        assert source is not None
        source.data_state = "PENDING"
        source.torrent_build_state = "PAUSED"
        session.commit()
        source_id = source.id
    assert asyncio.run(service.process_pending()) == 0
    assert analyzer_holder["ran"] is False
    with factory() as session:
        refreshed = session.get(PublishSource, source_id)
        assert refreshed is not None
        assert refreshed.data_state == "PENDING"
        assert refreshed.torrent_build_state == "PAUSED"


def test_apply_wave_cap_non_positive_and_zero_interval_boundaries(tmp_path: Path) -> None:
    service, factory, site_id, _calls = _setup(tmp_path)
    service.update_settings({"seeding": {"auto_seed": False, "default_downloader_id": None}})
    task_id = _create_multi_site_task(service, tmp_path, (site_id,))
    assert asyncio.run(service.process_pending()) >= 1
    item = service.get_task(task_id)["items"][0]
    now = utc_now()
    with factory() as session:
        first = PublishQueueEntry(
            task_id=task_id,
            item_id=item["id"],
            state="WAITING",
            scheduled_at=now,
            updated_at=now,
        )
        second = PublishQueueEntry(
            task_id=task_id,
            item_id=item["id"],
            state="WAITING",
            scheduled_at=now,
            updated_at=now,
        )
        session.add_all([first, second])
        session.commit()
        first_id, second_id = first.id, second.id
    with factory() as session:
        service._apply_wave_cap(
            session,
            now=now,
            settings={"queue": {"max_sites_per_wave": -2, "wave_interval_minutes": 0}},
        )
        session.commit()
    with factory() as session:
        entries = [session.get(PublishQueueEntry, entry_id) for entry_id in (first_id, second_id)]
        assert [entry.scheduled_at for entry in entries if entry is not None] == [now, now]
    with factory() as session:
        service._apply_wave_cap(
            session,
            now=now,
            settings={"queue": {"max_sites_per_wave": 1, "wave_interval_minutes": 0}},
        )
        session.commit()
    with factory() as session:
        first_entry = session.get(PublishQueueEntry, first_id)
        second_entry = session.get(PublishQueueEntry, second_id)
        assert first_entry is not None and second_entry is not None
        assert first_entry.scheduled_at == now
        assert second_entry.scheduled_at == now + timedelta(seconds=1)


def test_publish_service_skips_inaccessible_legacy_publish_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _factory, _site_id, _calls = _setup(tmp_path)
    legacy_root = tmp_path / "data" / "publish"
    original_is_dir = Path.is_dir

    def deny_legacy_root(self: Path) -> bool:
        if self == legacy_root:
            raise PermissionError(13, "Permission denied", str(self))
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", deny_legacy_root)

    migrated = PublishService(
        service._session_factory,
        service._secret_store,
        data_root=tmp_path / "data",
        config_root=tmp_path / "config",
    )
    assert migrated._legacy_publish_root == legacy_root
    assert not (tmp_path / "config" / "publish").exists()
