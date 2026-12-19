"""发种素材提取：MediaInfo、截图与文件名标题猜测。

工具缺失时抛出稳定错误，由应用层落为 NEEDS_FIX，不静默产出空素材。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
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
_SAMPLE_TOKENS = ("sample", "trailer", "teaser", "featurette")


class MediaToolsMissing(RuntimeError):
    def __init__(self, missing: Sequence[str]) -> None:
        self.missing = tuple(missing)
        super().__init__(f"缺少媒体工具：{', '.join(missing)}")


class MediaAnalysisError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class MediaCapabilities:
    ffmpeg: str | None
    ffprobe: str | None
    mediainfo: str | None
    zscale: bool
    libplacebo: bool

    @property
    def ready(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe and self.mediainfo)

    def as_dict(self) -> dict[str, object]:
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "mediainfo": self.mediainfo,
            "zscale": self.zscale,
            "libplacebo": self.libplacebo,
            "ready": self.ready,
        }


_CAP_CACHE: MediaCapabilities | None = None


def probe_capabilities(*, refresh: bool = False) -> MediaCapabilities:
    global _CAP_CACHE
    if _CAP_CACHE is not None and not refresh:
        return _CAP_CACHE
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    mediainfo = shutil.which("mediainfo")
    zscale = False
    libplacebo = False
    if ffmpeg:
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-filters"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            filters = proc.stdout + proc.stderr
            zscale = " zscale " in filters or "\n zscale " in filters
            libplacebo = "libplacebo" in filters or "libplacebo" in filters
        except (OSError, subprocess.SubprocessError):
            pass
    _CAP_CACHE = MediaCapabilities(ffmpeg, ffprobe, mediainfo, zscale, libplacebo)
    return _CAP_CACHE


@dataclass(frozen=True, slots=True)
class GeneratedScreenshot:
    path: str
    ordinal: int
    bytes: int
    warning: str | None = None


@dataclass(frozen=True, slots=True)
class MediaAnalysis:
    title: str
    media_info: str
    fields: dict[str, Any] = field(default_factory=dict)
    screenshots: tuple[GeneratedScreenshot, ...] = ()
    duration_seconds: float | None = None
    warnings: tuple[str, ...] = ()


def is_video_file(name: str) -> bool:
    return Path(name).suffix.lower() in VIDEO_EXTENSIONS


def pick_primary_video(manifest: Sequence[tuple[str, int]]) -> tuple[str, int] | None:
    candidates: list[tuple[str, int]] = []
    for relative, size in manifest:
        if not is_video_file(relative) or size <= 0:
            continue
        lowered = relative.lower()
        if any(token in lowered for token in _SAMPLE_TOKENS):
            continue
        candidates.append((relative, size))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[1], item[0]))
    return candidates[0]


def guess_title(name: str) -> str:
    stem = name
    if Path(stem).suffix.lower() in VIDEO_EXTENSIONS:
        stem = Path(stem).stem
    cleaned = re.sub(r"[._]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:200] or name[:200]


def sanitize_mediainfo(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if lowered.startswith("complete name") or lowered.startswith("folder name"):
            continue
        if stripped.startswith("File size") and "Bytes" in stripped:
            continue
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def _parse_fields(media_info: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    lowered = media_info.lower()
    if "3840" in media_info or "2160" in media_info or "hevc" in lowered:
        fields.setdefault("resolution", "2160p")
    elif "1920" in media_info or "1080" in media_info:
        fields.setdefault("resolution", "1080p")
    elif "1280" in media_info or "720" in media_info:
        fields.setdefault("resolution", "720p")
    if "hevc" in lowered or "h.265" in lowered or "x265" in lowered:
        fields.setdefault("video_codec", "HEVC")
    elif "avc" in lowered or "h.264" in lowered or "x264" in lowered:
        fields.setdefault("video_codec", "H.264")
    if "truehd" in lowered:
        fields.setdefault("audio_codec", "TrueHD")
    elif "dts-hd ma" in lowered or "dts" in lowered:
        fields.setdefault("audio_codec", "DTS-HD MA")
    elif "e-ac-3" in lowered or "ddp" in lowered or "eac3" in lowered:
        fields.setdefault("audio_codec", "DDP")
    elif "aac" in lowered:
        fields.setdefault("audio_codec", "AAC")
    if "blu-ray" in lowered or "bluray" in lowered or "bdmv" in lowered:
        fields.setdefault("medium", "Blu-ray")
    if "web-dl" in lowered or "webdl" in lowered:
        fields.setdefault("medium", "WEB-DL")
    if "hdr10+" in lowered or "hdr10" in lowered:
        fields.setdefault("hdr", "HDR10")
    return fields


def _run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaAnalysisError(f"执行失败：{args[0]}：{exc}") from exc


def _probe_duration(ffprobe: str, video: Path) -> float | None:
    proc = _run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(video),
        ],
        timeout=30,
    )
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout or "{}")
        raw = payload.get("format", {}).get("duration")
        value = float(raw)
        return value if value > 0 else None
    except (ValueError, TypeError, AttributeError):
        return None


def analyze_media(
    local_root: Path,
    manifest: Sequence[tuple[str, int]],
    source_name: str,
    out_dir: Path,
    *,
    screenshot_count: int = 5,
    capabilities: MediaCapabilities | None = None,
) -> MediaAnalysis:
    caps = capabilities or probe_capabilities()
    missing = [
        tool
        for tool, present in (
            ("ffmpeg", caps.ffmpeg),
            ("ffprobe", caps.ffprobe),
            ("mediainfo", caps.mediainfo),
        )
        if not present
    ]
    if missing:
        raise MediaToolsMissing(missing)
    primary = pick_primary_video(manifest)
    if primary is None:
        raise MediaAnalysisError("种子内未找到可识别的视频文件")
    video = (local_root / primary[0]).resolve()
    if not video.is_file():
        raise MediaAnalysisError(f"主视频不存在：{primary[0]}")
    assert caps.mediainfo and caps.ffmpeg and caps.ffprobe
    info_proc = _run([caps.mediainfo, "--", str(video)], timeout=120)
    if info_proc.returncode != 0 or not info_proc.stdout.strip():
        raise MediaAnalysisError("MediaInfo 提取失败")
    media_info = sanitize_mediainfo(info_proc.stdout)
    fields = _parse_fields(media_info)
    duration = _probe_duration(caps.ffprobe, video)
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = max(1, min(screenshot_count, 10))
    timestamps: list[float] = []
    if duration and duration > 10:
        span = duration
        for index in range(wanted):
            fraction = 0.1 + (0.8 * index / max(1, wanted - 1)) if wanted > 1 else 0.5
            timestamps.append(max(1.0, min(span - 1.0, span * fraction)))
    else:
        timestamps = [0.0] * wanted
    shots: list[GeneratedScreenshot] = []
    warnings: list[str] = []
    for ordinal, timestamp in enumerate(timestamps, start=1):
        target = out_dir / f"screenshot-{ordinal:02d}.jpg"
        attempt = 0
        current = timestamp
        while attempt < 2:
            proc = _run(
                [
                    caps.ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{current:.2f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-map_metadata",
                    "-1",
                    "-vf",
                    "scale='min(1920,iw)':-2",
                    "-q:v",
                    "2",
                    "-y",
                    str(target),
                ],
                timeout=120,
            )
            if proc.returncode == 0 and target.is_file() and target.stat().st_size >= 8192:
                break
            attempt += 1
            current = max(0.0, current + 5.0)
        if target.is_file() and target.stat().st_size >= 8192:
            shots.append(GeneratedScreenshot(str(target), ordinal, target.stat().st_size))
        else:
            warnings.append(f"第 {ordinal} 张截图生成失败")
    if not shots:
        raise MediaAnalysisError("未能生成任何有效截图")
    return MediaAnalysis(
        title=guess_title(source_name),
        media_info=media_info,
        fields=fields,
        screenshots=tuple(shots),
        duration_seconds=duration,
        warnings=tuple(warnings),
    )
