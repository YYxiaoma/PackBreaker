from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest

from backend.app.infrastructure.publish_image_host import (
    MASKED_SECRET,
    ImageHostError,
    compose_publish_description,
    extract_uploaded_url,
    mask_image_host_settings,
    normalize_pixhost_result,
    pixhost_direct_host,
    pixhost_upload_url,
    unmask_image_host_settings,
    upload_image_bytes,
    validate_image_host_config,
)
from backend.app.infrastructure.publish_image_host import (
    test_upload as run_test_upload,
)


def _cfg(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "provider": "pixhost",
        "pixhost_domain": "img2.pixhost.cc",
        "endpoint": "",
        "field_name": "file",
        "response_path": "",
        "auth_header": "Authorization",
        "auth_token": "",
        "timeout_seconds": 10,
        "max_retries": 0,
        "block_publish_on_failure": True,
    }
    config.update(overrides)
    return config


def test_pixhost_url_normalization() -> None:
    assert pixhost_direct_host("") == "img2.pixhost.cc"
    assert pixhost_direct_host("https://api.pixhost.cc/") == "img2.pixhost.cc"
    assert pixhost_upload_url("") == "https://api.pixhost.cc/images"
    assert pixhost_upload_url("img3.pixhost.to") == "https://api.pixhost.to/images"
    assert (
        normalize_pixhost_result("https://pixhost.to/show/123/abc.jpg")
        == "https://img2.pixhost.cc/images/123/abc.jpg"
    )
    assert (
        normalize_pixhost_result("https://img9.pixhost.to/images/9/x.png", "img3.pixhost.cc")
        == "https://img3.pixhost.cc/images/9/x.png"
    )


def test_upload_pixhost_and_normalize_show_url() -> None:
    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, json={"show_url": "https://pixhost.to/show/123/abc.jpg"})

    url = asyncio.run(
        upload_image_bytes(
            _cfg(),
            b"jpegdata",
            filename="shot.jpg",
            content_type="image/jpeg",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert url == "https://img2.pixhost.cc/images/123/abc.jpg"
    assert len(captured) == 1
    assert str(captured[0].url) == "https://api.pixhost.cc/images"
    assert b'name="img"' in captured[0].content
    assert b'name="content_type"' in captured[0].content


def test_upload_generic_with_auth_and_response_path() -> None:
    captured: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, json={"data": {"links": {"url": "https://img.example/a.png"}}})

    config = _cfg(
        provider="generic_http",
        endpoint="https://img.example/upload",
        field_name="image",
        response_path="data.links.url",
        auth_header="X-API-Key",
        auth_token="secret-token",
    )
    url = asyncio.run(
        upload_image_bytes(
            config,
            b"pngdata",
            filename="a.png",
            content_type="image/png",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert url == "https://img.example/a.png"
    assert captured[0].headers.get("x-api-key") == "secret-token"
    assert b'name="image"' in captured[0].content


def test_upload_errors_and_retry() -> None:
    calls = 0

    def bad_handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(400, text="bad image")

    with pytest.raises(ImageHostError, match="HTTP 400"):
        asyncio.run(
            upload_image_bytes(
                _cfg(provider="generic_http", endpoint="https://img.example/upload"),
                b"x",
                transport=httpx2.MockTransport(bad_handler),
            )
        )

    def flaky_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        del request
        calls += 1
        if calls == 1:
            return httpx2.Response(502, text="gateway")
        return httpx2.Response(200, json={"url": "https://img.example/retry.jpg"})

    url = asyncio.run(
        upload_image_bytes(
            _cfg(
                provider="generic_http",
                endpoint="https://img.example/upload",
                max_retries=1,
            ),
            b"x",
            transport=httpx2.MockTransport(flaky_handler),
        )
    )
    assert url == "https://img.example/retry.jpg"
    assert calls == 2


def test_extract_uploaded_url_plain_text_and_missing_path() -> None:
    assert extract_uploaded_url("https://img.example/plain.jpg") == "https://img.example/plain.jpg"
    with pytest.raises(ImageHostError, match="路径"):
        extract_uploaded_url('{"data": {}}', response_path="data.url")
    with pytest.raises(ImageHostError, match="未找到"):
        extract_uploaded_url('{"data": {}}')


def test_test_upload_none_and_success() -> None:
    none_result = asyncio.run(run_test_upload(_cfg(provider="none")))
    assert none_result["ok"] is False

    def handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(200, json={"show_url": "https://pixhost.to/show/1/test.png"})

    result = asyncio.run(run_test_upload(_cfg(), transport=httpx2.MockTransport(handler)))
    assert result["ok"] is True
    assert result["url"] == "https://img2.pixhost.cc/images/1/test.png"


def test_compose_description_and_settings_mask() -> None:
    text = compose_publish_description(
        "正文",
        image_urls=["https://img.example/1.jpg", "https://img.example/2.jpg"],
        poster_url="https://img.example/poster.jpg",
    )
    assert text.startswith("正文")
    assert text.count("[img]") == 3
    assert "[img]https://img.example/poster.jpg[/img]" in text
    again = compose_publish_description(
        text, image_urls=["https://img.example/1.jpg"], poster_url="https://img.example/poster.jpg"
    )
    assert again == text

    deduped = compose_publish_description(
        "正文\n感谢 FRDS 提供原盘\n感谢 FRDS 提供原盘\nThanks to the encoder",
        image_urls=[],
    )
    assert deduped.count("感谢 FRDS 提供原盘") == 1
    assert "Thanks to the encoder" in deduped

    settings = {"image_host": _cfg(auth_token="real-secret")}
    masked = mask_image_host_settings(settings)
    assert masked["image_host"]["auth_token"] == MASKED_SECRET
    restored = unmask_image_host_settings(masked, settings)
    assert restored["image_host"]["auth_token"] == "real-secret"
    validate_image_host_config(_cfg())
    with pytest.raises(ValueError, match="Provider"):
        validate_image_host_config(_cfg(provider="unknown"))
    with pytest.raises(ValueError, match="重试次数"):
        validate_image_host_config(_cfg(max_retries=9))
