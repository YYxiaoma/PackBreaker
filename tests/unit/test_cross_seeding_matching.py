from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import sessionmaker

from backend.app.application.cross_seeding_matching import CrossSeedMatchingService
from backend.app.application.errors import ApplicationError
from backend.app.domain.media_matching import parse_media_name
from backend.app.domain.site_search import CandidateMeta, SearchPage, SiteSearchCapabilities
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import create_sqlite_engine


class _FakeAdapter:
    def __init__(self) -> None:
        self.fetch_calls: list[str] = []

    async def capabilities(self) -> SiteSearchCapabilities:
        return SiteSearchCapabilities()

    async def search(self, query: object) -> SearchPage:
        descriptor = parse_media_name("Movie.A.2024.1080p.BluRay.mkv", total_size=4096)
        return SearchPage(
            site_id="mteam",
            page=1,
            items=(
                CandidateMeta(
                    site_id="mteam",
                    torrent_id="12345",
                    display_name="Movie.A.2024.1080p.BluRay.mkv",
                    descriptor=descriptor,
                    total_size=4096,
                ),
            ),
            has_more=False,
        )

    async def fetch_torrent(self, torrent_id: str) -> object:
        self.fetch_calls.append(torrent_id)
        return SimpleNamespace(content=None, sha256_digest=None)


class _FakeSiteProvider:
    def __init__(self) -> None:
        self.adapter = _FakeAdapter()

    def enabled_adapters(self) -> tuple[object, ...]:
        return (SimpleNamespace(site_id="mteam", adapter=self.adapter),)


def _build(tmp_path: Path) -> tuple[CrossSeedMatchingService, _FakeSiteProvider, dict[str, Any]]:
    engine = create_sqlite_engine(tmp_path / "cross.sqlite3")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    provider = _FakeSiteProvider()
    service = CrossSeedMatchingService(factory, provider)
    source: dict[str, Any] = {
        "source_key": "abc",
        "name": "Movie.A.2024.1080p.BluRay.mkv",
        "size_bytes": 4096,
        "save_path": "/downloads/Movie.A.2024",
        "fingerprint": {
            "pieces_hash": None,
            "v2_merkle_root": None,
            "total_size": 4096,
            "file_signature": "Movie.A.2024.1080p.BluRay.mkv:4096",
        },
    }
    return service, provider, source


def test_preview_builds_candidates_and_digest(tmp_path: Path) -> None:
    service, _provider, source = _build(tmp_path)
    result = asyncio.run(service.build_preview(source, ["mteam"]))

    assert result["plan_digest"]
    assert result["target_sites"] == ["mteam"]
    assert len(result["candidates"]) == 1
    candidate = result["candidates"][0]
    assert candidate["id"] == "mteam:12345"
    assert candidate["strategy"] == "NAME"
    assert candidate["confidence"] == "LOW"


def test_auto_strategy_walks_all_three_layers_and_fetches_torrent(tmp_path: Path) -> None:
    service, provider, source = _build(tmp_path)
    result = asyncio.run(service.build_preview(source, ["mteam"]))

    assert result["strategy"] == "AUTO"
    assert result["layers"] == ["KNOWN_MAPPING", "PIECES_HASH", "NAME"]
    assert provider.adapter.fetch_calls == ["12345"]


def test_pieces_first_strategy_skips_known_mapping(tmp_path: Path) -> None:
    service, provider, source = _build(tmp_path)
    result = asyncio.run(service.build_preview(source, ["mteam"], strategy="PIECES_FIRST"))

    assert result["strategy"] == "PIECES_FIRST"
    assert result["layers"] == ["PIECES_HASH", "NAME"]
    assert provider.adapter.fetch_calls == ["12345"]


def test_name_only_strategy_skips_torrent_fetch(tmp_path: Path) -> None:
    service, provider, source = _build(tmp_path)
    result = asyncio.run(service.build_preview(source, ["mteam"], strategy="NAME_ONLY"))

    assert result["layers"] == ["NAME"]
    assert provider.adapter.fetch_calls == []
    assert [item["strategy"] for item in result["candidates"]] == ["NAME"]


def test_invalid_strategy_is_rejected(tmp_path: Path) -> None:
    service, _provider, source = _build(tmp_path)
    with pytest.raises(ApplicationError):
        asyncio.run(service.build_preview(source, ["mteam"], strategy="BOGUS"))


class _FakeAcceptanceSession:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def __enter__(self) -> _FakeAcceptanceSession:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def scalars(self, _statement: object) -> object:
        return SimpleNamespace(all=lambda: self.rows)


