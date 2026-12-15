"""跨站辅种执行门：验证、去重、journal 与对账。"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding_execution import (
    CROSS_SEED_ADD_OPERATION,
    CrossSeedExecutionService,
)
from backend.app.application.sites import EnabledSiteAdapter
from backend.app.domain.cross_seeding import CrossSeedCandidateStatus, CrossSeedRunResult
from backend.app.domain.cross_seeding_index import HashHitState
from backend.app.domain.operation import OperationStatus
from backend.app.domain.site_adapter import SiteAdapter, TorrentPayload
from backend.app.infrastructure.adapters.downloaders import (
    QbittorrentAddRequest,
    QbittorrentAddResult,
    QbittorrentTorrentState,
)
from backend.app.infrastructure.adapters.site_errors import SiteAdapterError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import configure_sqlite_engine
from backend.app.infrastructure.persistence.models import (
    CrossSeedCandidate,
    CrossSeedOperationJournal,
    CrossSeedRun,
    utc_now,
)


def _bencode(value: object) -> bytes:
    if isinstance(value, int):
        return f"i{value}e".encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return b"l" + b"".join(_bencode(item) for item in value) + b"e"
    if isinstance(value, Mapping):
        items = sorted(value.items(), key=lambda item: item[0])
        return b"d" + b"".join(_bencode(key) + _bencode(item) for key, item in items) + b"e"
    raise TypeError(type(value).__name__)


def _single_file_torrent(name: str, content: bytes) -> bytes:
    piece_length = 4
    pieces = b"".join(
        hashlib.sha1(content[offset : offset + piece_length]).digest()
        for offset in range(0, len(content), piece_length)
    )
    return _bencode(
        {
            b"info": {
                b"length": len(content),
                b"name": name.encode(),
                b"piece length": piece_length,
                b"pieces": pieces,
            }
        }
    )


class _FakeSiteAdapter:
    def __init__(self, content: bytes) -> None:
        self._content = content
        self.fetched: list[str] = []
        self.error: Exception | None = None

    async def fetch_torrent(self, torrent_id: str) -> TorrentPayload:
        self.fetched.append(torrent_id)
        if self.error is not None:
            raise self.error
        return TorrentPayload("site-a", torrent_id, self._content)


class _FakeSiteProvider:
    def __init__(self, content: bytes) -> None:
        self.adapter = _FakeSiteAdapter(content)

    def enabled_adapters(self) -> tuple[EnabledSiteAdapter, ...]:
        return (
            EnabledSiteAdapter(
                config_id="cfg-1",
                config_version=1,
                site_id="site-b",
                adapter=cast(SiteAdapter, self.adapter),
            ),
        )


@dataclass
class _FakeDownloaderView:
    id: str
    type: str
    enabled: bool = True


class _FakeDownloaderAdapter:
    def __init__(self) -> None:
        self.added: list[QbittorrentAddRequest] = []
        self.started: list[str] = []
        self.hashes: set[str] = set()
        self.fail_add = False

    async def add_torrent(self, request: QbittorrentAddRequest) -> QbittorrentAddResult:
        if self.fail_add:
            raise RuntimeError("boom")
        self.added.append(request)
        digest = hashlib.sha1(request.torrent_content).hexdigest()
        self.hashes.add(digest)
        return QbittorrentAddResult(
            success_count=1,
            pending_count=0,
            failure_count=0,
            added_torrent_ids=(digest,),
            webapi_version="2.8.3",
        )

    async def get_torrents(
        self, torrent_hashes: tuple[str, ...]
    ) -> tuple[QbittorrentTorrentState, ...]:
        return tuple(
            QbittorrentTorrentState(
                torrent_hash=value,
                save_path="/downloads",
                content_path=None,
                state="pausedUP",
                tags=("packbreaker-crossseed",),
                progress=1.0,
            )
            for value in torrent_hashes
            if value in self.hashes
        )

    async def start_torrent(self, torrent_hash: str) -> None:
        self.started.append(torrent_hash)


class _FakeBinding:
    def __init__(self, adapter: _FakeDownloaderAdapter, container_root: Path) -> None:
        self.adapter = adapter
        self._root = container_root

    def container_path(self, remote_path: str) -> Path:
        assert remote_path == "/downloads"
        return self._root


class _FakeDownloaderService:
    def __init__(self, adapter: _FakeDownloaderAdapter, container_root: Path) -> None:
        self._adapter = adapter
        self._root = container_root

    def list_downloaders(self) -> list[_FakeDownloaderView]:
        return [_FakeDownloaderView(id="dl-1", type="QBITTORRENT")]

    def write_binding(self, downloader_id: str) -> _FakeBinding:
        assert downloader_id == "dl-1"
        return _FakeBinding(self._adapter, self._root)


def _store(
    tmp_path: Path, *, source_content: bytes, torrent: bytes, hash_index: Any = None
) -> tuple[
    CrossSeedExecutionService,
    _FakeDownloaderAdapter,
    _FakeSiteProvider,
    sessionmaker[Session],
    str,
    str,
    dict[str, Any],
]:
    data_root = tmp_path / "downloads"
    data_root.mkdir()
    (data_root / "movie.mkv").write_bytes(source_content)

    engine = configure_sqlite_engine(create_engine("sqlite+pysqlite:///:memory:"))
    Base.metadata.create_all(engine)
    factory: sessionmaker[Session] = sessionmaker(bind=engine, expire_on_commit=False)

    downloader_adapter = _FakeDownloaderAdapter()
    downloader_service = _FakeDownloaderService(downloader_adapter, data_root)
    site_provider = _FakeSiteProvider(torrent)
    service = CrossSeedExecutionService(
        factory,
        downloader_service,
        site_provider,
        sample_pieces=0,
        hash_index=hash_index,
    )

    now = utc_now()
    with factory() as session:
        run = CrossSeedRun(
            id="run-1",
            source="MANUAL",
            trigger_label="手动辅种",
            source_key="source-1",
            source_torrent_name="movie.mkv",
            target_site_key="site-b",
            strategy="AUTO",
            status="RUNNING",
            idempotency_key="run-key-1",
            started_at=now,
            created_at=now,
            updated_at=now,
        )
        candidate = CrossSeedCandidate(
            id="cand-1",
            run_id="run-1",
            site_key="site-b",
            remote_torrent_id="remote-1",
            title="movie.mkv",
            evidence={},
            created_at=now,
            updated_at=now,
        )
        session.add(run)
        session.commit()
        session.add(candidate)
        session.commit()

    source = {
        "source_key": "source-1",
        "downloader_id": "dl-1",
        "name": "movie.mkv",
        "save_path": "/downloads",
        "size_bytes": len(source_content),
    }
    return service, downloader_adapter, site_provider, factory, "run-1", "cand-1", source


def test_verified_candidate_is_added_paused_then_started(tmp_path: Path) -> None:
    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    service, downloader, _provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )

    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )

    assert result["result"] == CrossSeedRunResult.SUCCESS.value
    assert result["added"] == 1
    assert len(downloader.added) == 1
    assert downloader.added[0].skip_checking is False
    assert downloader.added[0].paused is True
    assert downloader.added[0].tags == ("packbreaker-crossseed",)
    assert len(downloader.started) == 1

    with factory() as session:
        run = session.get(CrossSeedRun, run_id)
        candidate = session.get(CrossSeedCandidate, cand_id)
        journal = session.scalar(select(CrossSeedOperationJournal))
    assert run is not None and run.result == CrossSeedRunResult.SUCCESS.value
    assert candidate is not None and candidate.status == CrossSeedCandidateStatus.ADDED.value
    assert journal is not None
    assert journal.operation_type == CROSS_SEED_ADD_OPERATION
    assert journal.status == OperationStatus.APPLIED.value
    assert journal.verification_level == "FULL_VERIFIED"


def test_content_mismatch_blocks_add(tmp_path: Path) -> None:
    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", b"zzzzzzzz")
    service, downloader, _provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )

    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )

    assert result["result"] == CrossSeedRunResult.FAILED.value
    assert result["error_code"] == "CROSS_SEED_CANDIDATE_REJECTED"
    assert downloader.added == []
    with factory() as session:
        candidate = session.get(CrossSeedCandidate, cand_id)
        journals = list(session.scalars(select(CrossSeedOperationJournal)).all())
    assert candidate is not None and candidate.status == CrossSeedCandidateStatus.REJECTED.value
    assert journals == []


def test_existing_hash_is_not_added_twice(tmp_path: Path) -> None:
    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    service, downloader, _provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )
    from backend.app.infrastructure.torrent_parser import parse_torrent

    meta = parse_torrent(torrent)
    downloader.hashes.add(str(meta.v1_info_hash))

    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )

    assert result["result"] == CrossSeedRunResult.EXISTS.value
    assert downloader.added == []
    with factory() as session:
        candidate = session.get(CrossSeedCandidate, cand_id)
    assert candidate is not None and candidate.status == CrossSeedCandidateStatus.SKIPPED.value


def test_unknown_add_result_goes_to_reconcile_then_applies(tmp_path: Path) -> None:
    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    service, downloader, _provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )
    downloader.fail_add = True

    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )

    assert result["result"] == CrossSeedRunResult.PENDING_RECONCILE.value
    with factory() as session:
        journal = session.scalar(select(CrossSeedOperationJournal))
    assert journal is not None
    assert journal.status == OperationStatus.RECONCILE_REQUIRED.value

    # 副作用其实已生效（模拟 ADD 成功但响应丢失）
    downloader.hashes.add(str(journal.torrent_hash))
    reconciled = asyncio.run(service.reconcile_run(run_id=run_id))

    assert reconciled["reconciled"] == 1
    with factory() as session:
        journal = session.get(CrossSeedOperationJournal, journal.id)
        candidate = session.get(CrossSeedCandidate, cand_id)
        run = session.get(CrossSeedRun, run_id)
    assert journal is not None and journal.status == OperationStatus.APPLIED.value
    assert candidate is not None and candidate.status == CrossSeedCandidateStatus.ADDED.value
    assert run is not None and run.result == CrossSeedRunResult.SUCCESS.value


class _FlakyReadAdapter(_FakeDownloaderAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    async def get_torrents(
        self, torrent_hashes: tuple[str, ...]
    ) -> tuple[QbittorrentTorrentState, ...]:
        self.reads += 1
        if self.reads < 3:
            raise RuntimeError("transient")
        return await super().get_torrents(torrent_hashes)


def test_observe_retries_transient_read_failures() -> None:
    adapter = _FlakyReadAdapter()
    adapter.hashes.add("abc123")

    assert asyncio.run(CrossSeedExecutionService._observe(adapter, "abc123")) is True
    assert adapter.reads == 3


def test_missing_source_path_is_rejected_without_scanning_whole_download_dir(
    tmp_path: Path,
) -> None:
    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    service, downloader, _provider, _factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )
    source["name"] = "gone-directory"

    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )

    assert result["result"] == CrossSeedRunResult.FAILED.value
    assert result["error_code"] == "CROSS_SEED_SOURCE_MISSING"
    assert "gone-directory" in (result["detail"] or "")
    assert downloader.added == []


def test_torrent_fetch_failure_surfaces_adapter_code_and_message(tmp_path: Path) -> None:
    """取种失败要能说清是「Cookie 失效」还是「页面结构变了」，不能只剩异常类名。"""

    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    service, _downloader, provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent
    )
    provider.adapter.error = SiteAdapterError(
        "SITE_AUTH_FAILED", "NexusPHP Cookie 无效或会话已失效"
    )
    result = asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )
    assert result["result"] == "FAILED"
    with factory() as session:
        candidate = session.get(CrossSeedCandidate, cand_id)
        assert candidate is not None
        assert candidate.status == "REJECTED"
        assert candidate.reason == "取种失败：SITE_AUTH_FAILED：NexusPHP Cookie 无效或会话已失效"


class _RecordingHashIndex:
    def __init__(self) -> None:
        self.marks: list[tuple[str, str, Any]] = []

    def mark(self, source_hash: str, site_key: str, state: Any) -> int:
        self.marks.append((source_hash, site_key, state))
        return 1


def test_torrent_gone_from_site_marks_index_hit_deleted(tmp_path: Path) -> None:
    """索引里的 remote id 已被站点删种：标成 SITE_DELETED，下一批不再把它当命中。"""

    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    index = _RecordingHashIndex()
    service, _downloader, provider, factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent, hash_index=index
    )
    source = {**source, "torrent_hash": "a" * 40}
    provider.adapter.error = SiteAdapterError(
        "SITE_INVALID_RESPONSE", "NexusPHP 详情页缺少 torrent 下载链接"
    )
    asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )
    assert index.marks == [("a" * 40, "site-b", HashHitState.SITE_DELETED)]
    with factory() as session:
        candidate = session.get(CrossSeedCandidate, cand_id)
        assert candidate is not None
        assert candidate.reason == (
            "取种失败：SITE_INVALID_RESPONSE：NexusPHP 详情页缺少 torrent 下载链接"
        )


def test_torrent_timeout_does_not_mark_index_deleted(tmp_path: Path) -> None:
    """超时只是暂时连不上，不能把索引命中当成已删种。"""

    content = b"abcdefgh"
    torrent = _single_file_torrent("movie.mkv", content)
    index = _RecordingHashIndex()
    service, _downloader, provider, _factory, run_id, cand_id, source = _store(
        tmp_path, source_content=content, torrent=torrent, hash_index=index
    )
    source = {**source, "torrent_hash": "b" * 40}
    provider.adapter.error = SiteAdapterError("SITE_TIMEOUT", "NexusPHP 站点请求超时")
    asyncio.run(
        service.execute_candidates(
            run_id=run_id,
            source=source,
            candidates=[
                {
                    "id": cand_id,
                    "site_key": "site-b",
                    "remote_torrent_id": "remote-1",
                    "title": "movie.mkv",
                }
            ],
        )
    )
    assert index.marks == []
