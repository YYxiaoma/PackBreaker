from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from backend.app.infrastructure.adapters.publish_custom import CustomPublishClient
from backend.app.infrastructure.adapters.publish_nexusphp import PublishSiteError
from backend.app.infrastructure.publish_sites import spec_for_code


def _client(
    code: str,
    handler: Any,
    *,
    cookie: str = "api_key=secret",
    form_fields: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> CustomPublishClient:
    spec = spec_for_code(code)
    assert spec is not None
    return CustomPublishClient(
        platform=spec.platform,
        base_url=spec.base_url,
        cookie=cookie,
        config=spec.config.raw if spec.config is not None else None,
        form_fields=form_fields
        or {"name": "标题", "descr": "正文", "type": "movies", "technical_info": "General"},
        transport=httpx2.MockTransport(handler),
        idempotency_key=idempotency_key,
    )


SEVEN_CODES = ("MTEAM", "ROUSI_PRO", "HXPT", "COLAPT", "YEMAPT", "ZHUQUE", "TJUPT")

_FINAL_PATHS = {
    "MTEAM": "/api/torrent/createOredit",
    "ROUSI_PRO": "/api/v1/torrents",
    "HXPT": "/api/v1/torrents",
    "COLAPT": "/api/v1/automation/torrents/123/submit",
    "YEMAPT": "/api/torrent/addTorrent",
    "ZHUQUE": "/api/torrent/upload",
    "TJUPT": "/takeupload.php",
}


def _kwargs() -> dict[str, Any]:
    return {
        "title": "标题",
        "subtitle": "副标题",
        "description": "正文",
        "category": "movie",
        "resolution": "2160p",
        "medium": "Remux",
        "torrent_bytes": b"d8:announcee",
        "torrent_filename": "movie.torrent",
    }


@pytest.mark.asyncio
async def test_mteam_multipart_upload() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"data": {"id": 101}})

    result = await _client("MTEAM", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "101"
    assert result.remote_url == "https://kp.m-team.cc/detail/101"
    assert seen[0].url.path == "/api/torrent/createOredit"
    assert seen[0].headers["X-API-Key"] == "secret"
    assert b'name="file"' in seen[0].content
    assert b'name="category"' in seen[0].content
    assert b'name="videoCodec"' in seen[0].content


@pytest.mark.asyncio
async def test_rousi_session_and_upload() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/api/v1/session":
            return httpx2.Response(200, json={"csrf_token": "csrf-1"})
        return httpx2.Response(201, json={"id": 202})

    result = await _client("ROUSI_PRO", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "202"
    assert [request.url.path for request in seen] == ["/api/v1/session", "/api/v1/torrents"]
    assert seen[1].headers["X-CSRF-Token"] == "csrf-1"
    assert b'name="torrent_file"' in seen[1].content
    assert b'name="category_id"' in seen[1].content
    assert b'name="media_info"' in seen[1].content


@pytest.mark.asyncio
async def test_hxpt_uses_cookie_csrf_and_upload_path() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"code": 0, "data": {"id": 303}})

    result = await _client("HXPT", handler, cookie="session=abc; flux_csrf=csrf-2").submit_upload(
        **_kwargs()
    )
    assert result.remote_torrent_id == "303"
    assert seen[0].url.path == "/api/v1/torrents"
    assert seen[0].headers["x-csrf-token"] == "csrf-2"
    assert b'name="file"' in seen[0].content


