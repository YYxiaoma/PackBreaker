"""站点发布规范解析与发布表单映射（移植自 PTNexus go 分支发布链路）。

- 把 PackBreaker 草稿字段（category / resolution / medium / video_codec / audio_codec /
  source / team / tags / 外链）归一为标准化键（category.* / resolution.* / medium.* ...），
  再按目标站规范映射为站点取值与表单字段名；
- 复刻通用字段、标签（数组 / 独立 checkbox / type_by_tag / animation_type / 标签联动）、
  匿名发布、静态字段与 20+ NexusPHP 站点的字段特化钩子；
- 生成站点查重检索计划与筛选参数（dupe_check.param_templates / search_areas）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from backend.app.infrastructure.publish_sites import (
    PublishSiteSpec,
    SitePublishConfig,
    fallback_publish_runtime,
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _compact(text: str) -> str:
    return re.sub(r"[\s_\-./\[\]]+", "", text.strip().lower())


def _alias_table(entries: Sequence[tuple[Sequence[str], str]]) -> dict[str, str]:
    table: dict[str, str] = {}
    for aliases, value in entries:
        for alias in aliases:
            key = _compact(alias)
            if key:
                table[key] = value
    return table


_TYPE_ALIASES = _alias_table(
    [
        (
            ("movie", "movies", "film", "电影", "电影/Movies", "Movies电影", "Movie"),
            "category.movie",
        ),
        (
            ("tv", "tvseries", "tv series", "series", "电视剧", "剧集", "连续剧"),
            "category.tv_series",
        ),
        (
            ("tvshows", "tv shows", "variety", "综艺", "脱口秀", "TV Show", "TVShow"),
            "category.tv_shows",
        ),
        (
            ("animation", "animations", "anime", "动漫", "动画", "Animations动漫"),
            "category.animation",
        ),
        (("documentary", "documentaries", "doc", "纪录", "纪录片"), "category.documentaries"),
        (("music", "音乐", "无损音乐", "hqaudio", "HQ Audio", "HQ音乐"), "category.music"),
        (("mv", "musicvideo", "music videos", "音乐视频", "演唱会"), "category.mv"),
        (("sports", "体育", "体育运动", "运动"), "category.sports"),
        (("game", "games", "游戏", "pc游戏"), "category.game"),
        (("software", "软件", "应用软件"), "category.software"),
        (("ebook", "ebooks", "books", "电子书", "书籍"), "category.ebook"),
        (("audiobook", "audiobooks", "有声书", "有声读物"), "category.audiobook"),
        (("study", "学习", "教育", "教育视频"), "category.study"),
        (("stage", "concert", "舞台", "舞台演出"), "category.stage"),
        (("cartoon", "少儿", "儿童动画", "卡通"), "category.animation"),
        (("other", "others", "其他", "其它", "misc"), "category.other"),
        (("playlet", "短剧", "微短剧"), "category.playlet"),
    ]
)

_MEDIUM_ALIASES = _alias_table(
    [
        (("web-dl", "webdl", "web dl", "web下载"), "medium.webdl"),
        (("webrip", "web-rip", "web rip"), "medium.webrip"),
        (("webdlrip", "web-dl/rip", "web-dl rip"), "medium.webrip"),
        (("blu-ray", "bluray", "blu ray", "bd", "蓝光", "bd25", "bd50"), "medium.bluray"),
        (
            ("bluraydiy", "blu-ray diy", "bluray diy", "bdiy", "原盘diy", "蓝光diy"),
            "medium.bluray_diy",
        ),
        (
            ("uhdblu-ray", "uhdbluray", "uhd bluray", "uhd bd", "uhd原盘", "4k原盘", "uhd"),
            "medium.uhd_bluray",
        ),
        (("uhddiy", "uhd diy", "uhd原盘diy", "4kdiy"), "medium.uhd_diy"),
        (("remux", "blurayremux", "blu-ray remux"), "medium.remux"),
        (("uhdremux", "uhd remux", "4kremux"), "medium.uhd_remux"),
        (("blurayremuxtv", "blu-ray remux tv"), "medium.bluray_remux"),
        (("uhdblurayremux", "uhd blu-ray remux"), "medium.uhd_bluray_remux"),
        (("encode", "rip", "重编码", "压制", "x264", "x265", "avc", "hevc"), "medium.encode"),
        (("encode2160p", "encode uhd"), "medium.encode_2160p"),
        (("encode1080p",), "medium.encode_1080p"),
        (("encode720p",), "medium.encode_720p"),
        (("hdtv", "hd-tv", "高清电视"), "medium.hdtv"),
        (("uhdtv", "uhd tv"), "medium.uhdtv"),
        (("tv", "tvrip", "tv cap", "tvcap"), "medium.tv"),
        (("dvd", "dvd5", "dvd9"), "medium.dvd"),
        (("dvdr", "dvd-r"), "medium.dvdr"),
        (("dvdrip", "dvd-rip"), "medium.dvdrip"),
        (("cd", "cd音轨"), "medium.cd"),
        (("track", "跟踪"), "medium.track"),
        (("sacd",), "medium.sacd"),
        (("vinyl", "黑胶"), "medium.vinyl"),
        (("hddvd", "hd-dvd"), "medium.hddvd"),
        (("bdrip", "bd-rip"), "medium.bdrip"),
        (("bdmv", "原盘"), "medium.bdmv"),
        (("minibd", "mini-bd"), "medium.minibd"),
        (("minisd", "mini-sd"), "medium.minisd"),
        (("iso",), "medium.iso"),
        (("prores",), "medium.prores"),
        (("flac",), "medium.flac"),
        (("wav",), "medium.wav"),
        (("vcd",), "medium.vcd"),
        (("other", "其他", "其它"), "medium.other"),
    ]
)

_RESOLUTION_ALIASES = _alias_table(
    [
        (("4320p", "8k", "r4320p"), "resolution.r4320p"),
        (("2160p", "4k", "r2160p", "uhd"), "resolution.r2160p"),
        (("1440p", "2k", "r1440p"), "resolution.r1440p"),
        (("1080p", "fhd", "r1080p"), "resolution.r1080p"),
        (("1080i", "r1080i"), "resolution.r1080i"),
        (("720p", "hd", "r720p"), "resolution.r720p"),
        (("576p", "r576p"), "resolution.r576p"),
        (("540p", "r540p"), "resolution.r540p"),
        (("480p", "r480p"), "resolution.r480p"),
        (("sd", "标清"), "resolution.sd"),
        (("other", "其他"), "resolution.other"),
    ]
)

_VIDEO_ALIASES = _alias_table(
    [
        (("h.265", "h265", "x265", "hevc", "h265/hevc"), "video.h265"),
        (("h.264", "h264", "x264", "avc", "h264/avc"), "video.h264"),
        (("h.266", "h266", "vvc"), "video.h266"),
        (("av1",), "video.av1"),
        (("vp9", "vp8/9"), "video.vp9"),
        (("vp8",), "video.vp8"),
        (("vc-1", "vc1"), "video.vc1"),
        (("mpeg-2", "mpeg2"), "video.mpeg2"),
        (("mpeg-4", "mpeg4"), "video.mpeg4"),
        (("mpeg-1", "mpeg1"), "video.mpeg1"),
        (("xvid",), "video.xvid"),
        (("divx",), "video.divx"),
        (("prores",), "video.prores"),
        (("avs2",), "video.avs2"),
        (("avs3",), "video.avs3"),
        (("avs+", "avsplus"), "video.avs_plus"),
        (("other", "其他"), "video.other"),
    ]
)

_AUDIO_ALIASES = _alias_table(
    [
        (("truehd atmos", "truehdatmos", "dolby truehd atmos"), "audio.truehd_atmos"),
        (("truehd", "dolby truehd"), "audio.truehd"),
        (("ddp atmos", "ddpatmos", "eac3 atmos", "e-ac-3 atmos", "dolby atmos"), "audio.ddp_atmos"),
        (("dts-hd ma", "dtshdma", "dts-hd-ma", "dts hd ma"), "audio.dts_hd_ma"),
        (("dts-hd hr", "dtshdhr", "dts-hd-hr"), "audio.dts_hd_hr"),
        (("dts-hd", "dtshd"), "audio.dts_hd"),
        (("dts-x", "dtsx", "dts:x", "dts x"), "audio.dtsx"),
        (("dts",), "audio.dts"),
        (("ddp", "eac3", "e-ac-3", "e-ac3", "dd+", "dolby digital plus"), "audio.ddp"),
        (("ac3", "ac-3", "dd", "dolby digital"), "audio.ac3"),
        (("aac",), "audio.aac"),
        (("m4a",), "audio.m4a"),
        (("flac",), "audio.flac"),
        (("ape",), "audio.ape"),
        (("alac",), "audio.alac"),
        (("lpcm", "pcm", "pcm linear"), "audio.lpcm"),
        (("wav", "wave"), "audio.wav"),
        (("mp3",), "audio.mp3"),
        (("mp2",), "audio.mp2"),
        (("mpeg audio", "mpeg"), "audio.mpeg"),
        (("opus",), "audio.opus"),
        (("ogg", "vorbis"), "audio.ogg"),
        (("dsd",), "audio.dsd"),
        (("taa",), "audio.taa"),
        (("tta",), "audio.tta"),
        (("other", "其他", "其它"), "audio.other"),
    ]
)

_SOURCE_REGION_ALIASES = _alias_table(
    [
        (
            ("china", "mainland", "mainland china", "中国", "中国大陆", "大陆", "内地", "cn"),
            "source.china",
        ),
        (("hongkong", "hong kong", "中国香港", "香港", "hk"), "source.hongkong"),
        (("taiwan", "中国台湾", "台湾", "tw"), "source.taiwan"),
        (("hongkong taiwan", "hktw", "港台", "中国港澳台"), "source.hongkong_taiwan"),
        (("japan", "日本", "日剧", "jp"), "source.japan"),
        (("korea", "south korea", "韩国", "韩剧", "kr"), "source.korea"),
        (("western", "欧美", "西方"), "source.western"),
        (("usa", "us", "america", "美国", "美剧"), "source.usa"),
        (("uk", "united kingdom", "britain", "英国", "英剧"), "source.uk"),
        (("france", "法国"), "source.france"),
        (("germany", "德国"), "source.germany"),
        (("italy", "意大利"), "source.italy"),
        (("spain", "西班牙"), "source.spain"),
        (("russia", "俄罗斯"), "source.russia"),
        (("canada", "加拿大"), "source.canada"),
        (("australia", "澳大利亚", "澳洲"), "source.australia"),
        (("brazil", "巴西"), "source.brazil"),
        (("india", "印度"), "source.india"),
        (("thailand", "泰国"), "source.thailand"),
        (("malaysia", "马来西亚"), "source.malaysia"),
        (("singapore", "新加坡"), "source.singapore"),
        (("sweden", "瑞典"), "source.sweden"),
        (("denmark", "丹麦"), "source.denmark"),
        (("europe", "欧洲"), "source.europe"),
        (("southeast asia", "东南亚"), "source.southeast_asia"),
        (("other", "其他", "其它"), "source.other"),
    ]
)

_TYPE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "category.documentaries": ("category.documentary",),
    "category.mv": ("category.music_video",),
    "category.animation": ("category.anime", "category.cartoon"),
}

_TEAM_SUFFIX_RE = re.compile(r"[-@]([A-Za-z][A-Za-z0-9._-]{1,24})\s*$")
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_DOUBAN_ID_RE = re.compile(r"(\d{5,})")
_IMDB_ID_RE = re.compile(r"(?i)(tt\d{6,10})")
_TITLE_TAG_KEYS = ("tags[]", "tag_list[]", "tags[4][]")


def _site_label_map(config: SitePublishConfig | None, param: str) -> dict[str, str]:
    if config is None:
        return {}
    parsers = config.source_parsers
    standard_keys = parsers.get("standard_keys")
    if not isinstance(standard_keys, dict):
        return {}
    table = standard_keys.get(param)
    return (
        {str(k): _text(v) for k, v in table.items() if _text(v)} if isinstance(table, dict) else {}
    )


def _normalize_with(
    config: SitePublishConfig | None,
    param: str,
    raw: str,
    prefix: str,
    aliases: dict[str, str],
    *,
    keep_unknown: bool = False,
) -> str:
    text = raw.strip()
    if not text:
        return ""
    low = text.lower()
    if low.startswith(prefix):
        normalized = low
        if param == "type" and normalized == "category.documentary":
            return "category.documentaries"
        return normalized
    label_map = _site_label_map(config, param)
    mapped = label_map.get(text) or label_map.get(text.strip())
    if not mapped:
        lowered = {k.strip().lower(): v for k, v in label_map.items()}
        mapped = lowered.get(low, "")
    if mapped:
        return mapped.lower()
    alias = aliases.get(_compact(text))
    if alias:
        return alias
    if keep_unknown:
        return text.lower()
    return ""


def _normalize_type(config: SitePublishConfig | None, raw: str) -> str:
    return _normalize_with(config, "type", raw, "category.", _TYPE_ALIASES, keep_unknown=True)


def _normalize_medium(config: SitePublishConfig | None, raw: str) -> str:
    return _normalize_with(config, "medium", raw, "medium.", _MEDIUM_ALIASES)


def _normalize_resolution(config: SitePublishConfig | None, raw: str) -> str:
    return _normalize_with(config, "resolution", raw, "resolution.", _RESOLUTION_ALIASES)


def _normalize_video_codec(config: SitePublishConfig | None, raw: str) -> str:
    return _normalize_with(config, "video_codec", raw, "video.", _VIDEO_ALIASES)


def _normalize_audio_codec(config: SitePublishConfig | None, raw: str) -> str:
    normalized = _normalize_with(config, "audio_codec", raw, "audio.", _AUDIO_ALIASES)
    if normalized:
        return normalized
    # 标题/MediaInfo 解析出的展示值可能带声道、Atmos 与音轨数，
    # 例如 "DTS 5.1 7Audios"、"DDP 5.1 Atmos"，按最长编码别名回退匹配。
    compact = _compact(raw)
    if not compact:
        return ""
    if "atmos" in compact:
        if "truehd" in compact or "dolbytruehd" in compact:
            return "audio.truehd_atmos"
        if any(token in compact for token in ("ddp", "eac3", "dd+")):
            return "audio.ddp_atmos"
    for alias, target in sorted(
        _AUDIO_ALIASES.items(), key=lambda item: len(item[0]), reverse=True
    ):
        if alias and compact.startswith(alias):
            return target
    return ""


def _normalize_source(config: SitePublishConfig | None, raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    low = text.lower()
    if low.startswith(("source.", "medium.", "processing.")):
        return low
    label_map = _site_label_map(config, "source")
    mapped = label_map.get(text) or {k.strip().lower(): v for k, v in label_map.items()}.get(low)
    if mapped:
        return mapped.lower()
    alias = _SOURCE_REGION_ALIASES.get(_compact(text))
    if alias:
        return alias
    medium = _normalize_medium(config, text)
    return medium or ""


def _parse_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    items: list[str] = []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                return _parse_tags(parsed)
        items = [part.strip() for part in text.split(",")] if "," in text else [text]
    elif isinstance(raw, (list, tuple)):
        items = [_text(item) for item in raw]
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _extract_team(title: str) -> str:
    match = _TEAM_SUFFIX_RE.search(title or "")
    return match.group(1) if match else ""


def standardize_publish_fields(
    config: SitePublishConfig | None, fields: Mapping[str, Any]
) -> dict[str, Any]:
    """把草稿字段归一为 PTNexus 发布标准化参数。"""
    category_raw = _text(fields.get("category") or fields.get("type"))
    medium_raw = _text(fields.get("medium") or fields.get("source"))
    if not medium_raw:
        medium_raw = ""
    title = _text(fields.get("title"))
    team = _text(fields.get("team")) or _extract_team(title)
    tags = _parse_tags(fields.get("tags"))
    source_raw = _text(fields.get("source"))
    return {
        "type": _normalize_type(config, category_raw) or "category.movie",
        "medium": _normalize_medium(config, _text(fields.get("medium"))),
        "resolution": _normalize_resolution(config, _text(fields.get("resolution"))),
        "video_codec": _normalize_video_codec(config, _text(fields.get("video_codec"))),
        "audio_codec": _normalize_audio_codec(config, _text(fields.get("audio_codec"))),
        "source": _normalize_source(config, source_raw or _text(fields.get("medium"))),
        "team": team,
        "tags": tags,
        "imdb": _text(fields.get("imdb") or fields.get("imdb_link") or fields.get("imdb_id")),
        "douban": _text(fields.get("douban") or fields.get("douban_id")),
        "tmdb": _text(fields.get("tmdb") or fields.get("tmdb_link")),
        "year": _text(fields.get("year")),
        "title": title,
        "subtitle": _text(fields.get("subtitle")),
        "total_size": int(fields.get("total_size") or 0)
        if isinstance(fields.get("total_size"), (int, float))
        else 0,
    }


def standardize_source_params(
    config: SitePublishConfig, raw_params: Mapping[str, str]
) -> dict[str, str]:
    """按站点 source_parsers 把源站原始参数标签换算为标准化键。"""
    parsers = config.source_parsers
    source_params = parsers.get("source_params")
    if not isinstance(source_params, dict):
        return {}
    normalized: dict[str, str] = {}
    for param, spec in source_params.items():
        if not isinstance(spec, dict):
            continue
        source_key = _text(spec.get("source_key"))
        raw_value = _text(raw_params.get(source_key)) if source_key else ""
        if not raw_value:
            continue
        text = raw_value
        if param == "type":
            value = _normalize_type(config, text)
        elif param == "medium":
            value = _normalize_medium(config, text)
        elif param == "resolution":
            value = _normalize_resolution(config, text)
        elif param == "video_codec":
            value = _normalize_video_codec(config, text)
        elif param == "audio_codec":
            value = _normalize_audio_codec(config, text)
        elif param in {"source", "processing"}:
            value = _normalize_source(config, text)
        elif param in {"team", "team_suffix"}:
            value = text
        elif param == "year":
            match = _YEAR_RE.search(text)
            value = f"year.{match.group(1)}" if match else ""
        elif param in {"tags[]", "tag", "tags"}:
            value = text
        else:
            value = text
        if value:
            normalized[param] = value
    return normalized


# ---------------------------------------------------------------------------
# 映射（含降级链与 default 兜底）
# ---------------------------------------------------------------------------


def _exact_lookup(mapping: Mapping[str, str], key: str) -> str:
    if not mapping or not key:
        return ""
    direct = mapping.get(key)
    if direct:
        return direct.strip()
    lowered = key.strip().lower()
    for map_key, value in mapping.items():
        if map_key.strip().lower() == lowered and value and value.strip():
            return value.strip()
    return ""


def _chain_for(
    chains: Mapping[str, Mapping[str, tuple[str, ...]]], param_type: str, key: str
) -> tuple[str, ...]:
    if not chains or not key:
        return ()
    type_map = chains.get(param_type)
    if type_map is None:
        lowered = param_type.strip().lower()
        for name, candidate in chains.items():
            if name.strip().lower() == lowered:
                type_map = candidate
                break
    if not type_map:
        return ()
    direct = type_map.get(key)
    if direct:
        return direct
    lowered = key.strip().lower()
    for name, chain in type_map.items():
        if name.strip().lower() == lowered:
            return chain
    return ()


def _pick_mapped_value(
    param_type: str,
    mapping: Mapping[str, str] | None,
    standardized: str,
    *,
    extra_candidates: Sequence[str] = (),
    use_default: bool | None = None,
    use_fallback: bool = True,
    return_original: bool = False,
) -> str:
    text = standardized.strip()
    if not text:
        return ""
    mapping = mapping or {}
    if not mapping:
        return text if return_original else ""
    candidates = [text]
    for candidate in extra_candidates:
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        found = _exact_lookup(mapping, candidate)
        if found:
            return found
    enabled, max_depth, default_flag, chains = fallback_publish_runtime()
    if use_fallback and enabled:
        for candidate in candidates:
            chain = _chain_for(chains, param_type, candidate)
            if not chain:
                continue
            for fallback_key in chain[:max_depth]:
                found = _exact_lookup(mapping, fallback_key)
                if found:
                    return found
    if use_default is None:
        use_default = default_flag if use_fallback else False
    if use_default:
        found = _exact_lookup(mapping, "default")
        if found:
            return found
    return text if return_original else ""


def _candidates_for_standard(param_type: str, value: str) -> list[str]:
    if param_type == "type":
        synonyms = _TYPE_SYNONYMS.get(value.lower(), ())
        return [value, *synonyms]
    return [value]


def _tag_candidates(tag: str) -> list[str]:
    trimmed = tag.strip()
    if not trimmed:
        return []
    base = trimmed[4:] if trimmed.lower().startswith("tag.") else trimmed
    keys = [trimmed]
    if trimmed.lower().startswith("tag."):
        keys.append(base)
        keys.append(f"tag.{base}")
    else:
        keys.append(f"tag.{base}")
    if base.lower() in {"分集", "短剧", "微短剧"} and base.lower() == "分集":
        keys.extend(["tag.连载", "连载"])
    return list(dict.fromkeys(keys))


def _tag_canonical(tag: str) -> str:
    trimmed = tag.strip().lower()
    return trimmed[4:] if trimmed.startswith("tag.") else trimmed


def _tag_set(standardized: Mapping[str, Any]) -> set[str]:
    return {_tag_canonical(tag) for tag in standardized.get("tags") or [] if _text(tag)}


def _has_any_tag(tags: set[str], names: Sequence[str]) -> bool:
    return any(_tag_canonical(name) in tags for name in names)


def _has_tag(standardized: Mapping[str, Any], names: Sequence[str]) -> bool:
    return _has_any_tag(_tag_set(standardized), names)


def _has_playlet_tag(standardized: Mapping[str, Any]) -> bool:
    return _has_tag(standardized, ("短剧", "微短剧", "短剧集"))


def _has_animation_tag(standardized: Mapping[str, Any]) -> bool:
    return _has_tag(standardized, ("动画", "动漫", "Anime", "Animation", "动画片", "番剧"))


def _expanded_tags(config: SitePublishConfig, tags: Sequence[str]) -> list[str]:
    result = list(tags)
    if not config.tag_requires:
        return result
    for _ in range(len(config.tag_requires) + 1):
        added = False
        for tag in list(result):
            normalized = _tag_canonical(tag)
            for key, required in config.tag_requires.items():
                if _tag_canonical(key) != normalized:
                    continue
                for item in required:
                    if not any(
                        _tag_canonical(existing) == _tag_canonical(item) for existing in result
                    ):
                        result.append(item)
                        added = True
        if not added:
            break
    return result


def _resolve_tag_base(config: SitePublishConfig) -> str:
    for key in ("tags[]", "tag_list[]"):
        raw = config.form_fields.get(key, "")
        if raw:
            return raw[:-2] if raw.endswith("[]") else raw
    if "tags[4][]" in config.form_fields:
        return "tags[4]"
    return "tags[4]"


def _resolve_field_name(config: SitePublishConfig, mapping_key: str, fallback: str) -> str:
    for key in (mapping_key, fallback):
        resolved = config.form_fields.get(key, "").strip()
        if resolved:
            return resolved
    return fallback


def _apply_mapping(
    output: dict[str, str],
    config: SitePublishConfig,
    param_type: str,
    form_key: str,
    value: str,
    fallback_field: str,
    *,
    require_configured: bool = False,
    extra_candidates: Sequence[str] = (),
) -> bool:
    cleaned = value.strip()
    if not cleaned:
        return False
    field_name = config.form_fields.get(form_key, "").strip()
    if not field_name:
        if require_configured:
            return False
        field_name = fallback_field
    mapping = config.mappings.get(param_type, {})
    mapped = _pick_mapped_value(
        param_type,
        mapping,
        cleaned,
        extra_candidates=[
            *extra_candidates,
            *_candidates_for_standard(param_type, cleaned)[1:],
        ],
    )
    if not mapped or not field_name:
        return False
    output[field_name] = mapped
    return True


def _team_candidates(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    base = text[5:] if text.lower().startswith("team.") else text
    return list(dict.fromkeys([text, base, f"team.{base}", base.lower(), f"team.{base.lower()}"]))


def _apply_type_by_tag(
    output: dict[str, str], config: SitePublishConfig, standardized: Mapping[str, Any]
) -> None:
    if not config.type_by_tag:
        return
    tags = _expanded_tags(config, _parse_tags(standardized.get("tags")))
    if not tags:
        return
    field_name = config.form_fields.get("category", "").strip() or "type"
    type_mapping = config.mappings.get("type", {})
    for tag in tags:
        standard_type = ""
        for candidate in _tag_candidates(tag):
            found = _exact_lookup(config.type_by_tag, candidate)
            if found:
                standard_type = found
                break
        if not standard_type:
            continue
        site_value = ""
        for candidate in _candidates_for_standard("type", standard_type.lower()):
            site_value = _exact_lookup(type_mapping, candidate)
            if site_value:
                break
        if site_value:
            output[field_name] = site_value
            return


def _apply_animation_type(
    output: dict[str, str], config: SitePublishConfig, standardized: Mapping[str, Any]
) -> None:
    anim = config.animation_type
    if not any(anim.get(key, "") for key in ("movie", "episode", "pack")):
        return
    if not _has_animation_tag(standardized):
        return
    field_name = config.form_fields.get("category", "").strip() or "type"
    original_type = _text(standardized.get("type")).lower()
    value = anim.get("pack", "")
    if original_type in {"category.movie", "category.movie_3d", "category.movies"} and anim.get(
        "movie", ""
    ):
        value = anim["movie"]
    elif _has_tag(standardized, ("分集",)) and anim.get("episode", ""):
        value = anim["episode"]
    if value and field_name:
        output[field_name] = value


def _resolve_publish_category_type(
    config: SitePublishConfig, standardized: Mapping[str, Any]
) -> str:
    type_value = _text(standardized.get("type"))
    if not type_value:
        return ""
    if _has_playlet_tag(standardized):
        type_mapping = config.mappings.get("type", {})
        tv_series = type_mapping.get("category.tv_series", "").strip()
        for key in ("category.playlet", "category.micro_drama"):
            candidate = type_mapping.get(key, "").strip()
            if candidate and (not tv_series or candidate != tv_series):
                return key
        if type_value.lower() in {
            "category.playlet",
            "category.short_play",
            "category.micro_drama",
        }:
            return "category.tv_series"
    if type_value.lower() in {"category.playlet", "category.short_play", "category.micro_drama"}:
        return "category.tv_series"
    return type_value.lower()


def _apply_tags(
    output: dict[str, str], config: SitePublishConfig, standardized: Mapping[str, Any]
) -> None:
    mapping = config.mappings.get("tag", {})
    if not mapping:
        return
    tags = _expanded_tags(config, _parse_tags(standardized.get("tags")))
    if not tags:
        return
    ids: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        mapped = ""
        for candidate in _tag_candidates(tag):
            mapped = _pick_mapped_value("tag", mapping, candidate, use_default=False)
            if mapped:
                break
        if not mapped:
            mapped = _exact_lookup(mapping, "default")
        if not mapped or mapped in seen:
            continue
        seen.add(mapped)
        ids.append(mapped)
    if not ids:
        return
    base = _resolve_tag_base(config)
    for index, tag_id in enumerate(sorted(ids)):
        output[f"{base}[{index}]"] = tag_id


def _apply_checkbox_tags(
    output: dict[str, str], config: SitePublishConfig, standardized: Mapping[str, Any]
) -> None:
    if not config.checkbox_tags:
        return
    tags = _expanded_tags(config, _parse_tags(standardized.get("tags")))
    if not tags:
        return
    value = config.checkbox_tag_value or "yes"
    for tag in tags:
        for candidate in _tag_candidates(tag):
            field_name = _exact_lookup(config.checkbox_tags, candidate)
            if field_name:
                output[field_name] = value
                break


def _apply_static_fields(output: dict[str, str], config: SitePublishConfig) -> None:
    for key, value in config.static_fields.items():
        field_name = key.strip()
        if field_name and field_name not in output and value:
            output[field_name] = value


def _resolve_basic_mappings(
    config: SitePublishConfig, standardized: Mapping[str, Any]
) -> dict[str, str]:
    """对应 PTNexus ResolveBasicPublishMappings（统一维度映射）。"""
    mapped: dict[str, str] = {}
    category = _resolve_publish_category_type(config, standardized)
    _apply_mapping(mapped, config, "type", "category", category, "type")
    _apply_type_by_tag(mapped, config, standardized)
    _apply_animation_type(mapped, config, standardized)
    _apply_mapping(
        mapped, config, "medium", "medium", _text(standardized.get("medium")), "medium_sel"
    )
    _apply_mapping(
        mapped,
        config,
        "video_codec",
        "video_codec",
        _text(standardized.get("video_codec")),
        "codec_sel",
    )
    _apply_mapping(
        mapped,
        config,
        "audio_codec",
        "audio_codec",
        _text(standardized.get("audio_codec")),
        "audiocodec_sel",
    )
    _apply_mapping(
        mapped,
        config,
        "resolution",
        "resolution",
        _text(standardized.get("resolution")),
        "standard_sel",
    )
    source_value = _text(standardized.get("source"))
    if source_value:
        wrote_source = _apply_mapping(
            mapped, config, "source", "source", source_value, "source", require_configured=False
        )
        if not wrote_source:
            _apply_mapping(
                mapped,
                config,
                "processing",
                "processing",
                source_value,
                "processing",
                require_configured=True,
            )
    team_value = _text(standardized.get("team"))
    if team_value:
        _apply_mapping(
            mapped,
            config,
            "team",
            "team",
            team_value,
            "team",
            extra_candidates=_team_candidates(team_value),
        )
    if source_value and config.form_fields.get("region", "").strip():
        _apply_mapping(
            mapped, config, "region", "region", source_value, "region_sel", require_configured=True
        )
    _apply_tags(mapped, config, standardized)
    _apply_checkbox_tags(mapped, config, standardized)
    _apply_static_fields(mapped, config)
    return mapped


def _apply_anonymous(
    config: SitePublishConfig, form_fields: dict[str, str], anonymous: bool
) -> None:
    cfg = config.anonymous
    if cfg.field:
        field_name = cfg.field
        if anonymous:
            form_fields[field_name] = cfg.enabled_value or "yes"
        elif cfg.omit_when_disabled:
            form_fields.pop(field_name, None)
        elif cfg.disabled_value:
            form_fields[field_name] = cfg.disabled_value
        else:
            form_fields.pop(field_name, None)
        return
    legacy = config.form_fields.get("anonymous", "").strip()
    if legacy:
        if anonymous:
            form_fields[legacy] = "yes"
        else:
            form_fields.pop(legacy, None)
        return
    if anonymous:
        form_fields["uplver"] = "yes"
    else:
        form_fields.pop("uplver", None)


# ---------------------------------------------------------------------------
# 站点特化钩子
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class HookContext:
    spec: PublishSiteSpec
    config: SitePublishConfig
    fields: dict[str, Any]
    standardized: dict[str, Any]
    title: str
    subtitle: str
    raw_description: str
    statement: str
    media_info: str
    poster_url: str
    image_urls: list[str]


def _image_bbcodes(urls: Sequence[str]) -> list[str]:
    return [f"[img]{url}[/img]" for url in urls if url]


def _poster_and_image_blocks(ctx: HookContext) -> list[str]:
    parts: list[str] = []
    if ctx.poster_url:
        parts.append(f"[img]{ctx.poster_url}[/img]")
    parts.extend(_image_bbcodes(ctx.image_urls))
    return parts


def _ids_generic_reject(ctx: HookContext) -> str | None:
    del ctx
    return None


def _reject_ssd(ctx: HookContext) -> str | None:
    if _has_playlet_tag(ctx.standardized):
        return "不可说站点不接收短剧资源：该种子带有「短剧」标签，已跳过发布"
    return None


def _reject_ourbits(ctx: HookContext) -> str | None:
    medium = _text(ctx.standardized.get("medium")).lower()
    title = f"{ctx.title} {ctx.subtitle}".lower()
    if medium == "medium.remux" or "remux" in medium or "remux" in title:
        return "我堡禁止发布 Remux 资源"
    return None


def _reject_torrentccf(ctx: HookContext) -> str | None:
    category = _text(ctx.standardized.get("type")).lower()
    if category in {"category.documentaries", "category.documentary"}:
        return None
    actual = category or "（未识别）"
    return f"他吹吹风仅接收纪录片资源：当前类型为 {actual}，已停止发布"


def _build_description_audiences(ctx: HookContext) -> str:
    parts: list[str] = []
    if ctx.raw_description.strip():
        parts.append(ctx.raw_description.strip())
    media_info = ctx.media_info.strip()
    if media_info and "[mediainfo]" not in ctx.raw_description.lower():
        parts.append(f"[Mediainfo]{media_info}[/Mediainfo]")
    parts.extend(_poster_and_image_blocks(ctx))
    return "\n".join(parts)


def _build_description_ssd(ctx: HookContext) -> str:
    return ctx.raw_description.strip() or ctx.statement.strip()


def _build_description_ourbits(ctx: HookContext) -> str:
    parts: list[str] = []
    if ctx.raw_description.strip():
        parts.append(ctx.raw_description.strip())
    if ctx.media_info.strip():
        parts.append(f"[quote]{ctx.media_info.strip()}[/quote]")
    parts.extend(_poster_and_image_blocks(ctx))
    return "\n".join(parts)


def _build_description_hddolby(ctx: HookContext) -> str:
    return ctx.raw_description.strip()


def _build_description_hdvideo(ctx: HookContext) -> str:
    parts: list[str] = []
    if ctx.raw_description.strip():
        parts.append(ctx.raw_description.strip())
    media_info = ctx.media_info.strip()
    if media_info:
        if not (media_info.lower().startswith("[code]") and media_info.lower().endswith("[/code]")):
            media_info = f"[code]{media_info}[/code]"
        parts.append(media_info)
    parts.extend(_poster_and_image_blocks(ctx))
    return "\n".join(parts)


def _build_description_hdhome(ctx: HookContext) -> str:
    parts: list[str] = []
    if ctx.raw_description.strip():
        parts.append(ctx.raw_description.strip())
    if ctx.media_info.strip():
        parts.append(f"[quote]{ctx.media_info.strip()}[/quote]")
    parts.extend(_poster_and_image_blocks(ctx))
    return "\n".join(parts)


def _build_description_ptlgs(ctx: HookContext) -> str:
    return ctx.raw_description.strip() or ctx.statement.strip()


def _description_override(code: str, ctx: HookContext) -> str | None:
    handlers = {
        "audiences": _build_description_audiences,
        "ssd": _build_description_ssd,
        "ourbits": _build_description_ourbits,
        "hddolby": _build_description_hddolby,
        "hdvideo": _build_description_hdvideo,
        "hdhome": _build_description_hdhome,
        "ptlgs": _build_description_ptlgs,
    }
    handler = handlers.get(code)
    if handler is None:
        return None
    value = handler(ctx)
    return value if value is not None else None


def _extract_first_url(text: str) -> str:
    match = re.search(r"https?://[^\s\[\]\"'<>]+", text or "")
    return match.group(0) if match else ""


def _extra_ssd(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    poster_field = _resolve_field_name(ctx.config, "picture", "url_poster")
    if ctx.poster_url:
        extra[poster_field] = ctx.poster_url
    shots_field = _resolve_field_name(ctx.config, "screenshots", "url_vimages")
    if ctx.image_urls:
        extra[shots_field] = "\n".join(ctx.image_urls)
    media_field = _resolve_field_name(ctx.config, "technical_info", "Media_BDInfo")
    if ctx.media_info:
        extra[media_field] = ctx.media_info
    return extra


def _ourbits_dynamic_fields(ctx: HookContext) -> dict[str, str]:
    std = ctx.standardized
    category = _text(std.get("type"))
    source = _text(std.get("source"))
    title = ctx.title
    result: dict[str, str] = {}
    if category == "category.movie":
        result["movie_ename0day"] = title.replace(" ", ".")
        if source in {"source.china", "source.hongkong", "source.taiwan", "source.hongkong_taiwan"}:
            result["second_type"] = "11"
            result["movie_country"] = "华语"
        elif source in {"source.japan", "source.korea", "source.india"}:
            result["second_type"] = "14"
            result["movie_country"] = "亚洲"
        elif source == "source.western":
            result["second_type"] = "12"
            result["movie_country"] = "欧洲"
    elif category == "category.tv_series":
        result["tv_ename"] = title.replace(" ", ".")
        season_match = re.search(r"(?i)S\d+(-S\d+)?(E\d+)?|EP?\d+(-E?\d+)?", title)
        if season_match:
            result["tv_season"] = season_match.group(0).strip()
        if source == "source.china":
            result["second_type"] = "15"
            result["tv_country"] = "大陆"
        elif source in {"source.hongkong", "source.taiwan", "source.hongkong_taiwan"}:
            result["second_type"] = "18"
            result["tv_country"] = "港台"
        elif source in {"source.japan", "source.korea"}:
            result["second_type"] = "16"
            result["tv_country"] = "日韩"
        elif source == "source.western":
            result["second_type"] = "17"
            result["tv_country"] = "欧美"
    elif category == "category.documentaries":
        result["second_type"] = "10"
        result["record_ename"] = title
        if re.search(r"(?i)E\d+", title):
            result["record_whetherend"] = "连载"
        elif re.search(r"(?i)S\d+", title):
            result["record_whetherend"] = "合集"
        else:
            result["record_whetherend"] = "单集"
        season_match = re.search(r"(?i)S\d+(-S\d+)?(E\d+)?|EP?\d+(-E?\d+)?", title)
        if season_match:
            result["record_season"] = season_match.group(0).strip()
        resolution = _text(std.get("resolution"))
        result["record_quality"] = {
            "resolution.r2160p": "2160p",
            "resolution.r1080p": "1080p",
            "resolution.r1080i": "1080i",
            "resolution.r720p": "720p",
            "resolution.sd": "480p",
        }.get(resolution, "")
        medium = _text(std.get("medium"))
        result["record_medium"] = {
            "medium.uhd_bluray": "BluRay",
            "medium.bluray": "BluRay",
            "medium.remux": "BluRay",
            "medium.encode": "BluRay",
            "medium.dvd": "DVD",
            "medium.hdtv": "TV",
            "medium.webdl": "Web-DL",
        }.get(medium, "")
        if "-" in title:
            group = title.rsplit("-", 1)[-1].strip()
            if group:
                result["record_group"] = group
    elif category == "category.tv_shows":
        result["show_ename"] = title.replace(" ", ".")
        if source == "source.china":
            result["second_type"] = "27"
            result["show_country"] = "大陆"
        elif source in {"source.hongkong", "source.taiwan", "source.hongkong_taiwan"}:
            result["second_type"] = "29"
            result["show_country"] = "港台"
        elif source in {"source.japan", "source.korea"}:
            result["second_type"] = "28"
            result["show_country"] = "日韩"
        elif source == "source.western":
            result["second_type"] = "30"
            result["show_country"] = "欧美"
    elif category in {"category.music", "category.mv", "category.stage"}:
        if category == "category.mv":
            result["music_type"] = "MV"
        elif _text(std.get("medium")) == "medium.webdl":
            result["music_type"] = "WEB"
        else:
            result["music_type"] = "CD"
    return {key: value for key, value in result.items() if value}


def _ourbits_category(ctx: HookContext) -> str:
    std = ctx.standardized
    category = _text(std.get("type"))
    title = f"{ctx.title} {ctx.subtitle}"
    if _has_animation_tag(std):
        return "411"
    if category == "category.movie":
        return "402" if re.search(r"(?i)\b3D\b", title) else "401"
    if category == "category.tv_series":
        if re.search(r"(?i)(complete|S\d{2}[^E])", title) and not re.search(r"(?i)E\d+", title):
            return "405"
        return "412"
    if category == "category.music":
        if re.search(r"(?i)音乐会|演唱会|concert", title):
            return "419"
        return "416"
    if category == "category.mv":
        return "414"
    if category == "category.tv_shows":
        return "413"
    if category == "category.documentaries":
        return "410"
    if category == "category.sports":
        return "415"
    return ""


def _extra_ourbits(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    picture_field = _resolve_field_name(ctx.config, "picture", "picture")
    if ctx.poster_url:
        extra[picture_field] = ctx.poster_url
    extra.update(_ourbits_dynamic_fields(ctx))
    return extra


def _extra_hddolby(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    tmdb = _text(ctx.standardized.get("tmdb"))
    if tmdb:
        extra["tmdb_url"] = tmdb
    if ctx.media_info:
        extra["media_info"] = ctx.media_info
    if ctx.image_urls:
        extra["screenshots"] = "\n".join(ctx.image_urls)
    return extra


def _haidan_season_episode(ctx: HookContext) -> tuple[str, str]:
    match = re.search(r"(?i)S(\d{1,2})[\s._-]*E(\d{1,3})", ctx.title)
    if match:
        return match.group(1), match.group(2)
    if (
        _has_animation_tag(ctx.standardized)
        or _text(ctx.standardized.get("type")) == "category.tv_series"
    ):
        return "0", "0"
    return "", ""


def _extra_haidan(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    team = _text(ctx.standardized.get("team"))
    if team:
        extra[_resolve_field_name(ctx.config, "team_suffix", "team_suffix")] = team
    season, episode = _haidan_season_episode(ctx)
    if season:
        extra["season"] = season
    if episode:
        extra["episode"] = episode
    douban = _text(ctx.standardized.get("douban"))
    if douban:
        extra["durl"] = douban
    if ctx.image_urls:
        extra["preview-pics"] = "\n".join(ctx.image_urls)
    if ctx.media_info:
        extra["nfo-string"] = ctx.media_info
    return extra


def _extra_hdvideo(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    year_match = _YEAR_RE.search(ctx.title)
    if year_match:
        year_key = f"year.{year_match.group(1)}"
        year_value = _pick_mapped_value(
            "year", ctx.config.mappings.get("year", {}), year_key, use_fallback=False
        )
        if year_value:
            extra[_resolve_field_name(ctx.config, "year", "processing_sel[4]")] = year_value
    return extra


def _hdkyl_year_fields(ctx: HookContext) -> dict[str, str]:
    year_match = _YEAR_RE.search(ctx.title) or _YEAR_RE.search(_text(ctx.fields.get("year")))
    year_key = f"year.{year_match.group(1)}" if year_match else "year.earlier"
    mapping = ctx.config.mappings.get("year", {})
    value = _pick_mapped_value("year", mapping, year_key, use_fallback=False)
    if not value:
        value = _exact_lookup(mapping, year_key) or _exact_lookup(mapping, "year.earlier")
    if not value:
        return {}
    return {_resolve_field_name(ctx.config, "year", "processing_sel[4]"): value}


def _extra_hdhome(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    std = ctx.standardized
    medium = _text(std.get("medium"))
    resolution = _text(std.get("resolution"))
    title = ctx.title
    if medium in {"medium.hdtv", "medium.dvd", "medium.webdl"}:
        source_value = {
            "medium.hdtv": "@index:3",
            "medium.dvd": "@index:4",
            "medium.webdl": "@index:5",
        }[medium]
    elif (
        medium
        in {
            "medium.uhd_bluray",
            "medium.uhd_diy",
            "medium.bluray",
            "medium.bluray_diy",
            "medium.remux",
            "medium.encode",
            "medium.encode_2160p",
            "medium.encode_1080p",
            "medium.encode_720p",
        }
        or "bluray" in medium
        or "remux" in medium
        or "uhd" in medium
    ):
        is_uhd = (
            "uhd" in medium
            or "2160p" in medium
            or "4320p" in medium
            or resolution in {"resolution.r2160p", "resolution.r4320p"}
        )
        if not is_uhd and not resolution:
            lowered_title = title.lower()
            is_uhd = any(token in lowered_title for token in ("2160p", "4320p", "8k", "uhd"))
        source_value = "@index:1" if is_uhd else "@index:2"
    else:
        source_value = "@index:6"
    extra[_resolve_field_name(ctx.config, "source", "source_sel")] = source_value
    if medium in {"medium.uhd_bluray", "medium.uhd_diy", "medium.bluray", "medium.bluray_diy"}:
        processing_value = "@index:1"
    elif medium in {
        "medium.encode",
        "medium.encode_2160p",
        "medium.encode_1080p",
        "medium.encode_720p",
    }:
        processing_value = "@index:2"
    else:
        processing_value = "@index:0"
    extra[_resolve_field_name(ctx.config, "processing", "processing_sel")] = processing_value
    team = _text(std.get("team"))
    if team:
        mapped = _pick_mapped_value(
            "team",
            ctx.config.mappings.get("team", {}),
            team,
            extra_candidates=_team_candidates(team),
        )
        if mapped:
            extra[_resolve_field_name(ctx.config, "team", "team_sel")] = mapped
    return extra


def _extra_ptlgs(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    extra: dict[str, str] = {}
    if ctx.poster_url:
        extra[_resolve_field_name(ctx.config, "cover", "cover")] = ctx.poster_url
    if ctx.image_urls:
        extra[_resolve_field_name(ctx.config, "screenshots", "screenshots")] = "\n".join(
            ctx.image_urls
        )
    return extra


def _extra_fields(code: str, ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    handlers = {
        "ssd": _extra_ssd,
        "ourbits": _extra_ourbits,
        "hddolby": _extra_hddolby,
        "haidan": _extra_haidan,
        "hdvideo": _extra_hdvideo,
        "hdkyl": _extra_hdkyl,
        "hdhome": _extra_hdhome,
        "ptlgs": _extra_ptlgs,
    }
    handler = handlers.get(code)
    return handler(ctx, form_fields) if handler else {}


def _extra_hdkyl(ctx: HookContext, form_fields: dict[str, str]) -> dict[str, str]:
    del form_fields
    return _hdkyl_year_fields(ctx)


# --- adjust hooks ---


def _resolve_ttg_type(category: str, medium: str, resolution: str, is_animation: bool) -> str:
    is_bluray = medium in {
        "medium.bluray",
        "medium.uhd_bluray",
        "medium.bluray_diy",
        "medium.uhd_diy",
    }
    is_uhd = medium in {"medium.uhd_bluray", "medium.uhd_diy"} or resolution == "resolution.r2160p"
    if is_animation:
        return "111" if is_bluray else "58"
    if category == "category.movie":
        if is_bluray and is_uhd:
            return "109"
        if is_bluray:
            return "54"
        if resolution == "resolution.r2160p":
            return "108"
        if resolution == "resolution.r720p":
            return "52"
        return "53"
    if category in {"category.documentary", "category.documentaries"}:
        if is_bluray:
            return "67"
        if resolution == "resolution.r720p":
            return "62"
        return "63"
    if category == "category.tv_series":
        return "76" if resolution == "resolution.r720p" else "75"
    if category == "category.tv_shows":
        return "90"
    if category == "category.mv":
        return "59"
    if category == "category.music":
        return "83"
    if category == "category.sports":
        return "57"
    if category == "category.other":
        return "91"
    return ""


def _adjust_ttg(ctx: HookContext, form_fields: dict[str, str]) -> None:
    std = ctx.standardized
    tags = _tag_set(std)
    ttg_type = _resolve_ttg_type(
        _text(std.get("type")),
        _text(std.get("medium")),
        _text(std.get("resolution")),
        _has_animation_tag(std),
    )
    if ttg_type:
        form_fields["type"] = ttg_type
    for key in ("medium", "codec", "audiocodec", "standard"):
        form_fields.pop(key, None)
    imdb_value = form_fields.get("imdb_c", "").strip()
    if imdb_value and "imdb" in imdb_value.lower():
        match = re.search(r"(tt\d{7,})", imdb_value)
        if match:
            form_fields["imdb_c"] = match.group(1)
    douban_value = form_fields.get("douban_id", "").strip()
    if douban_value and "douban" in douban_value.lower():
        match = re.search(r"douban\.com/(?:movie|subject)/(\d+)", douban_value)
        if match:
            form_fields["douban_id"] = match.group(1)
    form_fields.setdefault("nodistr", "yes" if _has_any_tag(tags, ("禁转", "独占")) else "no")
    form_fields.setdefault("hr", "no")
    subtitle = form_fields.get("small_descr", "").strip() or form_fields.get("subtitle", "").strip()
    form_fields.pop("small_descr", None)
    if not subtitle:
        form_fields.pop("subtitle", None)
    else:
        cleaned = " ".join(subtitle.replace("[", "").replace("]", "").split())[:55]
        form_fields["subtitle"] = cleaned


def _adjust_audiences(ctx: HookContext, form_fields: dict[str, str]) -> None:
    tags = _tag_set(ctx.standardized)
    diy = _has_any_tag(tags, ("DIY",)) or any(
        key.startswith("tags[") and value.strip().lower() == "diy"
        for key, value in form_fields.items()
    )
    if diy:
        if form_fields.get("medium_sel") == "12":
            form_fields["medium_sel"] = "13"
        elif form_fields.get("medium_sel") == "1":
            form_fields["medium_sel"] = "14"
    dburl = form_fields.get("dburl", "").strip()
    if dburl:
        match = _DOUBAN_ID_RE.search(dburl)
        if match:
            form_fields["douban_id"] = match.group(1)
    form_fields.pop("dburl", None)
    form_fields.pop("pt_gen", None)
    form_fields.pop("technical_info", None)


def _normalize_ssd_title(title: str) -> str:
    trimmed = title.strip()
    if not trimmed:
        return trimmed
    return " ".join(trimmed.split()).replace(" ", ".")


def _adjust_ssd(ctx: HookContext, form_fields: dict[str, str]) -> None:
    title_field = _resolve_field_name(ctx.config, "name", "name")
    if form_fields.get(title_field, "").strip():
        form_fields[title_field] = _normalize_ssd_title(form_fields[title_field])
    source = _text(ctx.standardized.get("source")).lower()
    if source in {"source.china", "source.hongkong", "source.taiwan", "source.hongkong_taiwan"}:
        field_name = "mandarin"
        for key in ("tag.国配", "tag.国语", "国配", "国语"):
            mapped = _exact_lookup(ctx.config.checkbox_tags, key)
            if mapped:
                field_name = mapped
                break
        form_fields.pop(field_name, None)


def _adjust_ourbits(ctx: HookContext, form_fields: dict[str, str]) -> None:
    category_field = _resolve_field_name(ctx.config, "category", "type")
    category = _ourbits_category(ctx)
    if category:
        form_fields[category_field] = category
    url_field = _resolve_field_name(ctx.config, "imdb_url", "url")
    douban_field = _resolve_field_name(ctx.config, "douban_url", "dburl")
    if url_field != douban_field:
        if not form_fields.get(url_field, "").strip() and form_fields.get(douban_field, "").strip():
            form_fields[url_field] = form_fields[douban_field]
        form_fields.pop(douban_field, None)
    form_fields.pop("pt_gen", None)


def _adjust_hdvideo(ctx: HookContext, form_fields: dict[str, str]) -> None:
    if form_fields.get("dburl", "").strip() and not form_fields.get("douban_url", "").strip():
        form_fields["douban_url"] = form_fields["dburl"]
    for key in ("dburl", "title", "technical_info"):
        form_fields.pop(key, None)
    if not form_fields.get("region_sel[4]", "").strip():
        form_fields["region_sel[4]"] = "28"
    if any(key.startswith("style_sel[4]") and value.strip() for key, value in form_fields.items()):
        return
    tags = _tag_set(ctx.standardized)
    if _has_any_tag(tags, ("喜剧", "comedy")):
        style = "2"
    elif _has_any_tag(tags, ("动作", "action")):
        style = "3"
    elif _has_any_tag(tags, ("科幻", "sci-fi", "science fiction")):
        style = "4"
    elif _has_any_tag(tags, ("惊悚", "thriller")):
        style = "5"
    elif _has_any_tag(tags, ("爱情", "romance")):
        style = "7"
    elif _has_any_tag(tags, ("恐怖", "horror")):
        style = "8"
    elif _has_any_tag(tags, ("犯罪", "crime")):
        style = "9"
    elif _has_any_tag(tags, ("悬疑", "mystery")):
        style = "10"
    elif _has_any_tag(tags, ("冒险", "adventure")):
        style = "11"
    elif _has_any_tag(tags, ("MV", "LIVE", "演唱会", "音乐专辑", "音乐")):
        style = "23"
    else:
        category = _text(ctx.standardized.get("type"))
        if category in {"category.mv", "category.music"}:
            style = "23"
        elif category == "category.tv_shows":
            style = "24"
        elif category == "category.sports":
            style = "26"
        else:
            style = "6"
    form_fields["style_sel[4][0]"] = style


def _rebuild_indexed(
    form_fields: dict[str, str],
    base: str,
    values: Sequence[str],
    *,
    remove_prefix: str | None = None,
) -> None:
    prefix = remove_prefix or f"{base}["
    for key in [item for item in form_fields if item.startswith(prefix)]:
        form_fields.pop(key, None)
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        text = value.strip()
        if text and text not in seen:
            seen.add(text)
            ordered.append(text)
    for index, value in enumerate(sorted(ordered)):
        form_fields[f"{base}[{index}]"] = value


def _adjust_longpt(ctx: HookContext, form_fields: dict[str, str]) -> None:
    std = ctx.standardized
    medium = _text(std.get("medium"))
    title = ctx.title
    if medium == "medium.uhd_bluray_remux" or ("uhd" in title.upper() and "remux" in title.upper()):
        form_fields[_resolve_field_name(ctx.config, "medium", "medium_sel[4]")] = "11"
    tags = _tag_set(std)
    rating = _parse_rating_from_text(ctx.raw_description)
    if rating >= 8.0:
        tags.add(_tag_canonical("tag.高分"))
    bitrate = _parse_overall_bitrate(ctx.media_info)
    resolution = _text(std.get("resolution"))
    if (resolution == "resolution.r2160p" and bitrate > 15) or (
        resolution == "resolution.r1080p" and bitrate > 9
    ):
        tags.add(_tag_canonical("tag.高码"))
    tag_mapping = ctx.config.mappings.get("tag", {})
    if not tag_mapping:
        return
    ids: list[str] = []
    for tag in tags:
        for candidate in (tag, f"tag.{tag}"):
            mapped = _pick_mapped_value("tag", tag_mapping, candidate, use_default=False)
            if mapped:
                ids.append(mapped)
                break
    if ids:
        _rebuild_indexed(form_fields, _resolve_tag_base(ctx.config), ids)


def _adjust_luckpt(ctx: HookContext, form_fields: dict[str, str]) -> None:
    tag_mapping = ctx.config.mappings.get("tag", {})
    if not tag_mapping:
        return
    base = _resolve_tag_base(ctx.config)
    prefix = f"{base}["
    english = _exact_lookup(tag_mapping, "tag.英语")
    mandarin = _exact_lookup(tag_mapping, "tag.国语")
    chinese_sub = _exact_lookup(tag_mapping, "tag.中字")
    cantonese = _exact_lookup(tag_mapping, "tag.粤语")
    if not english:
        return
    values = [
        value.strip()
        for key, value in form_fields.items()
        if key.startswith(prefix) and value.strip()
    ]
    chinese_context = any(value in {mandarin, chinese_sub, cantonese} for value in values if value)
    if not chinese_context:
        return
    _rebuild_indexed(
        form_fields, base, [value for value in values if value != english], remove_prefix=prefix
    )


def _adjust_baozi(ctx: HookContext, form_fields: dict[str, str]) -> None:
    tags = _tag_set(ctx.standardized)
    if not _has_any_tag(tags, ("DIY",)):
        return
    medium_field = _resolve_field_name(ctx.config, "medium", "medium_sel[4]")
    current = form_fields.get(medium_field, "").strip()
    if not current:
        return
    mapping = ctx.config.mappings.get("medium", {})
    bluray = _exact_lookup(mapping, "medium.bluray")
    bluray_diy = _exact_lookup(mapping, "medium.bluray_diy")
    uhd = _exact_lookup(mapping, "medium.uhd_bluray")
    uhd_diy = _exact_lookup(mapping, "medium.uhd_diy")
    if current == bluray and bluray_diy:
        form_fields[medium_field] = bluray_diy
    elif current == uhd and uhd_diy:
        form_fields[medium_field] = uhd_diy


def _adjust_cbg(ctx: HookContext, form_fields: dict[str, str]) -> None:
    if not _has_animation_tag(ctx.standardized):
        return
    mapping = ctx.config.mappings.get("type", {})
    anime = _exact_lookup(mapping, "category.anime")
    animation = _exact_lookup(mapping, "category.animation")
    if not anime or not animation:
        return
    category_field = _resolve_field_name(ctx.config, "category", "type")
    tags = _tag_set(ctx.standardized)
    text = f"{ctx.title} {ctx.subtitle}"
    episode_evidence = _has_any_tag(tags, ("分集",)) or bool(
        re.search(r"(?i)\bS\d{1,2}E\d{1,3}(?:\s*[-~]\s*(?:S?\d{1,2})?E?\d{1,3})?\b", text)
        or re.search(r"(?i)\b(?:E[Pp]?|Episode)\s*0?\d{1,3}\b", text)
        or re.search(r"第\s*\d{1,4}\s*[集话話期]", text)
    )
    form_fields[category_field] = animation if episode_evidence else anime


def _adjust_pterclub(ctx: HookContext, form_fields: dict[str, str]) -> None:
    for key in [item for item in form_fields if item.startswith("tags[4][")]:
        form_fields.pop(key, None)
    tags = _expanded_tags(ctx.config, _parse_tags(ctx.standardized.get("tags")))
    mapping = {
        "禁转": "jinzhuan",
        "官方": "guanfang",
        "国语": "guoyu",
        "粤语": "yueyu",
        "中字": "zhongzi",
        "英字": "ensub",
        "应求": "yingqiu",
        "DIY": "diy",
        "原创": "pr",
        "自购": "bim",
        "MV母盘": "mp",
    }
    tag_names = {_tag_canonical(tag) for tag in tags}
    for tag_name, field_name in mapping.items():
        if _tag_canonical(tag_name) in tag_names:
            form_fields[field_name] = "yes"


def _adjust_ptskit(ctx: HookContext, form_fields: dict[str, str]) -> None:
    mapping = ctx.config.mappings.get("tag", {})
    tag_ids: list[str] = []
    reprint = _exact_lookup(mapping, "tag.转载")
    if reprint:
        tag_ids.append(reprint)
    if _has_animation_tag(ctx.standardized):
        value = _exact_lookup(mapping, "tag.动漫")
        if value:
            tag_ids.append(value)
    else:
        category = _text(ctx.standardized.get("type"))
        key = {
            "category.movie": "tag.电影",
            "category.tv_series": "tag.电视剧",
            "category.tv_shows": "tag.综艺",
            "category.game": "tag.游戏",
            "category.music": "tag.音乐",
        }.get(category, "tag.其他")
        value = _exact_lookup(mapping, key)
        if value:
            tag_ids.append(value)
    if tag_ids:
        _rebuild_indexed(form_fields, _resolve_tag_base(ctx.config), tag_ids)


def _normalize_pt52_imdb_url(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered.startswith(("http://", "https://")):
        return text
    match = re.search(r"(?i)(?:tt)?(\d{5,})", text)
    if match:
        return f"https://www.imdb.com/title/tt{match.group(1)}/"
    return ""


def _adjust_pt52(ctx: HookContext, form_fields: dict[str, str]) -> None:
    if not form_fields.get("url", "").strip():
        candidate = _text(ctx.standardized.get("imdb"))
        link = _normalize_pt52_imdb_url(candidate)
        if link:
            form_fields["url"] = link
    medium_field = _resolve_field_name(ctx.config, "medium", "medium_sel")
    standard_field = _resolve_field_name(ctx.config, "resolution", "standard_sel")
    team_field = _resolve_field_name(ctx.config, "team", "team_sel")
    medium = form_fields.get(medium_field, "").strip()
    resolution = form_fields.get(standard_field, "").strip()
    tags = {
        value.strip()
        for key, value in form_fields.items()
        if key.startswith("tags[") and value.strip()
    }
    has_diy = "DIY" in tags
    has_chinese = bool(tags & {"简中", "繁中", "简繁", "国语", "粤语"})
    new_medium = medium
    if medium == "4":
        if resolution == "5":
            new_medium = "5"
    elif medium == "1":
        if resolution == "7":
            new_medium = "13"
        elif has_diy:
            new_medium = "12"
        elif has_chinese:
            new_medium = "15"
    elif medium == "11":
        if has_diy:
            new_medium = "2"
        elif has_chinese:
            new_medium = "14"
    if new_medium != medium:
        form_fields[medium_field] = new_medium
    if form_fields.get(team_field, "").strip() == "6" and new_medium in {"4", "5", "7"}:
        form_fields[team_field] = "7"
    for key in ("technical_info", "dburl", "pt_gen", "title"):
        form_fields.pop(key, None)


def _adjust_xdypt(ctx: HookContext, form_fields: dict[str, str]) -> None:
    del ctx
    for key in (
        "audiocodec",
        "audiocodec_sel",
        "audiocodec_sel[4]",
        "technical_info",
        "title",
    ):
        form_fields.pop(key, None)


def _adjust_crabpt(ctx: HookContext, form_fields: dict[str, str]) -> None:
    del ctx
    form_fields["id"] = "browsecat"
    form_fields["data-mode"] = "4"


def _adjust_hdfans(ctx: HookContext, form_fields: dict[str, str]) -> None:
    std = ctx.standardized
    tags = _expanded_tags(ctx.config, _parse_tags(std.get("tags")))
    tag_names = {_tag_canonical(tag) for tag in tags}
    if {"国语", "粤语", "台配"} & tag_names and "英语" in tag_names:
        tags = [*tags, "tag.中英双语"]
    tag_mapping = ctx.config.mappings.get("tag", {})
    ids: list[str] = []
    for tag in tags:
        candidates = _tag_candidates(tag) + [f"tag.{_tag_canonical(tag)}"]
        for candidate in candidates:
            mapped = _pick_mapped_value("tag", tag_mapping, candidate, use_default=False)
            if mapped:
                ids.append(mapped)
                break
    if ids:
        for key in [item for item in form_fields if item.startswith("tags[")]:
            form_fields.pop(key, None)
        unique = sorted(set(ids))
        for index, tag_id in enumerate(unique):
            form_fields[f"tags[4][{index}]"] = tag_id
    medium_field = _resolve_field_name(ctx.config, "medium", "medium_sel[4]")
    medium = _text(std.get("medium"))
    resolution = _text(std.get("resolution"))
    has_diy = "diy" in tag_names or any("diy" in tag.lower() for tag in tags)
    if medium in {"medium.uhd_bluray", "medium.uhd_diy"}:
        form_fields[medium_field] = "18" if has_diy else "17"
    elif medium in {"medium.bluray", "medium.bluray_diy"}:
        form_fields[medium_field] = "22" if has_diy else "21"
    elif medium == "medium.encode_2160p":
        form_fields[medium_field] = "20"
    elif medium == "medium.encode_720p":
        form_fields[medium_field] = "25"
    elif medium == "medium.encode_1080p":
        form_fields[medium_field] = "24"
    elif medium == "medium.encode":
        if resolution == "resolution.r2160p":
            form_fields[medium_field] = "20"
        elif resolution == "resolution.r720p":
            form_fields[medium_field] = "25"
        else:
            form_fields[medium_field] = "24"


def _hdhome_profile(
    medium: str,
    resolution: str,
    is_pad: bool,
    bluray: str,
    uhd: str,
    remux: str,
    pad: str,
    r720: str,
    r1080: str,
    r2160: str,
    sd: str,
    fallback: str,
) -> str:
    if medium in {"medium.bluray", "medium.bluray_diy"}:
        return bluray or fallback
    if medium in {"medium.uhd_bluray", "medium.uhd_diy"}:
        return uhd or bluray or fallback
    if medium == "medium.remux":
        return remux or fallback
    if is_pad:
        return pad or fallback
    if resolution == "resolution.r720p":
        return r720 or fallback
    if resolution in {"resolution.r1080i", "resolution.r1080p"}:
        return r1080 or fallback
    if resolution in {"resolution.r2160p", "resolution.r4320p"}:
        return r2160 or fallback
    if resolution == "resolution.sd":
        return sd or fallback
    return fallback


def _hdhome_category(ctx: HookContext) -> str:
    std = ctx.standardized
    category = _text(std.get("type"))
    medium = _text(std.get("medium"))
    resolution = _text(std.get("resolution"))
    title = ctx.title.lower()
    description = f"{ctx.raw_description} {ctx.media_info}".lower()
    is_pad = "ipad" in title or title.endswith("pad")
    if _has_animation_tag(std):
        return _hdhome_profile(
            medium,
            resolution,
            is_pad,
            "454",
            "501",
            "448",
            "445",
            "446",
            "447",
            "449",
            "444",
            "447",
        )
    if category == "category.movie":
        return _hdhome_profile(
            medium,
            resolution,
            is_pad,
            "450",
            "499",
            "415",
            "412",
            "413",
            "414",
            "416",
            "411",
            "414",
        )
    if category == "category.tv_series":
        return _hdhome_profile(
            medium,
            resolution,
            is_pad,
            "453",
            "502",
            "437",
            "433",
            "434",
            "436",
            "438",
            "432",
            "436",
        )
    if category == "category.music":
        if "ape" in title:
            return "439"
        if "flac" in title:
            return "440"
        if "mpls" in description:
            return "503"
        return "440"
    if category == "category.mv":
        return "441"
    if category == "category.tv_shows":
        return _hdhome_profile(
            medium, resolution, is_pad, "452", "", "430", "426", "427", "429", "431", "425", "429"
        )
    if category == "category.documentaries":
        return _hdhome_profile(
            medium,
            resolution,
            is_pad,
            "451",
            "500",
            "421",
            "418",
            "419",
            "420",
            "422",
            "417",
            "420",
        )
    if category == "category.study":
        return "409"
    if category == "category.sports":
        return "442" if resolution == "resolution.r720p" else "443"
    return "409"


def _adjust_hdhome(ctx: HookContext, form_fields: dict[str, str]) -> None:
    std = ctx.standardized
    for param, form_key, fallback in (
        ("medium", "medium", "medium_sel"),
        ("resolution", "resolution", "standard_sel"),
        ("video_codec", "video_codec", "codec_sel"),
        ("audio_codec", "audio_codec", "audiocodec_sel"),
    ):
        value = _text(std.get(param))
        if not value:
            continue
        field_name = _resolve_field_name(ctx.config, form_key, fallback)
        if form_fields.get(field_name, "").strip():
            continue
        mapped = _pick_mapped_value(param, ctx.config.mappings.get(param, {}), value)
        if mapped:
            form_fields[field_name] = mapped
    category_field = _resolve_field_name(ctx.config, "category", "type")
    category = _hdhome_category(ctx)
    if category:
        form_fields[category_field] = category
    audio = _text(std.get("audio_codec"))
    lowered_title = ctx.title.lower()
    if audio in {"audio.dts_hd_ma", "audio.dtsx"} and any(
        token in lowered_title for token in ("x 7.1", "x7.1", "ma 7.1", "ma.7.1")
    ):
        form_fields["audiocodec_sel"] = "@index:12"


def _adjust_ptlgs(ctx: HookContext, form_fields: dict[str, str]) -> None:
    del ctx, form_fields


def _adjust_fields_handler(code: str, ctx: HookContext, form_fields: dict[str, str]) -> None:
    handlers = {
        "ttg": _adjust_ttg,
        "audiences": _adjust_audiences,
        "ssd": _adjust_ssd,
        "ourbits": _adjust_ourbits,
        "hdvideo": _adjust_hdvideo,
        "longpt": _adjust_longpt,
        "luckpt": _adjust_luckpt,
        "baozi": _adjust_baozi,
        "cbg": _adjust_cbg,
        "pterclub": _adjust_pterclub,
        "ptskit": _adjust_ptskit,
        "52pt": _adjust_pt52,
        "xdypt": _adjust_xdypt,
        "crabpt": _adjust_crabpt,
        "hdfans": _adjust_hdfans,
        "hdhome": _adjust_hdhome,
        "ptlgs": _adjust_ptlgs,
    }
    handler = handlers.get(code)
    if handler:
        handler(ctx, form_fields)


def _hook_reject(code: str, ctx: HookContext) -> str | None:
    handlers = {
        "ssd": _reject_ssd,
        "ourbits": _reject_ourbits,
        "torrentccf": _reject_torrentccf,
    }
    handler = handlers.get(code)
    return handler(ctx) if handler else None


# ---------------------------------------------------------------------------
# 组装发布表单
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PublishFormResult:
    fields: dict[str, str]
    standardized: dict[str, Any]
    rejection: str | None = None


def _parse_rating_from_text(text: str) -> float:
    for pattern in (r"豆瓣评分[：:]\s*([\d.]+)", r"(?:评分|rating|score)[：:\s]*([\d.]+)"):
        match = re.search(pattern, text or "", re.IGNORECASE)
        if match:
            try:
                value = float(match.group(1))
            except ValueError:
                continue
            if 0 < value <= 10:
                return value
    return 0.0


def _parse_overall_bitrate(media_info: str) -> float:
    normalized = (
        (media_info or "").replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    )
    match = re.search(
        r"Overall\s*bit\s*rate\s*:\s*([\d\s.]+)\s*(Mb/s|kb/s|Kbps|Mbps)", normalized, re.IGNORECASE
    )
    if not match:
        return 0.0
    number = re.sub(r"\s+", "", match.group(1))
    try:
        value = float(number)
    except ValueError:
        return 0.0
    if match.group(2).lower() in {"kb/s", "kbps"}:
        return value / 1000
    return value


def build_publish_form_fields(
    spec: PublishSiteSpec,
    draft_fields: Mapping[str, Any],
    *,
    description: str,
    raw_description: str | None = None,
    media_info: str = "",
    poster_url: str = "",
    image_urls: Sequence[str] = (),
    anonymous: bool = True,
) -> PublishFormResult:
    """按站点规范构造最终提交字段（基础字段 + 维度映射 + 特化钩子）。"""
    config = spec.config
    if config is None:
        return PublishFormResult(fields={}, standardized={}, rejection=None)
    fields: dict[str, Any] = dict(draft_fields)
    standardized = standardize_publish_fields(config, fields)
    title = _text(fields.get("title"))
    subtitle = _text(fields.get("subtitle"))
    statement = _text(fields.get("statement"))
    media_info_text = media_info or _text(fields.get("media_info"))
    raw_desc = raw_description if raw_description is not None else description
    ctx = HookContext(
        spec=spec,
        config=config,
        fields=fields,
        standardized=standardized,
        title=title,
        subtitle=subtitle,
        raw_description=raw_desc,
        statement=statement,
        media_info=media_info_text,
        poster_url=poster_url,
        image_urls=[url for url in image_urls if url],
    )
    rejection = _hook_reject(config.code, ctx)
    if rejection:
        return PublishFormResult(fields={}, standardized=standardized, rejection=rejection)
    desc = description
    override = _description_override(config.code, ctx)
    if override is not None:
        desc = override
    imdb = _text(standardized.get("imdb"))
    douban = _text(standardized.get("douban"))
    form: dict[str, str] = {}

    def put(mapping_key: str, fallback: str, value: str) -> None:
        cleaned = value.strip()
        if not cleaned:
            return
        form[_resolve_field_name(config, mapping_key, fallback)] = cleaned

    put("name", "name", title)
    put("title", "title", title)
    put("small_descr", "small_descr", subtitle)
    put("description", "descr", desc)
    put("imdb_url", "url", imdb)
    put("douban_url", "dburl", douban)
    put("pt_gen", "pt_gen", douban)
    put("technical_info", "technical_info", media_info_text)
    form.update(_resolve_basic_mappings(config, standardized))
    extra = _extra_fields(config.code, ctx, form)
    for key, value in extra.items():
        if key.strip() and value.strip():
            form[key] = value
    _apply_anonymous(config, form, anonymous)
    _adjust_fields_handler(config.code, ctx, form)
    cleaned_fields = {
        key.strip(): value.strip() for key, value in form.items() if key.strip() and value.strip()
    }
    return PublishFormResult(fields=cleaned_fields, standardized=standardized, rejection=None)


# ---------------------------------------------------------------------------
# 站点查重检索计划
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SiteDupePlan:
    label: str
    keyword: str
    search_area: str
    search_area_param: str
    search_path: str
    filters: dict[str, str]


def dupe_title_search_keyword(title: str) -> str:
    trimmed = title.strip()
    if not trimmed:
        return ""
    for index in range(0, max(0, len(trimmed) - 3)):
        chunk = trimmed[index : index + 4]
        if not chunk.isdigit():
            continue
        if index > 0 and trimmed[index - 1] not in {" ", ".", "_"}:
            continue
        keyword = trimmed[:index].strip(" ._")
        if keyword:
            return keyword
        break
    fields = trimmed.split()
    if not fields:
        return ""
    return " ".join(fields[:6])


def extract_douban_id(raw: str) -> str:
    match = _DOUBAN_ID_RE.search(raw or "")
    return match.group(1) if match else ""


def extract_imdb_id(raw: str) -> str:
    match = _IMDB_ID_RE.search(raw or "")
    return match.group(1).lower() if match else ""


def build_dupe_search_filters(
    spec: PublishSiteSpec, form_fields: Mapping[str, str]
) -> dict[str, str]:
    config = spec.config
    if config is None or not config.dupe_check.enabled:
        return {}
    templates = config.dupe_check.param_templates
    if not templates:
        return {}
    filters: dict[str, str] = {}

    def add(dimension: str, fallback_field: str) -> None:
        template = templates.get(dimension, "").strip()
        if not template:
            return
        field_name = config.form_fields.get(dimension, "").strip() or fallback_field
        value = form_fields.get(field_name, "").strip()
        if not value or value.startswith("@index:"):
            return
        if "{value}" in template:
            filters[template.replace("{value}", value)] = "1"
        else:
            filters[template] = value

    add("type", "type")
    add("medium", "medium")
    add("resolution", "standard")
    add("video_codec", "codec")
    add("audio_codec", "audiocodec")
    return filters


def build_dupe_search_plans(
    spec: PublishSiteSpec, draft_fields: Mapping[str, Any]
) -> list[SiteDupePlan]:
    config = spec.config
    if config is None or not config.dupe_check.enabled:
        return []
    result = build_publish_form_fields(spec, draft_fields, description="", raw_description="")
    if result.rejection:
        return []
    fields = result.fields
    standardized = result.standardized
    filters = build_dupe_search_filters(spec, fields)
    search_path = config.dupe_check.search_path.strip() or "torrents.php"
    area_param = config.dupe_check.search_area_param.strip() or "search_area"
    title = _text(standardized.get("title"))
    douban_id = extract_douban_id(_text(standardized.get("douban")))
    imdb_id = extract_imdb_id(_text(standardized.get("imdb")))

    def make(label: str, keyword: str, area: str) -> SiteDupePlan:
        return SiteDupePlan(
            label=label,
            keyword=keyword,
            search_area=area,
            search_area_param=area_param,
            search_path=search_path,
            filters=filters,
        )

    code = config.code
    if code == "audiences":
        keyword = douban_id or imdb_id
        return [make("IMDb/豆瓣 ID 检索", keyword, "2")] if keyword else []
    if code == "luckpt":
        plans: list[SiteDupePlan] = []
        if imdb_id:
            plans.append(make("IMDb ID 检索", imdb_id, "4"))
        keyword = dupe_title_search_keyword(title)
        if keyword:
            plans.append(make("标题检索", keyword, "0"))
        return plans
    areas = dict(config.dupe_check.search_areas)
    if not areas and config.dupe_check.search_area_value:
        value = config.dupe_check.search_area_value
        areas = {"douban": value, "imdb": value}
    if areas.get("douban") and douban_id:
        return [make("豆瓣 ID 检索", douban_id, areas["douban"])]
    if areas.get("imdb") and imdb_id:
        return [make("IMDb ID 检索", imdb_id, areas["imdb"])]
    if areas.get("title"):
        keyword = dupe_title_search_keyword(title)
        if keyword:
            return [make("标题检索兜底", keyword, areas["title"])]
    return []


__all__ = [
    "HookContext",
    "PublishFormResult",
    "SiteDupePlan",
    "build_dupe_search_filters",
    "build_dupe_search_plans",
    "build_publish_form_fields",
    "dupe_title_search_keyword",
    "extract_douban_id",
    "extract_imdb_id",
    "standardize_publish_fields",
    "standardize_source_params",
]
