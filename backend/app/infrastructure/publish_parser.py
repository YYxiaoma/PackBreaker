"""发种文件名 / MediaInfo 结构化解析。

对齐 PT-Nexus 的标题组件解析思路，但不引入外部依赖：
- 保留 ``H.265`` / ``5.1`` 这类编码与声道中的点，其余点分隔转空格；
- 从常见发布名中拆分主标题、季集、年份、分辨率、帧率、片源平台、媒介、HDR、
  视频编码、色深、音频编码、制作组；
- 用 MediaInfo 的首条主音轨、音轨数量、HDR、帧率、色深和分辨率覆盖标题解析，
  避免把 ``DTS 5.1`` 误判成 ``DTS-HD MA``、把 60fps / DoVi 丢掉。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

VIDEO_EXTENSIONS = frozenset(
    {
        ".mkv",
        ".mp4",
        ".m4v",
        ".ts",
        ".m2ts",
        ".avi",
        ".mov",
        ".wmv",
        ".flv",
        ".mpg",
        ".mpeg",
        ".webm",
    }
)

_SPECIAL_RELEASE_GROUPS = (
    "mUHD-FRDS",
    "MNHD-FRDS",
    "￡cXcY-FRDS",
    "DMG&VCB-Studio",
    "VCB-Studio",
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_SEASON_RE = re.compile(r"(?i)\bS\d{1,2}(?:E\d{1,3}(?:[-~]E?\d{1,3})?)?\b")
_RESOLUTION_RE = re.compile(r"(?i)\b(4320p|8k|2160p|4k|1080p|1080i|720p|480p)\b")
_FPS_RE = re.compile(r"(?i)\b(\d{2,3}(?:\.\d+)?)\s*FPS\b")
_BIT_DEPTH_RE = re.compile(r"(?i)\b(8|10|12|16|24)\s*BIT\b")
_AUDIO_COUNT_RE = re.compile(r"(?i)\b(\d+)\s*Audio(?:s)?\b")
_CHANNEL_RE = re.compile(r"(?<!\d)(\d{1,2}\.\d(?:\.\d+)?)(?!\d)")
_COMPLETE_RE = re.compile(r"(?i)(?:^|[^\w])(Complete)(?:$|[^\w])")
_CUT_RE = re.compile(
    r"(?i)(?:^|[^\w])(Theatrical[\s.]?Cut|Directors?[\s.]?Cut|DC|Extended(?:[\s.]?(?:Cut|Edition))?|"
    r"Final[\s.]?Cut|Anniversary[\s.]?Edition|Restored|Remastered|"
    r"Criterion[\s.]?(?:Edition|Collection)|Ultimate[\s.]?Cut|IMAX[\s.]?Edition|"
    r"Open[\s.]?Matte|Unrated(?:[\s.]?Cut)?)(?:$|[^\w])"
)
_HDR_TOKEN_RE = re.compile(
    r"(?i)\b(Dolby\s+Vision|DoVi|DV|HDR10\+|HDRVivid|HDR10|HLG|HDR|SDR|Vivid)\b"
)
_SOURCE_PLATFORMS = (
    "Apple TV+",
    "Amazon",
    "AMC+",
    "Apple",
    "Netflix",
    "Disney+",
    "Disney",
    "Hulu",
    "ATVP",
    "AMZN",
    "DSNP",
    "HMAX",
    "MAX",
    "NF",
    "TX",
    "iQIYI",
    "IQ",
    "YOUKU",
    "YK",
    "TVB",
    "Viu",
    "WeTV",
    "Baha",
    "KKTV",
    "LiTV",
    "MyTVSuper",
    "MyTVS",
    "NowE",
    "NowPlayer",
    "NowPlay",
    "Prime",
    "Crunchyroll",
    "CR",
    "MUBI",
    "DMM",
    "Hami",
    "PCOK",
    "CATCHPLAY",
    "meWATCH",
    "TVING",
    "SEEZN",
    "friDay",
    "ViuTV",
    "MA",
    "iTunes",
    "iT",
    "DNSP",
    "HULU",
    "USA",
    "EUR",
    "JPN",
    "CEE",
    "FRA",
    "LINETV",
    "GBR",
    "GER",
    "CAN",
    "CHN",
    "HKG",
    "ITA",
    "ESP",
    "CR",
    "TVBAnywhere",
)
_SOURCE_PLATFORM_RE = re.compile(
    r"(?i)(?:^|[^\w])(" + "|".join(re.escape(p) for p in _SOURCE_PLATFORMS) + r")(?:$|[^\w])"
)
_RELEASE_VERSION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bREPACK\b"), "REPACK"),
    (re.compile(r"(?i)\bRERIP\b"), "RERIP"),
    (re.compile(r"(?i)\bPROPER\b"), "PROPER"),
    (re.compile(r"(?i)\bREPOST\b"), "REPOST"),
    (re.compile(r"(?i)\bHYBRID\b"), "Hybrid"),
    (re.compile(r"(?i)\bIMAX\b"), "IMAX"),
    (re.compile(r"(?i)\bREMASTER(?:ED)?\b"), "Remastered"),
    (re.compile(r"(?i)\bV\d+\b"), ""),
)

_BLURAY_RE = re.compile(r"(?i)\bBlu[-\s]?ray\b|\bBluRay\b|\bBluray\b")
_WEB_DL_RE = re.compile(r"(?i)\bWEB[-\s]?DL\b|\bWEBDL\b")
_WEBRIP_RE = re.compile(r"(?i)\bWEB[-\s]?RIP\b|\bWEBRip\b")
_REMUX_RE = re.compile(r"(?i)\bREMUX\b")
_UHD_RE = re.compile(r"(?i)\bUHD\b|\b2160p\b|\b4K\b")

_MEDIA_SECTION_RE = re.compile(
    r"^(General|Video|Audio(?:\s*#\d+)?|Text(?:\s*#\d+)?|Menu|Chapters)$", re.I
)


def _strip_extension(name: str) -> str:
    cleaned = name.strip()
    if Path(cleaned).suffix.lower() in VIDEO_EXTENSIONS:
        cleaned = Path(cleaned).stem
    return cleaned


def _is_technical_word(word: str) -> bool:
    text = word.strip()
    if not text:
        return True
    if _SEASON_RE.fullmatch(text) or re.fullmatch(r"(?i)E\d{1,3}", text):
        return True
    if re.fullmatch(r"(?i)[\.\(]?(19|20)\d{2}[\.\)]?", text):
        return True
    if _RESOLUTION_RE.fullmatch(text) or _FPS_RE.fullmatch(text) or _BIT_DEPTH_RE.fullmatch(text):
        return True
    if _is_media_only_text(text) or _extract_hdr(text) or _extract_source_platform(text, ""):
        return True
    if _extract_video_codec(text) or _extract_audio_title(text):
        return True
    return bool(_COMPLETE_RE.search(" " + text + " ") or _extract_release_version(text))


def _is_media_only_text(text: str) -> bool:
    upper = text.upper()
    tokens = (
        "WEB-DL",
        "WEBDL",
        "WEBRIP",
        "BLURAY",
        "BLU-RAY",
        "REMUX",
        "HDTV",
        "UHDTV",
        "BDRIP",
        "DVDRIP",
        "TVRIP",
        "DVD5",
        "DVD9",
    )
    return any(token in upper for token in tokens)


def _normalize_dots(text: str) -> str:
    """点分隔转空格，但保留 H.264/H.265 与 5.1/7.1.4 这类点。"""
    chars = list(text.strip())
    for index, char in enumerate(chars):
        if char != ".":
            continue
        left_start = index
        while left_start > 0 and chars[left_start - 1].isdigit():
            left_start -= 1
        right_end = index + 1
        while right_end < len(chars) and chars[right_end].isdigit():
            right_end += 1
        left_digits = index - left_start
        right_digits = right_end - (index + 1)
        if 1 <= left_digits <= 2 and 1 <= right_digits <= 2:
            continue
        prefix = "".join(chars[:index])
        suffix = "".join(chars[index + 1 :])
        if re.search(r"(?i)H$", prefix) and re.match(r"26[45](?!\d)", suffix):
            continue
        chars[index] = " "
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _strip_leading_cjk(title: str) -> str:
    words = title.split()
    if len(words) < 2:
        return title
    latin_index = None
    for index, word in enumerate(words):
        if word and word[0].isascii() and word[0].isalpha():
            latin_index = index
            break
    if latin_index is None or latin_index == 0:
        return title
    prefix = " ".join(words[:latin_index])
    if not _CJK_RE.search(prefix):
        return title
    if _is_technical_word(words[latin_index]):
        return title
    return " ".join(words[latin_index:])


def _normalize_title_for_parsing(title: str) -> str:
    normalized = _normalize_dots(_strip_extension(title))
    if not normalized:
        return ""
    return _strip_leading_cjk(normalized)


def _split_title_and_team(title: str) -> tuple[str, str]:
    trimmed = title.strip()
    if not trimmed:
        return "", ""
    lowered = trimmed.lower()
    for group in sorted(_SPECIAL_RELEASE_GROUPS, key=len, reverse=True):
        for sep in (" ", "-"):
            suffix = (sep + group).lower()
            if lowered.endswith(suffix):
                return trimmed[: -len(suffix)].strip(), group
    rejected = {
        "dl",
        "rip",
        "ray",
        "hd",
        "hdma",
        "hr",
        "ma",
        "x",
        "xll",
        "3",
        "264",
        "265",
        "h264",
        "h265",
        "avc",
        "hevc",
        "dts",
        "ddp",
        "dd",
        "aac",
        "flac",
        "atmos",
        "remux",
        "web",
        "webrip",
        "webdl",
        "bdrip",
        "hdr",
        "hdr10",
        "dovi",
        "dv",
    }
    for index, char in enumerate(trimmed):
        if char not in "-@":
            continue
        before = trimmed[:index].strip()
        after = trimmed[index + 1 :].strip()
        if not before or not after:
            continue
        if any(ch.isspace() for ch in after):
            continue
        if char == "-" and before.upper().endswith("DTS") and after.upper().startswith("HD"):
            continue
        if char == "-" and before.upper().endswith("WEB") and after.upper().startswith("DL"):
            continue
        if char == "-" and before.upper().endswith("BLU") and after.upper().startswith("RAY"):
            continue
        if char == "-" and before.upper().endswith("E") and after.upper().startswith("AC"):
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,30}", after):
            continue
        if after.lower() in rejected:
            continue
        return before, after
    return trimmed, ""


def _extract_season_episode(title: str) -> tuple[str, str]:
    match = _SEASON_RE.search(title)
    if not match:
        return "", title
    value = match.group(0).upper().replace(" ", "")
    updated = (title[: match.start()] + " " + title[match.end() :]).strip()
    return value, re.sub(r"\s+", " ", updated)


def _extract_year(title: str) -> tuple[str, str]:
    for match in re.finditer(r"(?<!\d)((?:19|20)\d{2})(?!\d)", title):
        start, end = match.span(1)
        before_char = title[start - 1] if start > 0 else ""
        after_char = title[end] if end < len(title) else ""
        if start > 0 and before_char not in " .(":
            continue
        if end < len(title) and after_char not in " .)":
            continue
        year = match.group(1)
        if not 1900 <= int(year) <= 2035:
            continue
        updated = (title[:start] + " " + title[end:]).strip()
        return year, re.sub(r"\s+", " ", updated)
    return "", title


def _extract_cut_version(title: str) -> tuple[str, str]:
    match = _CUT_RE.search(title)
    if not match:
        return "", title
    raw = re.sub(r"[\s.]+", " ", match.group(1)).strip()
    updated = (title[: match.start()] + " " + title[match.end() :]).strip()
    return raw, re.sub(r"\s+", " ", updated)


def _extract_completion(title: str) -> str:
    match = _COMPLETE_RE.search(title)
    return match.group(1) if match else ""


def _extract_release_version(title: str) -> str:
    parts: list[str] = []
    for pattern, label in _RELEASE_VERSION_PATTERNS:
        if not pattern.search(title):
            continue
        if label:
            parts.append(label)
        else:
            parts.append(pattern.search(title).group(0).upper())  # type: ignore[union-attr]
    return " ".join(dict.fromkeys(part for part in parts if part))


def _extract_resolution(title: str) -> str:
    match = _RESOLUTION_RE.search(title)
    if not match:
        return ""
    token = match.group(1)
    if token.lower() in {"8k", "4k"}:
        return token.upper()
    return token.lower()


def _extract_fps(title: str) -> str:
    match = _FPS_RE.search(title)
    if not match:
        return ""
    value = match.group(1)
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return f"{value}fps"


def _extract_source_platform(title: str, team: str) -> str:
    search_text = title
    year_match = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", title)
    if year_match:
        tech_start = year_match.end()
        res_match = _RESOLUTION_RE.search(title)
        if res_match and res_match.end() < tech_start:
            tech_start = res_match.end()
        if 0 <= tech_start <= len(title):
            search_text = title[tech_start:]
    search_text = re.sub(r"(?i)\bDTS[:\-\s.]*HD[:\-\s.]*MA\b", "DTS-HD", search_text)
    team_keywords = {part for part in re.split(r"[@\-\s]+", team.strip()) if part}
    for match in _SOURCE_PLATFORM_RE.finditer(search_text):
        value = match.group(1).strip()
        if value and value.lower() not in {item.lower() for item in team_keywords}:
            return value
    return ""


def _extract_medium(title: str, media_info: str = "") -> str:
    upper = title.upper()
    media_upper = media_info.upper()
    combined = upper + " " + media_upper
    if _REMUX_RE.search(title) or "REMUX" in media_upper:
        if _UHD_RE.search(title) or "2160" in media_upper:
            return "UHD REMUX"
        return "Blu-ray REMUX"
    if _WEB_DL_RE.search(title) or "WEB-DL" in media_upper or "WEBDL" in media_upper:
        return "WEB-DL"
    if _WEBRIP_RE.search(title) or "WEBRIP" in media_upper:
        return "WEBRip"
    if re.search(r"(?i)\bBDRIP\b|\bBD[-\s]?RIP\b", title):
        return "BDRip"
    if re.search(r"(?i)\bTVRIP\b|\bTV[-\s]?RIP\b", title):
        return "TVRip"
    if re.search(r"(?i)\bDVDRIP\b|\bDVD[-\s]?RIP\b", title):
        return "DVDRip"
    if _BLURAY_RE.search(title):
        if _UHD_RE.search(title):
            return "UHD Blu-ray"
        return "Blu-ray"
    if re.search(r"(?i)\bUHDTV\b", title):
        return "UHDTV"
    if re.search(r"(?i)\bHDTV\b", title):
        return "HDTV"
    if re.search(r"(?i)\bDVD(?:5|9)?\b", title):
        return "DVD"
    if "WEB-DL" in combined:
        return "WEB-DL"
    return ""


def _extract_video_codec(title: str, media_format: str = "") -> str:
    upper = title.upper()
    media_upper = media_format.upper()
    if "AV1" in upper or "AV1" in media_upper:
        return "AV1"
    if "VP9" in upper or "VP9" in media_upper:
        return "VP9"
    if "AVS2" in upper:
        return "AVS2"
    if "X265" in upper:
        return "x265"
    if "H.265" in upper or re.search(r"\bH265\b", upper):
        return "H.265"
    if "X264" in upper:
        return "x264"
    if "H.264" in upper or re.search(r"\bH264\b", upper) or "AVC" in upper:
        return "H.264"
    if "HEVC" in upper or "HEVC" in media_upper:
        return "HEVC"
    if "AVC" in media_upper:
        return "AVC"
    if "VC-1" in upper or re.search(r"\bVC1\b", upper):
        return "VC-1"
    if "MPEG-2" in upper or "MPEG VIDEO" in media_upper:
        return "MPEG-2"
    if "MPEG-4" in media_upper or "AVC" in media_upper:
        return "H.264"
    return ""


def _normalize_video_codec_by_medium(codec: str, medium: str) -> str:
    if not codec:
        return ""
    upper = codec.upper()
    if upper in {"AV1", "VP9", "AVS2", "VC-1", "MPEG-2"}:
        return codec
    family = (
        "h265"
        if upper in {"HEVC", "H.265", "H265", "X265"}
        else ("h264" if upper in {"AVC", "H.264", "H264", "X264"} else "")
    )
    if not family:
        return codec
    medium_upper = medium.upper()
    if "WEB-DL" in medium_upper or "WEBDL" in medium_upper or "HDTV" in medium_upper:
        return "H.265" if family == "h265" else "H.264"
    if any(token in medium_upper for token in ("REMUX", "BLU-RAY", "BLURAY", "UHD")):
        return "HEVC" if family == "h265" else "AVC"
    if "RIP" in medium_upper:
        return "x265" if family == "h265" else "x264"
    return "H.265" if family == "h265" else "H.264"


def _extract_video_format(title: str) -> str:
    if re.search(r"(?i)\bHSBS\b", title):
        return "HSBS"
    if re.search(r"(?i)\b3D\b", title):
        return "3D"
    return ""


def _extract_hdr(text: str) -> str:
    if not text:
        return ""
    upper = text.upper()
    has_dovi = bool(re.search(r"(?i)DOLBY\s+VISION|\bDOVI\b|\bDV\b", text))
    has_hdr10_plus = "HDR10+" in upper
    has_hdr10 = bool(re.search(r"(?i)\bHDR10\b|\bHDR\b", text))
    has_hlg = bool(re.search(r"(?i)\bHLG\b", text))
    has_vivid = "HDRVIVID" in upper or bool(re.search(r"(?i)\bVIVID\b", text))
    has_sdr = bool(re.search(r"(?i)\bSDR\b", text))
    if has_dovi and has_hdr10_plus:
        return "DoVi HDR10+"
    if has_dovi and has_hdr10:
        return "DoVi HDR"
    if has_dovi:
        return "DoVi"
    if has_hdr10_plus:
        return "HDR10+"
    if has_vivid:
        return "HDR Vivid"
    if has_hdr10:
        return "HDR10" if "HDR10" in upper else "HDR"
    if has_hlg:
        return "HLG"
    if has_sdr:
        return "SDR"
    return ""


def _extract_bit_depth(title: str) -> str:
    match = _BIT_DEPTH_RE.search(title)
    return f"{match.group(1)}bit" if match else ""


def _audio_codecs_from_title(title: str) -> tuple[str, int]:
    upper = title.upper()
    if "DTS-HD MA" in upper or "DTS-HDMA" in upper or "DTSHDMA" in upper or "DTS XLL" in upper:
        return "DTS-HD MA", title.upper().find("DTS")
    if "DTS-HD HR" in upper or "DTS-HDHR" in upper or "DTSHDHR" in upper:
        return "DTS-HD HR", title.upper().find("DTS")
    if "DTS:X" in upper or re.search(r"\bDTS\s*X\b", title):
        return "DTS:X", title.upper().find("DTS")
    if "DTS" in upper:
        return "DTS", title.upper().find("DTS")
    if "TRUEHD" in upper:
        return "TrueHD", title.upper().find("TRUEHD")
    ddp_tokens = ("DDP", "E-AC-3", "EAC3", "DD+", "DD＋", "DD﹢")
    if any(token in upper for token in (*ddp_tokens, "DOLBY DIGITAL PLUS")):
        positions = [upper.find(token) for token in ddp_tokens if upper.find(token) >= 0]
        return "DDP", min(positions or [0])
    if re.search(r"(?i)(?:^|[^\w])DD(?:$|[^\w])", title) or "AC-3" in upper or "AC3" in upper:
        return "DD", max(upper.find("AC-3"), upper.find("AC3"), upper.find("DD"))
    for codec, token in (
        ("FLAC", "FLAC"),
        ("AAC", "AAC"),
        ("LPCM", "LPCM"),
        ("LPCM", "PCM"),
        ("ALAC", "ALAC"),
        ("APE", "APE"),
        ("WAV", "WAV"),
        ("OGG", "OGG"),
        ("DSD", "DSD"),
        ("Opus", "OPUS"),
        ("MP3", "MP3"),
    ):
        if token in upper:
            return codec, upper.find(token)
    return "", -1


def _channel_layout_from_count(count: int) -> str:
    return {8: "7.1", 6: "5.1", 2: "2.0", 1: "1.0"}.get(count, f"{count}.0")


def _channel_layout_from_media(layout: str, count_line: str) -> str:
    layout = layout.strip()
    if layout:
        parts = layout.upper().split()
        if parts:
            if "LFE" in parts:
                return f"{len(parts) - 1}.1"
            return f"{len(parts)}.0"
    match = re.search(r"(\d+)", count_line)
    if match:
        return _channel_layout_from_count(int(match.group(1)))
    return ""


def _extract_audio_title(title: str) -> dict[str, str]:
    codec, pos = _audio_codecs_from_title(title)
    if not codec:
        return {}
    search_start = pos + len(codec) if pos >= 0 else 0
    tail = title[search_start:]
    channel_match = _CHANNEL_RE.search(tail)
    channel = channel_match.group(1) if channel_match else ""
    has_atmos = bool(re.search(r"(?i)\bATMOS\b|Dolby\s+Atmos", title))
    count_match = _AUDIO_COUNT_RE.search(title)
    count = ""
    if count_match:
        count_number = count_match.group(1)
        suffix = "s" if int(count_number) != 1 else ""
        count = f"{count_number}Audio{suffix}"
    parts = [codec]
    if channel:
        parts.append(channel)
    if has_atmos:
        parts.append("Atmos")
    title_audio = " ".join(parts)
    display = title_audio + (f" {count}" if count else "")
    return {
        "codec": codec,
        "channel": channel,
        "atmos": "1" if has_atmos else "",
        "count": count,
        "title_audio": title_audio,
        "display": display,
    }


# ---------------------------------------------------------------------------
# MediaInfo 解析
# ---------------------------------------------------------------------------


def _media_sections(media_info: str) -> list[tuple[str, dict[str, str]]]:
    sections: list[tuple[str, list[str]]] = []
    current_kind = ""
    current_lines: list[str] = []
    for raw_line in media_info.splitlines():
        stripped = raw_line.strip()
        if _MEDIA_SECTION_RE.match(stripped) and ":" not in stripped:
            if current_kind:
                sections.append((current_kind, current_lines))
            current_kind = stripped
            current_lines = []
            continue
        if current_kind and stripped:
            current_lines.append(stripped)
    if current_kind:
        sections.append((current_kind, current_lines))
    parsed: list[tuple[str, dict[str, str]]] = []
    for kind, lines in sections:
        kv: dict[str, str] = {}
        for line in lines:
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            kv[key.strip().lower()] = value.strip()
        parsed.append((kind, kv))
    return parsed


def _media_audio_codec(kv: dict[str, str]) -> tuple[str, bool]:
    fmt = kv.get("format", "")
    info = kv.get("format/info", "")
    profile = kv.get("format profile", "")
    commercial = kv.get("commercial name", "")
    codec_id = kv.get("codec id", "")
    full = " ".join((fmt, info, profile, commercial, codec_id)).upper()
    if any(token in full for token in ("JPEG", "PNG", "PGS", "ASS", "SSA", "TIMECODE")):
        return "", False
    has_atmos = "JOC" in full or "ATMOS" in full or "OBJECT CODING" in full
    is_dts_hd_ma = "DTS-HD" in full and ("MASTER" in full or " MA" in full or "XLL" in full)
    if is_dts_hd_ma and "DTS:X" not in full:
        codec = "DTS-HD MA"
    elif "DTS-HD" in full and ("HIGH" in full or "HR" in full):
        codec = "DTS-HD HR"
    elif "DTS:X" in full or re.search(r"\bDTS\s+X\b", full):
        codec = "DTS:X"
    elif "DTS" in full:
        codec = "DTS"
    elif "TRUEHD" in full:
        codec = "TrueHD"
    elif "E-AC-3" in full or "EAC3" in full or "AC-3 JOC" in full or "DIGITAL PLUS" in full:
        codec = "DDP"
    elif "AC-3" in full or "AC3" in full or "DOLBY DIGITAL" in full:
        codec = "DD"
    elif "FLAC" in full:
        codec = "FLAC"
    elif "AAC" in full:
        codec = "AAC"
    elif "LPCM" in full or re.search(r"\bPCM\b", full):
        codec = "LPCM"
    elif "ALAC" in full:
        codec = "ALAC"
    elif "OPUS" in full:
        codec = "Opus"
    elif "VORBIS" in full or "OGG" in full:
        codec = "OGG"
    elif "DSD" in full:
        codec = "DSD"
    elif "AV3A" in full:
        codec = "AV3A"
    elif "MPEG AUDIO" in full or "MP3" in full:
        codec = "MP3"
    elif "APE" in full:
        codec = "APE"
    elif "WAV" in full or "WAVE" in full:
        codec = "WAV"
    else:
        codec = ""
    return codec, has_atmos


_AUDIO_PRIORITY = {
    "DTS-HD MA": 140,
    "DTS:X": 138,
    "TrueHD": 126,
    "DTS-HD HR": 124,
    "DTS": 115,
    "DDP": 88,
    "FLAC": 84,
    "DD": 60,
    "AAC": 55,
    "LPCM": 50,
    "ALAC": 48,
    "Opus": 45,
    "OGG": 35,
    "MP3": 30,
}


def _media_audio_info(
    sections: list[tuple[str, dict[str, str]]], title_audio: dict[str, str]
) -> dict[str, str]:
    audio_sections = [kv for kind, kv in sections if kind.lower().startswith("audio")]
    tracks: list[dict[str, Any]] = []
    for kv in audio_sections:
        codec, has_atmos = _media_audio_codec(kv)
        if not codec:
            continue
        layout = _channel_layout_from_media(kv.get("channel layout", ""), kv.get("channel(s)", ""))
        if not layout:
            title_match = _CHANNEL_RE.search(kv.get("title", ""))
            if title_match:
                layout = title_match.group(1)
        if not layout:
            layout = "2.0"
        tracks.append(
            {
                "codec": codec,
                "channel": layout,
                "atmos": has_atmos or bool(re.search(r"(?i)atmos|全景声", kv.get("title", ""))),
                "language": kv.get("language", ""),
                "title": kv.get("title", ""),
                "score": _AUDIO_PRIORITY.get(codec, 40) + (20 if has_atmos else 0),
            }
        )
    if not tracks:
        return {}
    best = max(tracks, key=lambda item: item["score"])
    count = len(tracks)
    parts = [best["codec"], best["channel"]]
    if best["atmos"]:
        parts.append("Atmos")
    title_audio_display = " ".join(part for part in parts if part)
    display_parts = list(parts)
    if count > 1:
        display_parts.append(f"{count}Audios")
    return {
        "codec": best["codec"],
        "channel": best["channel"],
        "atmos": "1" if best["atmos"] else "",
        "count": f"{count}Audios" if count > 1 else "",
        "title_audio": title_audio_display,
        "display": " ".join(part for part in display_parts if part),
        "track_count": str(count),
        "first_language": best["language"],
        "first_title": best["title"],
        "languages": ",".join(str(item["language"]) for item in tracks if item["language"]),
        "titles": " ".join(str(item["title"]) for item in tracks if item["title"]),
    }


def _media_video_info(
    sections: list[tuple[str, dict[str, str]]],
) -> dict[str, Any]:
    video = next((kv for kind, kv in sections if kind.lower().startswith("video")), {})
    if not video:
        return {}
    info: dict[str, Any] = {}
    height_line = video.get("height", "")
    height_match = re.search(r"(\d[\d\s]*)", height_line)
    if height_match:
        height = int(re.sub(r"\D", "", height_match.group(1)))
        if height >= 2000:
            info["resolution"] = "2160p"
        elif height >= 1400:
            info["resolution"] = "1440p"
        elif height >= 1000:
            info["resolution"] = "1080p"
        elif height >= 700:
            info["resolution"] = "720p"
        elif height >= 560:
            info["resolution"] = "576p"
        elif height >= 440:
            info["resolution"] = "480p"
    frame_line = video.get("frame rate", "")
    frame_match = re.search(r"(\d+(?:\.\d+)?)\s*FPS", frame_line, re.I)
    if frame_match:
        value = frame_match.group(1)
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        info["frame_rate"] = f"{value}fps"
    bit_line = video.get("bit depth", "")
    bit_match = re.search(r"(\d+)", bit_line)
    if bit_match:
        info["bit_depth"] = f"{bit_match.group(1)}bit"
    hdr_line = video.get("hdr format", "")
    if hdr_line:
        info["hdr"] = _extract_hdr(hdr_line)
    fmt = video.get("format", "")
    if fmt:
        info["video_codec"] = _extract_video_codec(fmt, fmt)
    return info


def _media_overall_bitrate(media_info: str) -> float | None:
    match = re.search(r"(?im)^\s*Overall bit rate\s*:\s*([\d.,]+)\s*([KMG]b/s|b/s)", media_info)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    unit = match.group(2).lower()
    if unit.startswith("g"):
        return value * 1000
    if unit.startswith("k"):
        return value / 1000
    if unit.startswith("m"):
        return value
    return value / 1_000_000


def _media_subtitle_languages(sections: list[tuple[str, dict[str, str]]]) -> list[str]:
    languages: list[str] = []
    for kind, kv in sections:
        if not kind.lower().startswith("text"):
            continue
        lang = kv.get("language", "")
        if lang:
            languages.append(lang)
    return languages


def parse_release_fields(name: str, media_info: str = "") -> dict[str, Any]:
    """解析文件名/种子名并结合 MediaInfo 生成发种草稿字段。"""
    raw_title = _normalize_title_for_parsing(name)
    if not raw_title:
        return {}
    working, team = _split_title_and_team(raw_title)
    season_episode, working = _extract_season_episode(working)
    year, working = _extract_year(working)
    cut_version, working = _extract_cut_version(working)
    year_display = f"{year} {cut_version}".strip() if cut_version else year
    completion = _extract_completion(working)
    release_version = _extract_release_version(working)
    resolution = _extract_resolution(working)
    frame_rate = _extract_fps(working)
    source_platform = _extract_source_platform(raw_title, team)
    medium = _extract_medium(working, media_info)
    video_format = _extract_video_format(working)
    hdr = _extract_hdr(working)
    bit_depth = _extract_bit_depth(working)
    video_codec = _extract_video_codec(working)
    title_audio = _extract_audio_title(working)

    sections = _media_sections(media_info) if media_info.strip() else []
    video_info = _media_video_info(sections)
    audio_info = _media_audio_info(sections, title_audio)

    if video_info.get("resolution"):
        resolution = str(video_info["resolution"])
    elif resolution:
        pass
    if video_info.get("frame_rate"):
        frame_rate = str(video_info["frame_rate"])
    if video_info.get("bit_depth"):
        bit_depth = str(video_info["bit_depth"])
    if video_info.get("hdr"):
        hdr = str(video_info["hdr"])
    if video_info.get("video_codec"):
        video_codec = str(video_info["video_codec"])
    if audio_info.get("display"):
        audio_display = str(audio_info["display"])
        title_audio_value = str(audio_info["title_audio"])
        audio_codec = str(audio_info["codec"])
    elif title_audio.get("display"):
        audio_display = str(title_audio["display"])
        title_audio_value = str(title_audio["title_audio"])
        audio_codec = str(title_audio["codec"])
    else:
        audio_display = ""
        title_audio_value = ""
        audio_codec = ""

    video_codec = _normalize_video_codec_by_medium(video_codec, medium)

    # 主标题：按 token 扫描到首个技术标签为止，避免 BluRay/Blu-ray 写法差异导致主标题带残留。
    main_words: list[str] = []
    for token in working.split():
        if _is_technical_word(token):
            break
        main_words.append(token)
    main_title = " ".join(main_words).strip(" -@")
    if not main_title:
        main_title = working.strip(" -@")
    if not main_title:
        main_title = raw_title

    # 生成发布标题：主标题 + 年份 + 分辨率 + 帧率 + 媒介 + HDR + 编码 + 色深 + 音频 + 制作组。
    title_parts: list[str] = [main_title]
    if season_episode:
        title_parts.append(season_episode)
    if year_display:
        title_parts.append(year_display)
    if resolution:
        title_parts.append(resolution)
    if frame_rate:
        title_parts.append(frame_rate)
    if source_platform:
        title_parts.append(source_platform)
    if medium:
        title_parts.append(medium)
    if hdr:
        title_parts.append(hdr)
    if video_codec:
        title_parts.append(video_codec)
    if video_format:
        title_parts.append(video_format)
    if bit_depth:
        title_parts.append(bit_depth)
    if title_audio_value:
        title_parts.append(title_audio_value)
    if release_version:
        title_parts.append(release_version)
    if completion:
        title_parts.append(completion)
    canonical_title = " ".join(part for part in title_parts if part)
    if team:
        canonical_title = f"{canonical_title}-{team}" if canonical_title else team
    canonical_title = canonical_title.strip()[:300] or raw_title[:300]

    tags: list[str] = []
    if medium:
        tags.append(medium)
    if hdr and "DOVI" in hdr.upper():
        tags.append("杜比视界")
    elif hdr:
        tags.append(hdr)
    audio_blob = " ".join(
        str(audio_info.get(key, "") or "") for key in ("first_language", "first_title", "titles")
    )
    if re.search(r"(?i)chinese|中文|国语|普通话", audio_blob):
        tags.append("国语")
    if frame_rate:
        fps_match = re.search(r"(\d+(?:\.\d+)?)", frame_rate)
        if fps_match and float(fps_match.group(1)) >= 50:
            tags.append("高帧率")
    bitrate = _media_overall_bitrate(media_info)
    if bitrate is not None and bitrate >= 20:
        tags.append("高码率")
    subtitle_langs = _media_subtitle_languages(sections)
    subtitle_blob = " ".join(subtitle_langs).lower()
    if "chinese" in subtitle_blob or "中文" in subtitle_blob or "zho" in subtitle_blob:
        tags.append("中字")
    if "english" in subtitle_blob or "eng" in subtitle_blob:
        tags.append("英字")
    tags = list(dict.fromkeys(tag for tag in tags if tag))

    category = "tv" if season_episode else "movie"
    return {
        "title": canonical_title,
        "main_title": main_title[:200],
        "subtitle": "",
        "category": category,
        "season_episode": season_episode,
        "year": year,
        "completion_status": completion,
        "release_version": release_version,
        "resolution": resolution,
        "frame_rate": frame_rate,
        "source_platform": source_platform,
        "medium": medium,
        "hdr": hdr,
        "video_codec": video_codec,
        "video_format": video_format,
        "bit_depth": bit_depth,
        "audio_codec": audio_display,
        "audio_title": title_audio_value,
        "audio_codec_base": audio_codec,
        "team": team,
        "source": medium,
        "tags": tags,
    }
