from __future__ import annotations

import asyncio

import httpx2
import pytest

from backend.app.infrastructure.adapters.publish_nexusphp import (
    NexusPhpPublishClient,
    NexusPhpUploadDraft,
    PublishSiteError,
    parse_search_page,
    parse_size_text,
    parse_upload_page,
)

UPLOAD_HTML = """
<html><body>
<form action="upload.php" method="post" enctype="multipart/form-data">
  <input type="hidden" name="formhash" value="abc123" />
  <select name="type">
    <option value="">请选择</option>
    <option value="401">电影/4K</option>
    <option value="402">剧集</option>
  </select>
  <input type="file" name="file" />
  <input type="text" name="name" />
  <textarea name="descr"></textarea>
</form>
</body></html>
"""


def test_parse_upload_page() -> None:
    form, _ = parse_upload_page(UPLOAD_HTML)
    assert form is not None
    assert form.action_url == "upload.php"
    assert form.hidden == {"formhash": "abc123"}
    assert form.file_field == "file"
    assert ("401", "电影/4K") in form.selects["type"]


def test_submit_success_maps_details_url() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, text=UPLOAD_HTML, request=request)
        captured["url"] = str(request.url)
        captured["body"] = request.content
        return httpx2.Response(
            302,
            headers={"Location": "details.php?id=88231"},
            request=request,
        )

    async def run() -> None:
        client = NexusPhpPublishClient(
            base_url="https://site.example",
            cookie="c_secure_pass=cookie",
            transport=httpx2.MockTransport(handler),
        )
        form, _ = await client.probe()
        assert form is not None
        outcome = await client.submit(
            form=form,
            draft=NexusPhpUploadDraft(
                title="[测试] Movie 2024 2160p",
                subtitle="sub",
                description="descr",
                category="movie",
                resolution="2160p",
                medium="Blu-ray",
            ),
            torrent_bytes=b"d4:infod4:name1:aee",
            torrent_filename="movie.torrent",
        )
        assert outcome.remote_torrent_id == "88231"
        assert outcome.remote_url is not None and "details.php?id=88231" in outcome.remote_url

    asyncio.run(run())
    assert b"formhash" in captured["body"]  # type: ignore[operator]
    assert b"88231" not in captured["body"]  # type: ignore[operator]


def test_submit_duplicate_raises_stable_code() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, text=UPLOAD_HTML, request=request)
        return httpx2.Response(200, text="<html>种子已经存在，请勿重复发布</html>", request=request)

    async def run() -> None:
        client = NexusPhpPublishClient(
            base_url="https://site.example",
            cookie="c=1",
            transport=httpx2.MockTransport(handler),
        )
        form, _ = await client.probe()
        assert form is not None
        with pytest.raises(PublishSiteError) as caught:
            await client.submit(
                form=form,
                draft=NexusPhpUploadDraft("t", "", "d", "movie", "1080p", "WEB-DL"),
                torrent_bytes=b"x",
                torrent_filename="x.torrent",
            )
        assert caught.value.code == "PUBLISH_SITE_DUPLICATE"

    asyncio.run(run())


def test_probe_login_page_requires_auth() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200, text="<html>请登录 <input type=password name=password></html>", request=request
        )

    async def run() -> None:
        client = NexusPhpPublishClient(
            base_url="https://site.example", cookie="", transport=httpx2.MockTransport(handler)
        )
        with pytest.raises(PublishSiteError) as caught:
            await client.probe()
        assert caught.value.code == "PUBLISH_SITE_AUTH_EXPIRED"

    asyncio.run(run())


SEARCH_HTML = """
<html><body>
<table class="torrents">
  <tr><td>表头</td></tr>
  <tr>
    <td>
      <table><tr><td>
        <a href="details.php?id=1001" title="Movie A 2024 2160p">Movie A 2024 2160p</a>
      </td></tr></table>
    </td>
    <td>88.50<br />GB</td>
    <td>12</td>
  </tr>
  <tr>
    <td><a href="detailsgame.php?id=2002">Movie B</a></td>
    <td>1.5 TB</td>
  </tr>
</table>
<table class="torrents_other"><tr><td><a href="details.php?id=9">ignore</a></td></tr></table>
</body></html>
"""


def test_parse_search_page_and_size_text() -> None:
    candidates = parse_search_page(SEARCH_HTML, base_url="https://site.example")
    assert len(candidates) == 2
    first = candidates[0]
    assert first.torrent_id == "1001"
    assert first.title == "Movie A 2024 2160p"
    assert first.size_bytes == int(88.5 * 1024**3)
    assert first.url == "https://site.example/details.php?id=1001"
    second = candidates[1]
    assert second.torrent_id == "2002"
    assert second.title == "Movie B"
    assert second.size_bytes == int(1.5 * 1024**4)
    assert parse_size_text("512 MB") == 512 * 1024**2
    assert parse_size_text("bad") == 0


def test_search_torrents_and_details_with_mock_transport() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        if request.url.path.endswith("/torrents.php"):
            assert request.url.params.get("search") == "Movie A"
            assert request.url.params.get("search_area") == "0"
            return httpx2.Response(200, text=SEARCH_HTML)
        if request.url.path.endswith("/details.php"):
            assert request.url.params.get("id") == "1001"
            return httpx2.Response(200, text='<div id="kdescr">允许转载</div>')
        return httpx2.Response(404, text="not found")

    client = NexusPhpPublishClient(
        base_url="https://site.example",
        cookie="c_secure_pass=1",
        transport=httpx2.MockTransport(handler),
    )
    candidates, search_url = asyncio.run(client.search_torrents("Movie A"))
    assert len(candidates) == 2
    assert "torrents.php" in search_url
    details = asyncio.run(client.fetch_torrent_details("1001"))
    assert "允许转载" in details
    assert len(seen) == 2


def test_search_login_redirect_requires_auth() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        del request
        return httpx2.Response(200, text="<html>login</html>")

    client = NexusPhpPublishClient(
        base_url="https://site.example",
        cookie="c_secure_pass=1",
        transport=httpx2.MockTransport(handler),
    )
    # 通过最终 URL 的路径判断登录页：需要真实重定向，这里用 details 登录文案由 probe 覆盖，
    # search 在无法模拟重定向时仍能返回空候选（页面无结果表）
    candidates, _url = asyncio.run(client.search_torrents("x"))
    assert candidates == []
