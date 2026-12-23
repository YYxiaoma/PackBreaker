from __future__ import annotations

import asyncio
from typing import Any

import httpx2
import pytest

from backend.app.application.publish import _DefaultNexusClient
from backend.app.infrastructure.adapters.publish_nexusphp import (
    NexusPhpPublishClient,
    parse_upload_page,
)
from backend.app.infrastructure.publish_precheck import evaluate_dupe
from backend.app.infrastructure.publish_site_rules import (
    build_dupe_search_filters,
    build_dupe_search_plans,
    build_publish_form_fields,
    standardize_publish_fields,
    standardize_source_params,
)
from backend.app.infrastructure.publish_sites import (
    builtin_config_codes,
    list_catalog,
    spec_for_code,
)


def _draft(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Some.Movie.2024.2160p.BluRay.REMUX.HEVC.TrueHD.7.1-FRDS",
        "subtitle": "sub title",
        "category": "movie",
        "resolution": "2160p",
        "medium": "Blu-ray",
        "video_codec": "HEVC",
        "audio_codec": "TrueHD",
        "source": "WEB-DL",
        "team": "",
        "tags": ["中字", "DIY"],
        "imdb": "https://www.imdb.com/title/tt1234567/",
        "douban": "https://movie.douban.com/subject/1234567/",
        "tmdb": "https://www.themoviedb.org/movie/99",
        "statement": "声明：允许转载",
        "media_info": "Overall bit rate : 20.0 Mb/s",
        "total_size": 100 * 1024**3,
    }
    base.update(overrides)
    return base


def test_catalog_loads_all_ptnexus_site_configs() -> None:
    codes = builtin_config_codes()
    assert len(codes) == 80
    specs = list_catalog()
    mapped = {spec.config_code for spec in specs if spec.config_code}
    # xyg 是 xingyunge 的历史重复配置，按 xingyunge 主配置收敛
    assert mapped == codes - {"xyg"}
    not_ready = {spec.code for spec in specs if not spec.adapter_ready}
    unconfigured = {spec.code for spec in specs if spec.config is None}
    assert len(unconfigured) == 60
    assert not_ready == unconfigured
    live_verified = {spec.code for spec in specs if spec.live_verified}
    assert live_verified == {
        "MTEAM",
        "ROUSI_PRO",
        "HXPT",
        "COLAPT",
        "YEMAPT",
        "ZHUQUE",
        "TJUPT",
    }
    configured_ready = [spec for spec in specs if spec.config_code and spec.adapter_ready]
    assert len(configured_ready) == 79
    for spec in configured_ready:
        config = spec.config
        assert config is not None
        assert config.code
        assert (
            config.form_fields
            or config.mappings
            or config.source_parsers
            or spec.platform != "nexusphp"
        )
    # 新补入的站点具备唯一展示名与档案
    assert spec_for_code("TTG") is not None
    assert spec_for_code("ZHUQUE") is not None
    assert spec_for_code("TTG").platform == "nexusphp"  # type: ignore[union-attr]


def test_standardize_publish_fields_maps_draft_values() -> None:
    spec = spec_for_code("AUDIENCES")
    assert spec is not None and spec.config is not None
    std = standardize_publish_fields(spec.config, _draft())
    assert std["type"] == "category.movie"
    assert std["medium"] == "medium.bluray"
    assert std["resolution"] == "resolution.r2160p"
    assert std["video_codec"] == "video.h265"
    assert std["audio_codec"] == "audio.truehd"
    assert std["source"] == "medium.webdl"
    assert std["team"] == "FRDS"
    assert std["tags"] == ["中字", "DIY"]


