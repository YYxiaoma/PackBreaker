from __future__ import annotations

from datetime import date

from backend.app.infrastructure.publish_precheck import (
    evaluate_dupe,
    evaluate_transfer_text,
    extract_kdescr_text,
    normalize_title,
    parse_size_tolerance,
    strip_release_group,
)


def test_extract_kdescr_text_div_td_and_missing() -> None:
    html_div = (
        '<html><body><div id="kdescr"><p>◎片名 测试</p>'
        "<div>[quote]禁转资源[/quote]</div></div><div>页脚</div></body></html>"
    )
    text = extract_kdescr_text(html_div)
    assert "禁转资源" in text and "页脚" not in text
    html_td = '<table><tr><td id="kdescr" class="rowfollow">line1<br>line2</td></tr></table>'
    assert "line1" in extract_kdescr_text(html_td)
    assert "line2" in extract_kdescr_text(html_td)
    assert extract_kdescr_text("<html><body>nothing</body></html>") == ""


def test_transfer_text_forbidden_limited_split_and_pass() -> None:
    forbidden = evaluate_transfer_text("本资源禁止转载，请勿转载")
    assert forbidden.status == "BLOCK" and forbidden.code == "NO_TRANSFER_FORBIDDEN"
    not_forbidden = evaluate_transfer_text("本资源非禁转资源，可以转载")
    assert not_forbidden.status == "PASS"

    active = evaluate_transfer_text("限转至 2099-01-01，转载请注明出处", today=date(2026, 1, 1))
    assert active.status == "BLOCK" and active.code == "NO_TRANSFER_LIMITED_ACTIVE"
    expired = evaluate_transfer_text("限转至 2020-01-01，转载请注明出处", today=date(2026, 1, 1))
    assert expired.status == "PASS" and expired.code == "NO_TRANSFER_LIMITED_EXPIRED"
    unknown = evaluate_transfer_text("限转资源，请遵守站点规则", today=date(2026, 1, 1))
    assert unknown.status == "WARN" and unknown.code == "NO_TRANSFER_LIMITED"

    split = evaluate_transfer_text("本片分集发布，转载请注明出处")
    assert split.status == "BLOCK" and split.code == "NO_TRANSFER_SPLIT"
    # 普通剧情简介里出现“分集剧情”不应误判
    normal = evaluate_transfer_text("分集剧情介绍：第一集……")
    assert normal.status == "PASS"
    empty = evaluate_transfer_text("")
    assert empty.status == "WARN" and empty.code == "TRANSFER_RULE_UNVERIFIED"


def test_title_normalization_and_dupe_evaluation() -> None:
    assert normalize_title("Test.Movie.2024.2160p") == "test movie 2024 2160p"
    assert strip_release_group("Test.Movie.2024.2160p.BluRay.x264-GROUP") == (
        "Test.Movie.2024.2160p.BluRay.x264"
    )
    title = "Test.Movie.2024.2160p.BluRay.x264-GROUP"
    size = 100 * 1024**3
    block = evaluate_dupe(
        title=title,
        target_size=size,
        candidates=[
            {
                "torrent_id": "88",
                "title": "Test Movie 2024 2160p BluRay x264-GROUP",
                "size_bytes": size,
                "url": "https://site.example/details.php?id=88",
            }
        ],
        base_url="https://site.example",
    )
    assert block.status == "BLOCK" and block.code == "DUPE_SAME_CONTENT"
    assert block.evidence["matches"][0]["torrent_id"] == "88"

    other_group = evaluate_dupe(
        title=title,
        target_size=size,
        candidates=[
            {
                "torrent_id": "99",
                "title": "Test.Movie.2024.2160p.BluRay.x264-OTHER",
                "size_bytes": size - 1024,
            }
        ],
    )
    assert other_group.status == "WARN"
    assert other_group.code == "DUPE_SAME_RELEASE_OTHER_GROUP"

    diff_size = evaluate_dupe(
        title=title,
        target_size=size,
        candidates=[
            {
                "torrent_id": "77",
                "title": "Test.Movie.2024.2160p.BluRay.x264-GROUP",
                "size_bytes": 10,
            }
        ],
    )
    assert diff_size.status == "WARN" and diff_size.code == "DUPE_SAME_TITLE_DIFF_SIZE"

    clean = evaluate_dupe(
        title=title,
        target_size=size,
        candidates=[{"torrent_id": "1", "title": "Another Movie 2020 1080p", "size_bytes": size}],
    )
    assert clean.status == "PASS" and clean.code == "DUPE_PASS"

    # 容差配置为 0 时，体积差 1 字节也不算同内容
    strict = evaluate_dupe(
        title=title,
        target_size=size,
        candidates=[
            {
                "torrent_id": "5",
                "title": "Test.Movie.2024.2160p.BluRay.x264-GROUP",
                "size_bytes": size + 1,
            }
        ],
        tolerance_bytes=0,
    )
    assert strict.status == "WARN"
    assert parse_size_tolerance({"prechecks": {"dupe_size_tolerance_mb": 512}}) == 512 * 1024 * 1024
    assert parse_size_tolerance({}) == 1024 * 1024 * 1024
