"""跨站辅种：站点侧开放接口 provider（真实契约）。

- NexusPHP 1.8.5+（HDTime 实测）：`?passkey=` + body `pieces_hash` +
  响应 `ret=0, data={hash: torrent_id}`；
- YemaPT 官方 OpenAPI：`Authorization` 原值 + body `piecesHashList` +
  响应 `success=true, data={hash: torrent_id}`。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2

from backend.app.application.cross_seeding_index import (
    SiteApiProvider,
    load_site_api_providers,
)
from backend.app.application.secrets import SecretStore
from backend.app.domain.cross_seeding_index import PiecesHashIndexError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import CrossSeedIndexProvider, Site
from backend.app.infrastructure.security import SecretCipher

_SOURCE = "aa" * 20
_PIECES = "bb" * 20
_SITE_ID = "11111111-1111-1111-1111-111111111111"
_SITE_NO_PATH = "22222222-2222-2222-2222-222222222222"
_SITE_DISABLED = "33333333-3333-3333-3333-333333333333"


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def _transport(
    status: int,
    body: dict[str, Any],
    captured: list[httpx2.Request] | None = None,
) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if captured is not None:
            captured.append(request)
        return httpx2.Response(status, json=body)

    return httpx2.MockTransport(handler)


def _provider(**kwargs: Any) -> SiteApiProvider:
    params: dict[str, Any] = {
        "site_key": _SITE_ID,
        "base_url": "https://site.example",
        "api_path": "/api/pieces-hash",
        "credential": "cookie-value",
        "credential_kind": "COOKIE",
        "passkey": "a" * 32,
        "hash_map": {_SOURCE: _PIECES},
    }
    params.update(kwargs)
    return SiteApiProvider(**params)


def test_nexusphp_real_contract() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        transport=_transport(
            200,
            {"ret": 0, "msg": "torrent.querybypieceshash", "data": {_PIECES: 8123}},
            captured,
        )
    )

    outcome = _run(provider.lookup([_SOURCE.upper(), "  "]))

    assert outcome.error_code is None
    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/api/pieces-hash"
    assert request.url.params["passkey"] == "a" * 32
    assert request.headers["cookie"] == "cookie-value"
    assert json.loads(request.content) == {"pieces_hash": [_PIECES]}
    assert len(outcome.hits) == 1
    hit = outcome.hits[0]
    assert hit.source_hash == _SOURCE
    assert hit.site_key == _SITE_ID
    assert hit.remote_torrent_id == "8123"
    assert hit.provider_key == _SITE_ID


def test_nexusphp_business_failure_is_not_a_hit() -> None:
    provider = _provider(
        transport=_transport(200, {"ret": -1, "msg": "Unauthenticated.", "data": {}})
    )
    outcome = _run(provider.lookup([_SOURCE]))
    assert outcome.hits == ()
    assert outcome.error_code is None


def test_nexusphp_requires_passkey() -> None:
    try:
        _provider(passkey=None)
    except ValueError as exc:
        assert "passkey" in str(exc)
    else:
        raise AssertionError("缺少 passkey 时应拒绝装配")


def test_yemapt_real_contract() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        api_style="YEMAPT",
        credential="raw-api-key",
        credential_kind="API_KEY",
        api_path="/openApi/torrent/fetchTorrentIdWithPiecesHash.json",
        passkey=None,
        transport=_transport(
            200, {"success": True, "showType": 0, "data": {_PIECES: 42}}, captured
        ),
    )

    outcome = _run(provider.lookup([_SOURCE]))

    request = captured[0]
    assert request.headers["authorization"] == "raw-api-key"
    assert "passkey" not in request.url.params
    assert json.loads(request.content) == {"piecesHashList": [_PIECES]}
    assert [hit.remote_torrent_id for hit in outcome.hits] == ["42"]


def test_yemapt_auth_failure_is_not_a_hit() -> None:
    provider = _provider(
        api_style="YEMAPT",
        credential="bad",
        credential_kind="API_KEY",
        passkey=None,
        transport=_transport(
            200, {"success": False, "errorCode": 403, "errorMessage": "need api auth"}
        ),
    )
    assert _run(provider.lookup([_SOURCE])).hits == ()


def test_lookup_maps_http_errors() -> None:
    unauthorized = _provider(transport=_transport(401, {}))
    assert (
        _run(unauthorized.lookup([_SOURCE])).error_code == PiecesHashIndexError.TOKEN_INVALID.value
    )
    limited = _provider(transport=_transport(429, {}))
    assert _run(limited.lookup([_SOURCE])).error_code == PiecesHashIndexError.RATE_LIMITED.value


def test_batch_is_clamped() -> None:
    captured: list[httpx2.Request] = []
    provider = _provider(
        hash_map=None,
        batch_size=500,
        transport=_transport(200, {"ret": 0, "data": {}}, captured),
    )
    _run(provider.lookup([f"{index:040x}" for index in range(150)]))
    assert provider.batch_size == 100
    assert len(json.loads(captured[0].content)["pieces_hash"]) == 100


def test_probe_reports_unavailable_on_network_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom", request=request)

    provider = _provider(hash_map=None, transport=httpx2.MockTransport(handler))
    count, error = _run(provider.probe())
    assert count == 0
    assert error == PiecesHashIndexError.UNAVAILABLE.value


def _site_fixtures(tmp_path: Path) -> tuple[Any, SecretStore, dict[str, str]]:
    engine = create_sqlite_engine(tmp_path / "site-api.db")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    secrets = SecretStore(factory, SecretCipher(b"0" * 32))
    passkeys: dict[str, str] = {}
    with factory() as session:
        for site_id, name in (
            (_SITE_ID, "HDTime"),
            (_SITE_NO_PATH, "缺路径站"),
            (_SITE_DISABLED, "已停用站"),
        ):
            cookie_id = secrets.put_in_session(session, kind="SITE_COOKIE", value=b"cookie")
            passkey_id = secrets.put_in_session(session, kind="SITE_API_KEY", value=b"a" * 32)
            passkeys[site_id] = passkey_id
            session.add(
                Site(
                    id=site_id,
                    name=name,
                    type="HDTIME",
                    base_url="https://site.example",
                    credential_kind="COOKIE",
                    secret_id=cookie_id,
                    enabled=True,
                )
            )
        session.commit()
    return factory, secrets, passkeys


def test_load_site_api_providers_requires_complete_rows(tmp_path: Path) -> None:
    factory, secrets, passkeys = _site_fixtures(tmp_path)
    with factory() as session:
        session.add(
            CrossSeedIndexProvider(
                id="provider-ok",
                kind="SITE_API",
                site_key=_SITE_ID,
                display_name="HDTime",
                enabled=True,
                secret_id=passkeys[_SITE_ID],
                settings={"api_path": "/api/pieces-hash", "api_style": "NEXUSPHP"},
                status="ENABLED",
            )
        )
        session.add(
            CrossSeedIndexProvider(
                id="provider-no-path",
                kind="SITE_API",
                site_key=_SITE_NO_PATH,
                display_name="缺路径",
                enabled=True,
                secret_id=passkeys[_SITE_NO_PATH],
                settings={},
                status="ENABLED",
            )
        )
        session.add(
            CrossSeedIndexProvider(
                id="provider-disabled",
                kind="SITE_API",
                site_key=_SITE_DISABLED,
                display_name="已停用",
                enabled=False,
                secret_id=passkeys[_SITE_DISABLED],
                settings={"api_path": "/api/pieces-hash"},
                status="DISABLED",
            )
        )
        session.commit()

    providers = load_site_api_providers(factory, secrets)
    assert [provider.key for provider in providers] == ["hdtime"]
