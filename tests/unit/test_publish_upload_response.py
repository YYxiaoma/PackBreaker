import asyncio
from collections.abc import Callable

import httpx2
import pytest

from backend.app.infrastructure.adapters.publish_nexusphp import (
    NexusPhpPublishClient,
    PublishSiteError,
    UploadFormSpec,
    _extract_upload_redirect,
)


def _client(
    handler: Callable[[httpx2.Request], httpx2.Response],
) -> NexusPhpPublishClient:
    return NexusPhpPublishClient(
        base_url="https://pterclub.net",
        cookie="session=redacted",
        timeout_seconds=5.0,
        transport=httpx2.MockTransport(handler),
    )


def _form() -> UploadFormSpec:
    return UploadFormSpec(action_url="takeupload.php", file_field="file")


def test_unrelated_detail_link_is_not_treated_as_success() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            text=(
                "<html><body><div class='error'>该种子已经存在</div>"
                '<a href="details.php?id=657910">Ne Zha 2 2025</a>'
                "</body></html>"
            ),
            request=request,
        )

    client = _client(handler)
    with pytest.raises(PublishSiteError) as caught:
        asyncio.run(
            client.submit_fields(
                form=_form(),
                fields={},
                torrent_bytes=b"d4:infode",
                torrent_filename="movie.torrent",
            )
        )
    assert caught.value.code == "PUBLISH_SITE_DUPLICATE"


def test_success_redirect_prefers_meta_refresh_target() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            text=(
                '<html><head><meta http-equiv="refresh" '
                'content="0;url=details.php?id=321&uploaded=1"></head>'
                '<body>发布成功 <a href="details.php?id=999">侧栏推荐</a></body></html>'
            ),
            request=request,
        )

    client = _client(handler)
    result = asyncio.run(
        client.submit_fields(
            form=_form(),
            fields={},
            torrent_bytes=b"d4:infode",
            torrent_filename="movie.torrent",
        )
    )
    assert result.remote_torrent_id == "321"
    assert result.remote_url == "https://pterclub.net/details.php?id=321"


def test_extract_redirect_ignores_random_body_detail_links() -> None:
    url, torrent_id = _extract_upload_redirect(
        "https://pterclub.net",
        "https://pterclub.net/upload.php",
        '<div>该种子已经存在</div><a href="details.php?id=657910">Ne Zha 2</a>',
    )
    assert url is None
    assert torrent_id is None


def test_extract_redirect_supports_js_location() -> None:
    url, torrent_id = _extract_upload_redirect(
        "https://pterclub.net",
        "https://pterclub.net/upload.php",
        '<script>window.location = "details.php?id=888&uploaded=1";</script>',
    )
    assert url == "https://pterclub.net/details.php?id=888"
    assert torrent_id == "888"