@pytest.mark.asyncio
async def test_colapt_upload_raw_torrent_then_submit() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/api/v1/automation/torrents":
            return httpx2.Response(201, json={"id": 404, "revision": 3})
        return httpx2.Response(200, json={"id": 404, "detail_url": "https://colapt/t/404"})

    result = await _client("COLAPT", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "404"
    assert result.remote_url == "https://colapt/t/404"
    assert seen[0].headers["Content-Type"] == "application/x-bittorrent"
    assert seen[1].headers["Idempotency-Key"]
    payload = json.loads(seen[1].content)
    assert payload["expected_revision"] == 3
    assert payload["name"] == "标题"


@pytest.mark.asyncio
async def test_yemapt_multipart_upload() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"success": True, "data": {"id": 505}})

    result = await _client("YEMAPT", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "505"
    assert seen[0].url.path == "/api/torrent/addTorrent"
    assert b'name="torrent"' in seen[0].content


@pytest.mark.asyncio
async def test_zhuque_upload_with_security_key() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/api/user/getSecurityInfo":
            return httpx2.Response(200, json={"torrent_key": "zk-1"})
        return httpx2.Response(200, json={"id": 606, "detail_url": "/torrent/606"})

    result = await _client("ZHUQUE", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "606"
    assert result.remote_url is not None
    assert result.remote_url.endswith("/torrent/606")
    assert seen[-1].url.path == "/api/torrent/upload"
    assert seen[-1].headers["X-Torrent-Key"] == "zk-1"


@pytest.mark.asyncio
async def test_tjupt_custom_upload_form() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, text='<a href="details.php?id=707">ok</a>')

    result = await _client("TJUPT", handler).submit_upload(**_kwargs())
    assert result.remote_torrent_id == "707"
    assert seen[0].url.path == "/takeupload.php"
    assert b'name="file"' in seen[0].content


def test_custom_sites_are_ready() -> None:
    for code in ("MTEAM", "ROUSI_PRO", "HXPT", "COLAPT", "YEMAPT", "ZHUQUE", "TJUPT"):
        spec = spec_for_code(code)
        assert spec is not None
        assert spec.adapter_ready is True
        assert spec.live_verified is True
        assert spec.platform != "nexusphp"


@pytest.mark.parametrize("code", SEVEN_CODES)
@pytest.mark.parametrize(
    ("case", "expected_code", "unknown_result"),
    [
        ("duplicate", "PUBLISH_SITE_DUPLICATE", False),
        ("auth", "PUBLISH_SITE_AUTH_EXPIRED", False),
        ("captcha", "PUBLISH_SITE_CAPTCHA_REQUIRED", False),
        ("rejected", "PUBLISH_SITE_REJECTED", False),
        ("unknown", "PUBLISH_SITE_UNKNOWN_RESULT", True),
    ],
)
@pytest.mark.asyncio
async def test_custom_site_error_mapping(
    code: str, case: str, expected_code: str, unknown_result: bool
) -> None:
    def error_response() -> httpx2.Response:
        if case == "duplicate":
            return httpx2.Response(200, text="duplicate torrent")
        if case == "auth":
            return httpx2.Response(401, text="unauthorized")
        if case == "captcha":
            return httpx2.Response(200, text="captcha required")
        if case == "rejected":
            return httpx2.Response(400, text="invalid category")
        return httpx2.Response(503, text="gateway timeout")

    final_path = _FINAL_PATHS[code]

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if path == "/api/v1/session":
            return httpx2.Response(200, json={"csrf_token": "csrf"})
        if path == "/torrent/upload":
            return httpx2.Response(200, text="<html>upload</html>")
        if path == "/api/user/getSecurityInfo":
            return httpx2.Response(200, json={"torrent_key": "key"})
        if code == "COLAPT" and path == "/api/v1/automation/torrents":
            return httpx2.Response(201, json={"id": 123, "revision": 1})
        if path == final_path:
            return error_response()
        return httpx2.Response(200, json={"id": 999})

    with pytest.raises(PublishSiteError) as caught:
        await _client(code, handler).submit_upload(**_kwargs())
    assert caught.value.code == expected_code
    assert caught.value.unknown_result is unknown_result


@pytest.mark.asyncio
async def test_post_read_timeout_is_unknown_result_without_retry() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        raise httpx2.ReadTimeout("read timeout", request=request)

    with pytest.raises(PublishSiteError) as caught:
        await _client("MTEAM", handler).submit_upload(**_kwargs())
    assert calls == 1
    assert caught.value.code == "PUBLISH_SITE_UNKNOWN_RESULT"
    assert caught.value.unknown_result is True


@pytest.mark.asyncio
async def test_post_connect_error_is_unreachable_without_retry() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(PublishSiteError) as caught:
        await _client("MTEAM", handler).submit_upload(**_kwargs())
    assert calls == 1
    assert caught.value.code == "PUBLISH_SITE_UNREACHABLE"
    assert caught.value.unknown_result is False


@pytest.mark.asyncio
async def test_rousi_and_colapt_reuse_stable_idempotency_key() -> None:
    rousi_seen: list[httpx2.Request] = []
    colapt_seen: list[httpx2.Request] = []

    def rousi_handler(request: httpx2.Request) -> httpx2.Response:
        rousi_seen.append(request)
        if request.url.path == "/api/v1/session":
            return httpx2.Response(200, json={"csrf_token": "csrf"})
        return httpx2.Response(201, json={"id": 1})

    def colapt_handler(request: httpx2.Request) -> httpx2.Response:
        colapt_seen.append(request)
        if request.url.path == "/api/v1/automation/torrents":
            return httpx2.Response(201, json={"id": 1, "revision": 1})
        return httpx2.Response(200, json={"id": 1, "detail_url": "https://colapt/t/1"})

    for _ in range(2):
        await _client(
            "ROUSI_PRO", rousi_handler, idempotency_key="packbreaker-item-1"
        ).submit_upload(**_kwargs())
        await _client("COLAPT", colapt_handler, idempotency_key="packbreaker-item-1").submit_upload(
            **_kwargs()
        )
    rousi_posts = [r for r in rousi_seen if r.url.path == "/api/v1/torrents"]
    colapt_submits = [
        r for r in colapt_seen if r.url.path == "/api/v1/automation/torrents/1/submit"
    ]
    assert {r.headers["Idempotency-Key"] for r in rousi_posts} == {"packbreaker-item-1"}
    assert {r.headers["Idempotency-Key"] for r in colapt_submits} == {"packbreaker-item-1"}


def test_nexus_submit_exception_classification() -> None:
    from backend.app.infrastructure.adapters.publish_nexusphp import _exception_code

    unknown = _exception_code(httpx2.ReadError("reset"), submitted=True)
    assert unknown.code == "PUBLISH_SITE_UNKNOWN_RESULT"
    assert unknown.unknown_result is True
    unreachable = _exception_code(httpx2.ConnectError("refused"), submitted=True)
    assert unreachable.code == "PUBLISH_SITE_UNREACHABLE"
    get_timeout = _exception_code(httpx2.ReadTimeout("timeout"), submitted=False)
    assert get_timeout.code == "PUBLISH_SITE_UNKNOWN_RESULT"
