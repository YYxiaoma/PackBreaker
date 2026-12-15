"""跨站辅种：批量 hash 索引 provider 与服务。

IYUU 的对外查询键是源种子 info hash：先拿站点列表与 ``sid_sha1``，再按
200 个一批查询。用例覆盖这条链路、sid 映射过滤、稳定错误码、不跟随重定向，
以及落库的 TTL、负缓存、失效标记与单 provider 故障隔离。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx2
from sqlalchemy import select

from backend.app.application.cross_seeding_index import (
    HashIndexService,
    IyuuProvider,
    ProviderLookup,
)
from backend.app.domain.cross_seeding_index import HashHit, HashHitState, PiecesHashIndexError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import CrossSeedHashHit

_SOURCE = "aa" * 20
_TARGET = "bb" * 20


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def _transport(
    routes: dict[str, tuple[int, dict[str, Any]]],
    captured: list[httpx2.Request] | None = None,
) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if captured is not None:
            captured.append(request)
        status, body = routes.get(request.url.path, (404, {}))
        return httpx2.Response(status, json=body)

    return httpx2.MockTransport(handler)


def _sites_body() -> dict[str, Any]:
    return {
        "code": 0,
        "data": {
            "count": 2,
            "sites": [
                {"id": 1, "site": "mteam"},
                {"id": 9, "site": "unknown-site"},
            ],
        },
    }


def _index_body() -> dict[str, Any]:
    return {
        "code": 0,
        "data": [
            {
                "hash": _SOURCE,
                "torrent": [
                    {"sid": 1, "torrent_id": 7001, "info_hash": _TARGET},
                    {"sid": 9, "torrent_id": 2, "info_hash": _TARGET},
                ],
            }
        ],
    }


def _provider(
    routes: dict[str, tuple[int, dict[str, Any]]],
    captured: list[httpx2.Request] | None = None,
    **kwargs: Any,
) -> IyuuProvider:
    return IyuuProvider(
        "IYUU-TEST-TOKEN",
        min_interval_seconds=0,
        transport=_transport(routes, captured),
        **kwargs,
    )


def test_iyuu_provider_resolves_sid_then_queries_with_infohash() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        {
            "/reseed/sites": (200, _sites_body()),
            "/reseed/sites/reportExisting": (
                200,
                {"code": 0, "data": {"sid_sha1": "sid-hash"}, "msg": "ok"},
            ),
            "/reseed/index/index": (200, _index_body()),
        },
        captured,
        allowed_sites=["mteam"],
    )

    outcome = _run(provider.lookup([_SOURCE.upper(), "  "]))

    assert outcome.error_code is None
    paths = [request.url.path for request in captured]
    assert paths == ["/reseed/sites", "/reseed/sites/reportExisting", "/reseed/index/index"]

    report = captured[1]
    assert json.loads(report.content) == {"sid_list": [1]}

    query = captured[2]
    assert query.method == "POST"
    assert query.headers["Token"] == "IYUU-TEST-TOKEN"
    form = parse_qs(query.content.decode())
    # 查询键是 info hash 的 JSON 数组，且必须带 sid_sha1 与客户端版本
    assert json.loads(form["hash"][0]) == [_SOURCE]
    assert form["sid_sha1"][0] == "sid-hash"
    assert form["version"][0] == "8.3.24"

    # sid=1 映射到 mteam，sid=9 不在允许站点内被丢弃
    assert len(outcome.hits) == 1
    hit = outcome.hits[0]
    assert hit.source_hash == _SOURCE
    assert hit.site_key == "mteam"
    assert hit.remote_torrent_id == "7001"
    assert hit.provider_key == "iyuu"


def test_iyuu_provider_uses_explicit_sid_map_without_listing_sites() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        {
            "/reseed/sites/reportExisting": (
                200,
                {"code": 0, "data": {"sid_sha1": "sid-hash"}},
            ),
            "/reseed/index/index": (200, _index_body()),
        },
        captured,
        sid_map={"1": "mteam", "9": "ourbits"},
    )

    outcome = _run(provider.lookup([_SOURCE]))

    assert [request.url.path for request in captured] == [
        "/reseed/sites/reportExisting",
        "/reseed/index/index",
    ]
    assert json.loads(captured[0].content) == {"sid_list": [1, 9]}
    assert {hit.site_key for hit in outcome.hits} == {"mteam", "ourbits"}


def test_iyuu_provider_reports_invalid_token_and_rate_limit() -> None:
    invalid = _provider(
        {
            "/reseed/sites": (200, _sites_body()),
            "/reseed/sites/reportExisting": (
                401,
                {"code": 401, "msg": "token未注册，请先绑定推荐站点"},
            ),
        },
        sid_map={"1": "mteam"},
    )
    outcome = _run(invalid.lookup([_SOURCE]))
    assert outcome.error_code == PiecesHashIndexError.TOKEN_INVALID.value

    limited = _provider(
        {
            "/reseed/sites/reportExisting": (
                429,
                {"code": 429},
            ),
        },
        sid_map={"1": "mteam"},
    )
    outcome = _run(limited.lookup([_SOURCE]))
    assert outcome.error_code == PiecesHashIndexError.RATE_LIMITED.value


def test_iyuu_provider_does_not_follow_redirects() -> None:
    provider = _provider(
        {
            "/reseed/sites/reportExisting": (
                200,
                {"code": 0, "data": {"sid_sha1": "sid-hash"}},
            ),
            "/reseed/index/index": (302, {}),
        },
        sid_map={"1": "mteam"},
    )
    outcome = _run(provider.lookup([_SOURCE]))
    assert outcome.error_code == PiecesHashIndexError.UNAVAILABLE.value
    assert outcome.http_status == 302


def test_iyuu_provider_fails_closed_when_sid_unresolved() -> None:
    provider = _provider({}, allowed_sites=["mteam"])
    outcome = _run(provider.lookup([_SOURCE]))
    assert outcome.error_code == PiecesHashIndexError.UNAVAILABLE.value


def test_iyuu_provider_rejects_empty_token() -> None:
    try:
        IyuuProvider("   ")
    except ValueError as exc:
        assert "token" in str(exc).lower()
    else:  # pragma: no cover - 明确失败比静默降级更好
        raise AssertionError("空 token 应该被拒绝")


class _FakeProvider:
    key = "fake"

    def __init__(
        self,
        hits: list[HashHit] | None = None,
        *,
        batch_size: int = 2,
        error_code: str | None = None,
    ) -> None:
        self.hits = hits or []
        self.batch_size = batch_size
        self.error_code = error_code
        self.calls: list[list[str]] = []

    async def lookup(self, hashes: Any) -> ProviderLookup:
        batch = list(hashes)
        self.calls.append(batch)
        if self.error_code:
            return ProviderLookup(hits=(), error_code=self.error_code)
        return ProviderLookup(hits=tuple(hit for hit in self.hits if hit.source_hash in batch))


def _service(tmp_path: Path, providers: list[Any]) -> HashIndexService:
    engine = create_sqlite_engine(tmp_path / "hash-index.db")
    Base.metadata.create_all(engine)
    return HashIndexService(create_session_factory(engine), providers)


def _hit(source_hash: str, site: str, torrent_id: str) -> HashHit:
    return HashHit(
        source_hash=source_hash,
        site_key=site,
        remote_torrent_id=torrent_id,
        info_hash=None,
        provider_key="fake",
    )


def test_refresh_batches_and_persists_valid_and_miss(tmp_path: Path) -> None:
    hashes = [_SOURCE, "cc" * 20, "dd" * 20]
    provider = _FakeProvider([_hit(hashes[0], "mteam", "1")], batch_size=2)
    service = _service(tmp_path, [provider])

    summary = _run(service.refresh(hashes))

    assert summary["requested"] == 3
    assert summary["hits"] == 1
    # 3 个 hash、每批 2 → 两次请求
    assert len(provider.calls) == 2
    assert service.status()["valid_hits"] == 1
    assert [hit.remote_torrent_id for hit in service.lookup(hashes)] == ["1"]
    # 未命中的两个 hash 落负缓存
    with service._session_factory() as session:  # noqa: SLF001 - 断言落库状态
        states = session.scalars(select(CrossSeedHashHit.state)).all()
    assert sorted(states) == ["MISS", "MISS", "VALID"]


def test_lookup_filters_site_and_expired_hits(tmp_path: Path) -> None:
    provider = _FakeProvider(
        [
            _hit(_SOURCE, "mteam", "1"),
            _hit(_SOURCE, "pterclub", "2"),
        ]
    )
    service = _service(tmp_path, [provider])
    _run(service.refresh([_SOURCE]))

    assert len(service.lookup([_SOURCE])) == 2
    assert [hit.site_key for hit in service.lookup([_SOURCE], sites=["mteam"])] == ["mteam"]
    assert service.lookup([_SOURCE], sites=["ourbits"]) == []

    with service._session_factory() as session:  # noqa: SLF001
        row = session.scalars(select(CrossSeedHashHit)).first()
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    assert service.lookup([_SOURCE], sites=["mteam"]) == []


def test_mark_invalid_hides_hit_until_ttl(tmp_path: Path) -> None:
    service = _service(tmp_path, [_FakeProvider([_hit(_SOURCE, "mteam", "1")])])
    _run(service.refresh([_SOURCE]))

    assert service.mark(_SOURCE, "mteam", HashHitState.INVALID) == 1
    assert service.lookup([_SOURCE]) == []
    with service._session_factory() as session:  # noqa: SLF001
        row = session.scalars(select(CrossSeedHashHit)).first()
        assert row is not None and row.state == HashHitState.INVALID.value


def test_provider_failure_does_not_write_negative_cache(tmp_path: Path) -> None:
    provider = _FakeProvider(error_code=PiecesHashIndexError.RATE_LIMITED.value)
    service = _service(tmp_path, [provider])

    summary = _run(service.refresh([_SOURCE]))

    assert summary["providers"]["fake"]["error_code"] == (PiecesHashIndexError.RATE_LIMITED.value)
    with service._session_factory() as session:  # noqa: SLF001
        assert session.scalars(select(CrossSeedHashHit)).all() == []


def test_one_provider_failure_does_not_block_another(tmp_path: Path) -> None:
    broken = _FakeProvider(error_code=PiecesHashIndexError.UNAVAILABLE.value)
    broken.key = "broken"
    healthy = _FakeProvider([_hit(_SOURCE, "mteam", "9")])
    healthy.key = "healthy"
    service = _service(tmp_path, [broken, healthy])

    summary = _run(service.refresh([_SOURCE]))

    assert summary["providers"]["broken"]["error_code"] is not None
    assert summary["providers"]["healthy"]["hits"] == 1
    assert len(service.lookup([_SOURCE])) == 1


def test_same_site_keeps_multiple_torrents(tmp_path: Path) -> None:
    """同一源种子在同一站点可能对应多个种子，逐条保留交给 Piece 门裁决。"""

    provider = _FakeProvider(
        [_hit(_SOURCE, "ourbits", "320142"), _hit(_SOURCE, "ourbits", "288719")]
    )
    service = _service(tmp_path, [provider])

    _run(service.refresh([_SOURCE]))

    assert {hit.remote_torrent_id for hit in service.lookup([_SOURCE])} == {
        "320142",
        "288719",
    }


def test_disabled_index_returns_empty_summary(tmp_path: Path) -> None:
    service = _service(tmp_path, [])

    assert service.enabled is False
    assert _run(service.refresh([_SOURCE])) == {
        "requested": 1,
        "hits": 0,
        "providers": {},
    }
    assert service.lookup([_SOURCE]) == []


def test_iyuu_provider_maps_site_aliases_to_local_keys() -> None:
    """IYUU 的 pter / m-team 与本地 pterclub / mteam 不是同一个字符串。"""

    provider = _provider({}, sid_map={"1": "pter", "2": "m-team", "3": "hdtime"})
    assert provider._site_key_for("1") == "pterclub"  # noqa: SLF001 - 断言站点键解析
    assert provider._site_key_for("2") == "mteam"  # noqa: SLF001
    assert provider._site_key_for("3") == "hdtime"  # noqa: SLF001
