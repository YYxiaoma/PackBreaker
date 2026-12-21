from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.publish import (
    AiReviseProposal,
    CreateTaskInput,
    PublishService,
    SourceInput,
    SubmitOutcome,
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
