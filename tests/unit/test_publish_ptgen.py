from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from backend.app.infrastructure.publish_ptgen import (
    MASKED_SECRET,
    QUOTA,
    build_candidates,
    build_node_url,
    check_ptgen_nodes,
    clean_search_title,
    compose_description,
    default_metadata_settings,
    extract_douban_id,
    extract_links_from_text,
    fetch_metadata,
    mask_metadata_settings,
    normalize_link,
    parse_format_content,
    parse_ptgen_body,
    query_ptgen,
    resolve_nodes,
    sanitize_url,
    search_douban_link,
    search_douban_result,
    unmask_metadata_settings,
    validate_metadata_config,
)


def _cfg(**overrides: Any) -> dict[str, Any]:
    cfg = default_metadata_settings()
    cfg.update(overrides)
    return cfg


def test_parse_format_content_extracts_poster_and_links() -> None:
    raw = (
        "[img]https://img.example/poster.jpg[/img]\n"
        "◎片　　名　奥本海默\n"
        "◎豆瓣链接　https://movie.douban.com/subject/35593344/\n"
        "◎IMDb链接　https://www.imdb.com/title/tt15398776/\n"
    )
    parsed = parse_format_content(raw)
    assert parsed.poster_url == "https://img.example/poster.jpg"
    assert "奥本海默" in parsed.intro
    assert "[img]" not in parsed.intro
    assert parsed.douban == "https://movie.douban.com/subject/35593344/"
    assert parsed.imdb == "https://www.imdb.com/title/tt15398776/"


def test_parse_ptgen_body_handles_json_text_and_errors() -> None:
    payload = json.dumps(
        {
            "success": True,
            "data": {
                "format": "[img]https://img.example/p.jpg[/img]\n◎片　　名　测试影片",
                "imdb": "tt1234567",
                "douban_link": "https://movie.douban.com/subject/1234567/",
            },
        },
        ensure_ascii=False,
    )
    fmt, imdb, douban, _tmdb = parse_ptgen_body(payload)
    assert "测试影片" in fmt
    assert imdb == "https://www.imdb.com/title/tt1234567/"
    assert douban == "https://movie.douban.com/subject/1234567/"
    # 纯文本响应
    text_fmt, _, _, _ = parse_ptgen_body("◎片　　名　纯文本\n剧情简介")
    assert "纯文本" in text_fmt
    # 业务失败
    with pytest.raises(ValueError, match="api failed"):
        parse_ptgen_body(json.dumps({"success": False, "message": "quota exceeded"}))
    with pytest.raises(ValueError, match="ret=403"):
        parse_ptgen_body(json.dumps({"ret": 403, "msg": "forbidden"}))
    with pytest.raises(ValueError, match="landing html"):
        parse_ptgen_body("<!doctype html><title>PT-Gen - generate PT descriptions</title>")
    with pytest.raises(ValueError, match="invalid response"):
        parse_ptgen_body("not a ptgen response")


def test_links_extraction_normalization_and_cleaning() -> None:
    links = extract_links_from_text(
        "Movie tt0133093 and https://movie.douban.com/subject/1291843/ "
        "plus https://www.themoviedb.org/tv/1399"
    )
    assert links["imdb"] == "https://www.imdb.com/title/tt0133093/"
    assert links["douban"] == "https://movie.douban.com/subject/1291843/"
    assert links["tmdb"] == "https://www.themoviedb.org/tv/1399"
    assert normalize_link("douban", "1291843") == "https://movie.douban.com/subject/1291843/"
    assert extract_douban_id("https://movie.douban.com/subject/35593344/?from=x") == "35593344"
    assert clean_search_title("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv") == "The Matrix"
    assert clean_search_title("[字幕组] 流浪地球2 2023 2160p WEB-DL") == "流浪地球2"