def test_build_form_fields_maps_core_and_hook_fields() -> None:
    audiences = spec_for_code("AUDIENCES")
    assert audiences is not None
    result = build_publish_form_fields(
        audiences,
        _draft(),
        description="简介正文",
        raw_description="简介正文",
        media_info="Overall bit rate : 20.0 Mb/s",
        poster_url="https://img/poster.jpg",
        image_urls=["https://img/1.jpg", "https://img/2.jpg"],
    )
    assert result.rejection is None
    assert result.fields["type"] == "401"
    assert result.fields["medium_sel"] == "14"  # Blu-ray 原盘 1 + DIY 标签 → 14
    assert result.fields["codec_sel"] == "6"
    assert result.fields["audiocodec_sel"] == "20"
    assert result.fields["standard_sel"] == "5"
    assert result.fields["tags[0]"] == "diy"
    assert result.fields["tags[1]"] == "zz"
    assert result.fields["douban_id"] == "1234567"
    assert "[Mediainfo]Overall bit rate : 20.0 Mb/s[/Mediainfo]" in result.fields["descr"]
    assert result.fields["uplver"] == "yes"
    assert "dburl" not in result.fields and "technical_info" not in result.fields

    ttg = spec_for_code("TTG")
    assert ttg is not None
    ttg_result = build_publish_form_fields(
        ttg,
        _draft(subtitle="[内封简繁字幕]", tags=["中字"]),
        description="简介",
    )
    assert ttg_result.fields["type"] == "109"
    assert ttg_result.fields["subtitle"] == "内封简繁字幕"
    assert ttg_result.fields["anonymity"] == "yes"
    assert ttg_result.fields["nodistr"] == "no"
    assert ttg_result.fields["imdb_c"] == "tt1234567"
    assert ttg_result.fields["douban_id"] == "1234567"
    assert "small_descr" not in ttg_result.fields

    ssd = spec_for_code("SPRING_SUNDAY")
    assert ssd is not None
    ssd_result = build_publish_form_fields(
        ssd,
        _draft(title="Some Movie 2024 2160p"),
        description="完整简介",
        raw_description="简介正文",
        media_info="MediaInfo",
        poster_url="https://img/p.jpg",
        image_urls=["https://img/1.jpg", "https://img/2.jpg"],
    )
    assert ssd_result.fields["name"] == "Some.Movie.2024.2160p"
    assert ssd_result.fields["descr"] == "简介正文"
    assert ssd_result.fields["url_poster"] == "https://img/p.jpg"
    assert ssd_result.fields["url_vimages"] == "https://img/1.jpg\nhttps://img/2.jpg"
    assert ssd_result.fields["Media_BDInfo"] == "MediaInfo"

    haidan = spec_for_code("HAIDAN")
    assert haidan is not None
    haidan_result = build_publish_form_fields(
        haidan,
        _draft(),
        description="简介",
        media_info="MediaInfo",
        image_urls=["https://img/1.jpg"],
    )
    assert haidan_result.fields["team_suffix"] == "FRDS"
    assert haidan_result.fields["preview-pics"] == "https://img/1.jpg"
    assert haidan_result.fields["nfo-string"] == "MediaInfo"
    assert haidan_result.fields["durl"].endswith("/1234567/")
    assert haidan_result.fields["tag_list[0]"]


def test_site_specific_hooks_and_restrictions() -> None:
    tccf = spec_for_code("TCCF")
    assert tccf is not None
    rejected = build_publish_form_fields(tccf, _draft(), description="简介")
    assert rejected.rejection and "纪录片" in rejected.rejection
    accepted = build_publish_form_fields(
        tccf,
        _draft(category="documentaries", medium="WEB-DL", resolution="1080p"),
        description="简介",
    )
    assert accepted.rejection is None
    assert accepted.fields["type"] == "624"

    ourbits = spec_for_code("OURBITS")
    assert ourbits is not None
    blocked = build_publish_form_fields(
        ourbits, _draft(medium="Remux", title="Movie 2024 2160p Remux"), description="简介"
    )
    assert blocked.rejection == "我堡禁止发布 Remux 资源"
    accepted = build_publish_form_fields(
        ourbits,
        _draft(
            title="Some.Movie.2024.1080p.WEB-DL.H264.AAC-FRDS",
            medium="WEB-DL",
            resolution="1080p",
            video_codec="H.264",
            audio_codec="AAC",
            source="美国",
            tags=["中字"],
        ),
        description="简介正文",
        media_info="MediaInfo",
        poster_url="https://img/p.jpg",
        image_urls=["https://img/1.jpg"],
    )
    assert accepted.rejection is None
    assert accepted.fields["type"] == "401"
    assert accepted.fields["movie_ename0day"] == "Some.Movie.2024.1080p.WEB-DL.H264.AAC-FRDS"
    assert accepted.fields["picture"] == "https://img/p.jpg"
    assert "url" in accepted.fields and "dburl" not in accepted.fields

    ssd_short = build_publish_form_fields(
        spec_for_code("SPRING_SUNDAY"),  # type: ignore[arg-type]
        _draft(tags=["短剧"]),
        description="简介",
    )
    assert ssd_short.rejection and "短剧" in ssd_short.rejection

    baozi = spec_for_code("BAOZI")
    assert baozi is not None
    baozi_result = build_publish_form_fields(
        baozi,
        _draft(medium="Blu-ray", headers="", tags=["DIY"]),
        description="简介",
    )
    assert baozi_result.fields["medium_sel[4]"] == "13"


