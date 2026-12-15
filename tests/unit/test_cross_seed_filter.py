from __future__ import annotations

import pytest

from backend.app.domain.cross_seed_filter import (
    FilterReason,
    SourceFilter,
    _normalize_path,
    _path_matches,
)


def test_empty_filter_matches_everything() -> None:
    source_filter = SourceFilter.from_payload({})
    assert source_filter.is_empty
    assert source_filter.match(name="anything", size_bytes=1).ok
    assert source_filter.describe() == ["全部做种"]


def test_path_prefix_matches_on_segment_boundary() -> None:
    assert _path_matches("/downloads/movie/a.mkv", "/downloads/movie")
    assert _path_matches("/downloads/movie", "/downloads/movie")
    # 同前缀的兄弟目录不能被带进来
    assert not _path_matches("/downloads/movieX/a.mkv", "/downloads/movie")
    assert _normalize_path("/downloads/movie/") == "/downloads/movie"
    assert _normalize_path("/downloads//movie\\sub/") == "/downloads/movie/sub"


def test_path_exclude_wins_over_include() -> None:
    source_filter = SourceFilter.from_payload(
        {"paths": {"include": ["/downloads"], "exclude": ["/downloads/tmp"]}}
    )
    assert source_filter.match(save_path="/downloads/movie/a").ok
    excluded = source_filter.match(save_path="/downloads/tmp/a")
    assert not excluded.ok
    assert excluded.reason is FilterReason.NOT_PATH
    outside = source_filter.match(save_path="/other/a")
    assert outside.reason is FilterReason.NOT_PATH


def test_tag_rule_modes() -> None:
    any_rule = SourceFilter.from_payload({"tags": ["保种"]})
    assert any_rule.match(tags=("保种", "free")).ok
    assert not any_rule.match(tags=("free",)).ok

    all_rule = SourceFilter.from_payload({"tags": {"mode": "ALL", "values": ["保种", "free"]}})
    assert all_rule.match(tags=("保种", "free", "x")).ok
    assert not all_rule.match(tags=("保种",)).ok

    none_rule = SourceFilter.from_payload({"tags": {"mode": "NONE", "values": ["skip"]}})
    assert none_rule.match(tags=("保种",)).ok
    assert not none_rule.match(tags=("保种", "SKIP")).ok


def test_category_and_site_rules_are_case_insensitive() -> None:
    source_filter = SourceFilter.from_payload(
        {"categories": ["电影"], "sites": {"mode": "EXCLUDE", "values": ["HDTime"]}}
    )
    assert source_filter.match(category="电影").ok
    ok = source_filter.match(category="电影", site_key="hdtime")
    assert ok.reason is FilterReason.NOT_SITE
    assert source_filter.match(category="电影", site_key="pter").ok
    assert not source_filter.match(category="剧集", site_key="pter").ok


def test_site_include_requires_known_site() -> None:
    source_filter = SourceFilter.from_payload({"sites": ["hdtime"]})
    # 站点无法识别时不能因为「白名单比较不出差异」就放行
    assert source_filter.match(site_key=None).reason is FilterReason.NOT_SITE


def test_name_keywords_and_sizes() -> None:
    source_filter = SourceFilter.from_payload(
        {
            "names": {"include": ["2160P"], "exclude": ["sample"]},
            "sizes": {"min_bytes": 1024, "max_bytes": 2048},
        }
    )
    assert source_filter.match(name="Movie.2160p.mkv", size_bytes=1500).ok
    assert source_filter.match(name="Movie.2160p.sample.mkv", size_bytes=1500).reason is (
        FilterReason.NOT_NAME
    )
    assert source_filter.match(name="Movie.1080p.mkv", size_bytes=1500).reason is (
        FilterReason.NOT_NAME
    )
    assert source_filter.match(name="Movie.2160p.mkv", size_bytes=999).reason is (
        FilterReason.NOT_SIZE
    )
    assert source_filter.match(name="Movie.2160p.mkv", size_bytes=4096).reason is (
        FilterReason.NOT_SIZE
    )


def test_hash_whitelist_is_exclusive() -> None:
    source_filter = SourceFilter.from_payload({"hashes": ["ABC123"]})
    assert source_filter.match(torrent_hash="abc123").ok
    assert source_filter.match(torrent_hash="other").reason is FilterReason.NOT_HASH


def test_payload_round_trip() -> None:
    payload = {
        "tags": {"mode": "ALL", "values": ["保种"]},
        "categories": {"mode": "EXCLUDE", "values": ["tmp"]},
        "sites": {"mode": "INCLUDE", "values": ["pter"]},
        "paths": {"include": ["/a"], "exclude": ["/a/b"]},
        "names": {"include": ["x"], "exclude": ["y"]},
        "sizes": {"min_bytes": 10, "max_bytes": None},
        "hashes": [],
    }
    parsed = SourceFilter.from_payload(payload)
    assert parsed.to_payload() == payload


def test_invalid_payloads_raise() -> None:
    with pytest.raises(ValueError):
        SourceFilter.from_payload({"tags": {"mode": "MAYBE", "values": []}})
    with pytest.raises(ValueError):
        SourceFilter.from_payload({"sizes": {"min_bytes": 10, "max_bytes": 1}})
    with pytest.raises(ValueError):
        SourceFilter.from_payload({"sizes": {"min_bytes": "abc"}})
    with pytest.raises(ValueError):
        SourceFilter.from_payload("nope")


def test_describe_uses_chinese_labels() -> None:
    parts = SourceFilter.from_payload(
        {"tags": ["保种"], "paths": {"exclude": ["/downloads/tmp"]}, "hashes": ["a"]}
    ).describe()
    assert "标签任一：保种" in parts
    assert "排除目录：/downloads/tmp" in parts
    assert parts[-1] == "固定种子 1 个"