def test_node_candidates_follow_order_and_tokens() -> None:
    cfg = _cfg()
    cfg["tokens"]["cspt_ptgen_token"] = "tok-123456"
    cfg["custom_nodes"] = [
        {
            "id": "mypt",
            "name": "我的 PTGen",
            "url_template": "https://pt.example.com/api?key={token}&url={url}",
            "token": "secret-token",
            "enabled": True,
            "method": "POST",
        }
    ]
    cfg["nodes"] = [
        {"id": "cspt", "enabled": True},
        {"id": "mypt", "enabled": True},
        {"id": "doubaninfo", "enabled": False},
        {"id": "ptnexus_workers", "enabled": False},
        {"id": "tju", "enabled": True},
        {"id": "homeqian", "enabled": False},
        {"id": "iyuu", "enabled": False},
    ]
    links = {"douban": "https://movie.douban.com/subject/35593344/"}
    candidates = build_candidates(links, cfg)
    ids = [item.node_id for item in candidates]
    assert ids == ["cspt", "mypt", "tju"]
    assert "tok-123456" in candidates[0].url
    assert candidates[1].url.startswith("https://pt.example.com/api?key=secret-token&url=")
    assert candidates[1].methods == ("POST",)
    assert "35593344" in candidates[2].url


def test_doubaninfo_requires_key_and_legacy_ptgen_url_appended() -> None:
    cfg = _cfg()
    cfg["nodes"] = [
        {"id": "cspt", "enabled": False},
        {"id": "doubaninfo", "enabled": True},
        {"id": "ptnexus_workers", "enabled": False},
        {"id": "tju", "enabled": False},
        {"id": "homeqian", "enabled": False},
        {"id": "iyuu", "enabled": False},
    ]
    links = {"douban": "https://movie.douban.com/subject/1234567/"}
    assert build_candidates(links, cfg) == []
    cfg["tokens"]["doubaninfo_appkey"] = "appkey"
    cfg["ptgen_url"] = "https://legacy.example.com/ptgen"
    candidates = build_candidates(links, cfg)
    assert [item.node_id for item in candidates] == ["doubaninfo", "legacy"]
    assert "douban=1" in candidates[0].url
    assert "url=https%3A%2F%2Fmovie.douban.com" in candidates[1].url
    assert cfg["ptgen_url"] and candidates[1].url.startswith(
        "https://legacy.example.com/ptgen?url="
    )


def test_quota_window_and_day_reset() -> None:
    quota = type(QUOTA)()
    base = datetime(2026, 1, 1, 2, 0, 0, tzinfo=UTC)  # 北京时间 10:00
    assert quota.take("doubaninfo", 2, 10, now=base)[0] is True
    assert quota.take("doubaninfo", 2, 10, now=base + timedelta(seconds=10))[0] is True
    ok, reason = quota.take("doubaninfo", 2, 10, now=base + timedelta(seconds=20))
    assert ok is False and "每分钟" in reason
    ok, _ = quota.take("doubaninfo", 2, 10, now=base + timedelta(seconds=61))
    assert ok is True
    # 当天用尽（配额 3）后跨北京时间自然日重置
    for _ in range(3):
        quota.take("other", 0, 3, now=base + timedelta(minutes=5))
    assert quota.take("other", 0, 3, now=base + timedelta(minutes=6))[0] is False
    next_day = base + timedelta(hours=15)  # 北京时间次日 01:00
    assert quota.take("other", 0, 3, now=next_day)[0] is True


def test_mask_and_unmask_metadata_secrets() -> None:
    settings = {
        "metadata": _cfg(),
    }
    settings["metadata"]["tokens"] = {"cspt_ptgen_token": "real-token", "doubaninfo_appkey": ""}
    settings["metadata"]["custom_nodes"] = [
        {
            "id": "mypt",
            "name": "mine",
            "url_template": "https://x/{url}",
            "token": "abc",
            "enabled": True,
        }
    ]
    masked = mask_metadata_settings(settings)
    assert masked["metadata"]["tokens"]["cspt_ptgen_token"] == MASKED_SECRET
    assert masked["metadata"]["tokens"]["doubaninfo_appkey"] == ""
    assert masked["metadata"]["custom_nodes"][0]["token"] == MASKED_SECRET
    incoming = {
        "metadata": {
            **masked["metadata"],
            "tokens": {"cspt_ptgen_token": MASKED_SECRET, "doubaninfo_appkey": "new-key"},
            "custom_nodes": [
                {
                    "id": "mypt",
                    "name": "mine",
                    "url_template": "https://x/{url}",
                    "token": MASKED_SECRET,
                    "enabled": True,
                },
                {
                    "id": "brand-new",
                    "name": "new",
                    "url_template": "https://y/{url}",
                    "token": MASKED_SECRET,
                    "enabled": True,
                },
            ],
        }
    }
    restored = unmask_metadata_settings(incoming, settings)
    assert restored["metadata"]["tokens"]["cspt_ptgen_token"] == "real-token"
    assert restored["metadata"]["tokens"]["doubaninfo_appkey"] == "new-key"
    assert restored["metadata"]["custom_nodes"][0]["token"] == "abc"
    assert restored["metadata"]["custom_nodes"][1]["token"] == ""