def _acceptance(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "site_key": "mteam",
        "collection_root_name": "Movie.A.2024",
        "source_relative_path": "Movie.A.2024/movie.mkv",
        "source_size_bytes": 4096,
        "candidate_remote_id": "remote-1",
        "candidate_title": "Movie.A.2024.1080p.BluRay",
        "candidate_snapshot": {"size_bytes": 4096},
        "accepted_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_known_mapping_uses_structured_name_and_size(tmp_path: Path) -> None:
    service, _provider, source = _build(tmp_path)
    service._session_factory = lambda: _FakeAcceptanceSession(  # type: ignore[assignment]
        [
            _acceptance(),  # 名称 + 大小都命中
            _acceptance(
                collection_root_name="完全不同的名字",
                source_relative_path="other/movie.mkv",
                candidate_remote_id="remote-2",
            ),  # 只有大小命中
            _acceptance(
                collection_root_name="无关内容",
                source_relative_path="other/other.mkv",
                source_size_bytes=1,
                candidate_remote_id="remote-3",
            ),  # 都不命中
        ]
    )

    result = service._known_mapping(source, ["mteam"])
    assert [item["remote_torrent_id"] for item in result] == ["remote-1", "remote-2"]
    assert result[0]["confidence"] == "HIGH"
    assert result[0]["evidence"]["matched_by"] == "NAME_AND_SIZE"
    assert result[1]["confidence"] == "MEDIUM"
    assert result[1]["evidence"]["matched_by"] == "SIZE"


class _ManyHitsAdapter(_FakeAdapter):
    async def search(self, query: object) -> SearchPage:
        descriptor = parse_media_name("Movie.A.2024.1080p.BluRay.mkv", total_size=4096)
        return SearchPage(
            site_id="mteam",
            page=1,
            items=tuple(
                CandidateMeta(
                    site_id="mteam",
                    torrent_id=str(index),
                    display_name="Movie.A.2024.1080p.BluRay.mkv",
                    descriptor=descriptor,
                    total_size=4096,
                )
                for index in range(4)
            ),
            has_more=False,
        )


def test_fetch_budget_limits_site_requests(tmp_path: Path) -> None:
    service, provider, source = _build(tmp_path)
    provider.adapter = _ManyHitsAdapter()
    provider.enabled_adapters = lambda: (  # type: ignore[method-assign]
        SimpleNamespace(site_id="mteam", adapter=provider.adapter),
    )

    result = asyncio.run(service.build_preview(source, ["mteam"]))

    # 每站最多召回 3 个（默认上限），但只给最像的 2 个取种
    assert len(result["candidates"]) == 3
    assert len(provider.adapter.fetch_calls) == 2


def test_plan_digest_binds_sites_strategy_and_dry_run(tmp_path: Path) -> None:
    service, _provider, source = _build(tmp_path)
    first = asyncio.run(service.build_preview(source, ["mteam"]))
    same = asyncio.run(service.build_preview(source, ["mteam"]))
    other_site = asyncio.run(service.build_preview(source, ["mteam", "other"]))
    other_strategy = asyncio.run(service.build_preview(source, ["mteam"], strategy="NAME_ONLY"))
    dry_run = asyncio.run(service.build_preview(source, ["mteam"], dry_run=True))

    assert first["plan_digest"] == same["plan_digest"]
    assert len({first["plan_digest"], other_site["plan_digest"]}) == 2
    assert len({first["plan_digest"], other_strategy["plan_digest"]}) == 2
    assert len({first["plan_digest"], dry_run["plan_digest"]}) == 2


class _MultiSizeAdapter(_FakeAdapter):
    def __init__(self, sizes: tuple[int | None, ...]) -> None:
        super().__init__()
        self._sizes = sizes

    async def search(self, query: object) -> SearchPage:
        descriptor = parse_media_name("Movie.A.2024.1080p.BluRay.mkv", total_size=4096)
        items = tuple(
            CandidateMeta(
                site_id="mteam",
                torrent_id=f"id-{size}",
                display_name=f"Movie.A.2024.1080p.BluRay.{size}",
                descriptor=descriptor,
                total_size=size,
            )
            for size in self._sizes
        )
        return SearchPage(site_id="mteam", page=1, items=items, has_more=False)


def _build_with_sizes(
    tmp_path: Path, sizes: tuple[int | None, ...]
) -> tuple[CrossSeedMatchingService, _MultiSizeAdapter, dict[str, Any]]:
    engine = create_sqlite_engine(tmp_path / "cross.sqlite3")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    adapter = _MultiSizeAdapter(sizes)
    provider = SimpleNamespace(
        adapter=adapter,
        enabled_adapters=lambda: (SimpleNamespace(site_id="mteam", adapter=adapter),),
    )
    service = CrossSeedMatchingService(factory, provider)
    source: dict[str, Any] = {
        "source_key": "abc",
        "name": "Movie.A.2024.1080p.BluRay.mkv",
        "size_bytes": 4096,
        "save_path": "/downloads/Movie.A.2024",
        "fingerprint": {"pieces_hash": None, "total_size": 4096},
    }
    return service, adapter, source


def test_size_mismatch_does_not_spend_fetch_budget(tmp_path: Path) -> None:
    service, adapter, source = _build_with_sizes(tmp_path, (8192, 4096, 16384))

    asyncio.run(service.build_preview(source, ["mteam"]))

    # 只有体积一致的候选值得取种；另外两个不花预算
    assert adapter.fetch_calls == ["id-4096"]


def test_unknown_candidate_size_still_gets_fetched(tmp_path: Path) -> None:
    service, adapter, source = _build_with_sizes(tmp_path, (None,))

    asyncio.run(service.build_preview(source, ["mteam"]))

    assert adapter.fetch_calls == ["id-None"]


def test_size_match_beyond_top_three_is_still_considered(tmp_path: Path) -> None:
    sizes = (8192, 16384, 32768, 65536, 4096)
    service, adapter, source = _build_with_sizes(tmp_path, sizes)

    result = asyncio.run(service.build_preview(source, ["mteam"]))

    # 同体积候选排在站点热度第 5 位时仍要进入候选并取种
    assert adapter.fetch_calls == ["id-4096"]
    assert any(item["remote_torrent_id"] == "id-4096" for item in result["candidates"])