def test_hdhome_and_pt52_hooks_and_index_placeholder() -> None:
    hdhome = spec_for_code("HDHOME")
    assert hdhome is not None
    result = build_publish_form_fields(
        hdhome,
        _draft(),
        description="简介",
        media_info="M",
        poster_url="https://img/p.jpg",
    )
    assert result.fields["type"] == "450"
    assert result.fields["source_sel"] == "@index:1"
    assert result.fields["processing_sel"] == "@index:1"
    assert result.fields["medium_sel"] == "@index:2"

    pt52 = spec_for_code("52PT")
    assert pt52 is not None
    pt52_result = build_publish_form_fields(
        pt52,
        _draft(
            title="Movie 2024 2160p BluRay Remux-PT52",
            medium="Remux",
            resolution="2160p",
            tags=["DIY", "国语"],
        ),
        description="简介",
    )
    assert pt52_result.fields["url"] == "https://www.imdb.com/title/tt1234567/"
    assert pt52_result.fields["medium_sel"] == "5"  # 4K UHD Remux
    assert pt52_result.fields["team_sel"] == "7"  # Remux 归重编码组


def test_dupe_search_plans_and_filters_follow_site_config() -> None:
    audiences = spec_for_code("AUDIENCES")
    assert audiences is not None and audiences.config is not None
    plans = build_dupe_search_plans(audiences, _draft(tags=["中字"]))
    assert len(plans) == 1
    plan = plans[0]
    assert plan.keyword == "1234567"
    assert plan.search_area == "2"
    assert plan.search_path == "torrents.php"
    assert plan.filters["cat401"] == "1"
    assert plan.filters["medium1"] == "1"
    assert plan.filters["standard5"] == "1"
    assert plan.filters["codec[]"] == "6"
    assert plan.filters["audiocodec[]"] == "20"

    hdhome = spec_for_code("HDHOME")
    assert hdhome is not None
    hdhome_plans = build_dupe_search_plans(hdhome, _draft(tags=["中字"]))
    assert len(hdhome_plans) == 1
    assert hdhome_plans[0].search_area == "4"
    # hdhome 的 medium/标准/编码是 @index 占位符，不应进入检索筛选
    assert hdhome_plans[0].filters == {"cat450": "1"}

    luckpt = spec_for_code("LUCKPT")
    assert luckpt is not None
    luck_plans = build_dupe_search_plans(luckpt, _draft())
    assert [plan.search_area for plan in luck_plans] == ["4", "0"]
    assert luck_plans[0].keyword == "tt1234567"
    assert luck_plans[1].keyword == "Some.Movie"

    ilolicon = spec_for_code("ILOLICON")
    assert ilolicon is not None and ilolicon.config is not None
    ilo_plans = build_dupe_search_plans(ilolicon, _draft(tags=["中字"]))
    assert ilo_plans[0].search_area == "9"
    assert ilo_plans[0].filters["cat"] == "405"
    assert ilo_plans[0].filters["medium"] == "1"

    wintersakura = spec_for_code("WINTERSAKURA")
    assert wintersakura is not None and wintersakura.config is not None
    winter_plans = build_dupe_search_plans(wintersakura, _draft())
    assert winter_plans[0].search_area == "4"
    assert winter_plans[0].filters == {"cat401": "1"}


def test_dupe_filters_skip_unconfigured_site() -> None:
    plain = spec_for_code("PTTIME")
    # PTTIME 未在 80 站配置中出现，退化为标题检索（不生成站点筛选）
    assert plain is not None and plain.config is None
    assert build_dupe_search_filters(plain, {}) == {}


def test_standardize_source_params_uses_site_labels() -> None:
    spec = spec_for_code("HHCLUB")
    assert spec is not None and spec.config is not None
    std = standardize_source_params(
        spec.config,
        {"类型": "电影", "媒介": "UHD Blu-ray", "视频编码": "HEVC/H265/x265", "处理": "美剧"},
    )
    assert std["type"] == "category.movie"
    assert std["medium"] == "medium.uhd_bluray"
    assert std["video_codec"] == "video.h265"