def test_sanitize_url_masks_cspt_token_and_query_secrets() -> None:
    masked = sanitize_url("https://cspt.top/api/ptgen/query/supersecrettoken?url=https%3A%2F%2Fx")
    assert "supersecrettoken" not in masked
    assert "sup***ken" in masked
    masked2 = sanitize_url(
        "https://doubaninfo.com/api/v1_douban.php?key=secretkey&url=https%3A%2F%2Fx&douban=1"
    )
    assert "secretkey" not in masked2
    assert "key=***" in masked2


def test_validate_metadata_config_rejects_bad_values() -> None:
    validate_metadata_config(default_metadata_settings())
    with pytest.raises(ValueError, match="超时"):
        validate_metadata_config({**_cfg(), "timeout_seconds": 1})
    with pytest.raises(ValueError, match="冲突"):
        validate_metadata_config(
            {
                **_cfg(),
                "custom_nodes": [
                    {"id": "cspt", "url_template": "https://x/{url}"},
                ],
            }
        )
    with pytest.raises(ValueError, match="URL 模板"):
        validate_metadata_config(
            {**_cfg(), "custom_nodes": [{"id": "abc", "url_template": "ftp://x"}]}
        )


def test_query_ptgen_falls_back_to_next_node() -> None:
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        if "cspt.top" in str(request.url):
            return httpx2.Response(502, text="bad gateway")
        return httpx2.Response(
            200,
            json={
                "success": True,
                "data": {
                    "format": "[img]https://img.example/p.jpg[/img]\n◎片　　名　测试\n剧情简介",
                    "imdb": "tt1234567",
                },
            },
        )

    cfg = _cfg(
        max_retries=0,
        tokens={"cspt_ptgen_token": "token-abc", "doubaninfo_appkey": ""},
        nodes=[
            {"id": "cspt", "enabled": True},
            {"id": "mypt", "enabled": True},
            {"id": "doubaninfo", "enabled": False},
            {"id": "ptnexus_workers", "enabled": False},
            {"id": "tju", "enabled": False},
            {"id": "homeqian", "enabled": False},
            {"id": "iyuu", "enabled": False},
        ],
        custom_nodes=[
            {
                "id": "mypt",
                "name": "我的节点",
                "url_template": "https://mypt.example.com/q?url={url}",
                "enabled": True,
            }
        ],
    )
    result = asyncio.run(
        query_ptgen(
            {"douban": "https://movie.douban.com/subject/1234567/"},
            cfg,
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.ok is True
    assert result.node_id == "mypt"
    assert result.poster_url == "https://img.example/p.jpg"
    assert "剧情简介" in result.intro
    assert result.links["imdb"] == "https://www.imdb.com/title/tt1234567/"
    assert result.links["douban"] == "https://movie.douban.com/subject/1234567/"
    assert len(calls) == 2


def test_fetch_metadata_searches_douban_then_queries_ptgen() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        if host == "movie.douban.com":
            return httpx2.Response(
                200,
                json=[
                    {
                        "id": "35593344",
                        "title": "奥本海默",
                        "year": "2023",
                        "sub_title": "Oppenheimer",
                    },
                    {"id": "999", "title": "其他电影", "year": "2023"},
                ],
            )
        assert host == "mypt.example.com"
        assert "35593344" in str(request.url)
        return httpx2.Response(
            200,
            json={
                "format": "◎片　　名　奥本海默\n◎简　　介　传记电影",
                "douban": "https://movie.douban.com/subject/35593344/",
            },
        )

    cfg = _cfg(
        max_retries=0,
        nodes=[
            {"id": "mypt", "enabled": True},
            {"id": "cspt", "enabled": False},
            {"id": "doubaninfo", "enabled": False},
            {"id": "ptnexus_workers", "enabled": False},
            {"id": "tju", "enabled": False},
            {"id": "homeqian", "enabled": False},
            {"id": "iyuu", "enabled": False},
        ],
        custom_nodes=[
            {
                "id": "mypt",
                "name": "我的节点",
                "url_template": "https://mypt.example.com/q?url={url}",
                "enabled": True,
            }
        ],
    )
    result = asyncio.run(
        fetch_metadata(
            "奥本海默.2023.1080p.BluRay.mkv",
            links={},
            metadata_cfg=cfg,
            source_text="Oppenheimer 2023",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.status == "OK"
    assert result.links["douban"] == "https://movie.douban.com/subject/35593344/"
    assert "传记电影" in result.intro
    assert result.node_id == "mypt"


def test_fetch_metadata_without_enabled_nodes_does_not_call_network() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:  # pragma: no cover - 不应被调用
        raise AssertionError(f"unexpected request {request.url}")

    disabled_nodes = [
        {"id": "cspt", "enabled": False},
        {"id": "doubaninfo", "enabled": False},
        {"id": "ptnexus_workers", "enabled": False},
        {"id": "tju", "enabled": False},
        {"id": "homeqian", "enabled": False},
        {"id": "iyuu", "enabled": False},
    ]
    result = asyncio.run(
        fetch_metadata(
            "奥本海默 2023",
            links={"douban": "https://movie.douban.com/subject/35593344/"},
            metadata_cfg=_cfg(nodes=disabled_nodes),
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.status == "FAILED"
    assert "未启用" in result.message


def test_search_douban_link_matches_year() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "movie.douban.com"
        return httpx2.Response(
            200,
            json=[
                {"id": "111", "title": "流浪地球", "year": "2019"},
                {"id": "222", "title": "流浪地球2", "year": "2023"},
            ],
        )

    link = asyncio.run(
        search_douban_link(
            "流浪地球2.2023.2160p.WEB-DL",
            year="2023",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert link == "https://movie.douban.com/subject/222/"
    assert compose_description("【简介】正文", "说明") == "【简介】正文\n\n说明"
    assert compose_description("", "说明") == "说明"


def test_search_douban_link_falls_back_to_bracket_chinese_title() -> None:
    queries: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        query = request.url.params.get("q", "")
        queries.append(query)
        if query != "欢迎来龙餐馆":
            return httpx2.Response(
                200,
                json=[{"id": "35811064", "title": "欢迎来龙餐馆", "year": "2026"}],
            )
        return httpx2.Response(
            200,
            json=[{"id": "35811064", "title": "欢迎来龙餐馆", "year": "2026"}],
        )

    link = asyncio.run(
        search_douban_link(
            "[欢迎来龙餐馆].Once.Upon.a.Time.in.the.Middle.East.2026.2160p.WEB-DL",
            year="2026",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert link == "https://movie.douban.com/subject/35811064/"
    assert queries == ["Once Upon a Time in the Middle East", "欢迎来龙餐馆"]


def test_check_ptgen_nodes_reports_status_and_masks_tokens() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if "cspt.top" in str(request.url):
            return httpx2.Response(
                200,
                json={
                    "format": "◎片　　名　奥本海默\n◎简　　介　内容",
                    "douban": "https://movie.douban.com/subject/35593344/",
                },
            )
        if "doubaninfo.com" in str(request.url):
            return httpx2.Response(500, text="quota exceeded")
        return httpx2.Response(404, text="not found")

    cfg = _cfg(
        timeout_seconds=5,
        tokens={"cspt_ptgen_token": "tok-123456", "doubaninfo_appkey": "appkey-123456"},
        nodes=[
            {"id": "cspt", "enabled": True},
            {"id": "doubaninfo", "enabled": True},
            {"id": "ptnexus_workers", "enabled": False},
            {"id": "tju", "enabled": False},
            {"id": "homeqian", "enabled": False},
            {"id": "iyuu", "enabled": False},
        ],
    )
    report = asyncio.run(
        check_ptgen_nodes("35593344", cfg, transport=httpx2.MockTransport(handler))
    )
    assert report["douban_id"] == "35593344"
    assert report["success_count"] == 1
    by_id = {item["id"]: item for item in report["results"]}
    assert by_id["cspt"]["status"] == "success"
    assert by_id["cspt"]["format_length"] > 0
    assert "tok-123456" not in by_id["cspt"]["url"]
    assert by_id["doubaninfo"]["status"] == "failed"
    assert "appkey-123456" not in by_id["doubaninfo"]["url"]
    assert by_id["ptnexus_workers"]["status"] == "failed"
    assert by_id["homeqian"]["status"] == "failed"


def test_resolve_nodes_respects_order_and_unknown_ids() -> None:
    cfg = _cfg(
        nodes=[
            {"id": "homeqian", "enabled": True},
            {"id": "ghost", "enabled": True},
            {"id": "cspt", "enabled": False},
        ]
    )
    nodes = resolve_nodes(cfg)
    ids = [node.id for node in nodes]
    assert ids[0] == "homeqian"
    assert "ghost" not in ids
    assert set(ids) == {"cspt", "doubaninfo", "ptnexus_workers", "tju", "homeqian", "iyuu"}
    homeqian = nodes[0]
    url, reason = build_node_url(homeqian, "https://movie.douban.com/subject/123/", {}, {})
    assert url.startswith("https://ptgen.homeqian.top/?url=") and reason == ""


def test_clean_search_title_strips_season_episode_tokens() -> None:
    assert clean_search_title("Show.Name.S01E03.2024.1080p.WEB-DL.x265-GROUP") == "Show Name"


def test_search_douban_html_fallback_handles_english_title_and_poster() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "movie.douban.com":
            return httpx2.Response(200, json=[])
        assert request.url.host == "search.douban.com"
        payload = {
            "items": [
                {
                    "id": "25801066",
                    "title": "西游伏妖篇\u200e (2017)",
                    "abstract_2": "周星驰 徐克",
                    "cover_url": "https://img.example/journey.jpg",
                },
                {"id": "999", "title": "其他电影 (2018)"},
            ]
        }
        return httpx2.Response(
            200,
            text=f"<script>window.__DATA__ = {json.dumps(payload)};</script>",
        )

    result = asyncio.run(
        search_douban_result(
            "Journey.to.West.Demons.Strike.Back.2017.1080p.BluRay.x265",
            year="2017",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.link == "https://movie.douban.com/subject/25801066/"
    assert result.title == "西游伏妖篇"
    assert result.poster_url == "https://img.example/journey.jpg"


def test_search_douban_html_fallback_accepts_imdb_query_first_hit() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "movie.douban.com":
            return httpx2.Response(200, json=[])
        assert request.url.host == "search.douban.com"
        payload = {"items": [{"id": "25801066", "title": "西游伏妖篇 (2017)"}]}
        return httpx2.Response(
            200,
            text=f"<script>window.__DATA__ = {json.dumps(payload)};</script>",
        )

    result = asyncio.run(
        search_douban_result(
            "tt5273624",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.link == "https://movie.douban.com/subject/25801066/"


def test_fetch_metadata_resolves_imdb_to_douban_with_poster_fallback() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        host = request.url.host
        if host == "movie.douban.com":
            assert request.url.params.get("q") == "tt5273624"
            return httpx2.Response(200, json=[])
        if host == "search.douban.com":
            assert request.url.params.get("search_text") == "tt5273624"
            payload = {
                "items": [
                    {
                        "id": "25801066",
                        "title": "西游伏妖篇 (2017)",
                        "cover_url": "https://img.example/journey.jpg",
                    }
                ]
            }
            return httpx2.Response(
                200,
                text=f"<script>window.__DATA__ = {json.dumps(payload)};</script>",
            )
        assert host == "mypt.example.com"
        assert "25801066" in str(request.url)
        return httpx2.Response(
            200,
            json={
                "format": "❁ 片　　名:　西游伏妖篇\n❁ 年　　代:　2017",
                "douban": "https://movie.douban.com/subject/25801066/",
            },
        )

    cfg = _cfg(
        max_retries=0,
        nodes=[
            {"id": "mypt", "enabled": True},
            {"id": "cspt", "enabled": False},
            {"id": "doubaninfo", "enabled": False},
            {"id": "ptnexus_workers", "enabled": False},
            {"id": "tju", "enabled": False},
            {"id": "homeqian", "enabled": False},
            {"id": "iyuu", "enabled": False},
        ],
        custom_nodes=[
            {
                "id": "mypt",
                "name": "我的节点",
                "url_template": "https://mypt.example.com/q?url={url}",
                "enabled": True,
            }
        ],
    )
    result = asyncio.run(
        fetch_metadata(
            "Journey to West Demons Strike Back 2017 1080p Blu-ray",
            links={"imdb": "https://www.imdb.com/title/tt5273624/"},
            metadata_cfg=cfg,
            source_text="Journey.to.West.Demons.Strike.Back.2017",
            transport=httpx2.MockTransport(handler),
        )
    )
    assert result.status == "OK"
    assert result.links["douban"] == "https://movie.douban.com/subject/25801066/"
    assert result.poster_url == "https://img.example/journey.jpg"
    assert "西游伏妖篇" in result.intro