def test_submit_fields_resolves_index_marker_and_uses_upload_file_field() -> None:
    upload_html = """
    <html><body>
    <form action="takeupload.php" method="post" enctype="multipart/form-data">
      <input type="hidden" name="formhash" value="h1" />
      <select name="medium_sel">
        <option value="">请选择</option>
        <option value="1">Blu-ray</option>
        <option value="10">UHD Blu-ray</option>
      </select>
      <input type="file" name="file" />
    </form></body></html>
    """
    captured: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, text=upload_html, request=request)
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8", errors="replace")
        return httpx2.Response(302, headers={"Location": "details.php?id=77"}, request=request)

    hdhome = spec_for_code("HDHOME")
    assert hdhome is not None
    draft = _draft()
    built = build_publish_form_fields(hdhome, draft, description="简介")
    client = _DefaultNexusClient(
        base_url="https://site.example",
        cookie="c=1",
        timeout=5.0,
        spec=hdhome,
        form_fields=built.fields,
        transport=httpx2.MockTransport(handler),
    )
    outcome = asyncio.run(
        client.submit_upload(
            title=draft["title"],
            subtitle="",
            description="简介",
            category="movie",
            resolution="2160p",
            medium="Blu-ray",
            torrent_bytes=b"d4:infode",
            torrent_filename="movie.torrent",
        )
    )
    assert outcome.remote_url is not None and "details.php?id=77" in outcome.remote_url
    assert "takeupload.php" in captured["url"]
    body = captured["body"]
    assert 'name="medium_sel"' in body
    assert "\r\n\r\n10\r\n" in body
    assert 'name="file"' in body
    assert "formhash" in body


def test_search_torrents_accepts_site_search_path_and_filters() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200,
            text=(
                '<html><body><table class="torrents"><tr>'
                '<td><a href="details.php?id=12" title="Some Movie 2024">x</a></td>'
                "<td>12.5<br>GB</td></tr></table></body></html>"
            ),
            request=request,
        )

    client = NexusPhpPublishClient(
        base_url="https://site.example",
        cookie="c=1",
        transport=httpx2.MockTransport(handler),
    )
    candidates, url = asyncio.run(
        client.search_torrents(
            "1234567",
            search_area="9",
            search_area_param="sa",
            search_path="torrents.php",
            params={"cat401": "1", "medium": "1"},
        )
    )
    assert len(candidates) == 1
    request = seen[0]
    assert request.url.params.get("search") == "1234567"
    assert request.url.params.get("sa") == "9"
    assert request.url.params.get("cat401") == "1"
    assert request.url.params.get("medium") == "1"
    assert request.url.params.get("search_area") is None
    assert "search_area=9" not in url or request.url.params.get("sa") == "9"


def test_evaluate_dupe_external_id_and_site_filters() -> None:
    candidate = [
        {
            "torrent_id": "12",
            "title": "完全不同标题 2024",
            "size_bytes": 100 * 1024**3,
            "url": "https://site.example/details.php?id=12",
        }
    ]
    outcome = evaluate_dupe(
        title="Some Movie 2024 1080p",
        target_size=100 * 1024**3,
        candidates=candidate,
        external_id_search=True,
    )
    assert outcome.status == "BLOCK"
    assert outcome.code == "DUPE_SAME_CONTENT"
    plain = evaluate_dupe(
        title="Some Movie 2024 1080p",
        target_size=100 * 1024**3,
        candidates=candidate,
    )
    assert plain.status == "PASS"


def test_parse_upload_page_records_all_select_option_values() -> None:
    html = (
        '<form action="upload.php" method="post"><select name="type">'
        '<option value="">请选择</option><option value="401">电影</option>'
        '</select><input type="file" name="file"></form>'
    )
    form, _ = parse_upload_page(html)
    assert form is not None
    assert form.select_values["type"] == ("", "401")


@pytest.mark.parametrize(
    "code",
    sorted(spec.code for spec in list_catalog() if spec.config_code and spec.adapter_ready),
)
def test_configured_sites_build_without_error_for_basic_drafts(code: str) -> None:
    spec = spec_for_code(code)
    assert spec is not None and spec.config is not None
    result = build_publish_form_fields(
        spec,
        _draft(category="documentaries", medium="WEB-DL", resolution="1080p", tags=["中字"]),
        description="简介",
    )
    assert isinstance(result.fields, dict)
