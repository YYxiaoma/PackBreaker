"""发种素材提取：MediaInfo、截图与文件名标题猜测。

工具缺失时抛出稳定错误，由应用层落为 NEEDS_FIX，不静默产出空素材。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.app.infrastructure.publish_parser import parse_release_fields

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
_POSTER_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
_POSTER_BASENAMES = ("cover", "poster", "folder", "movie", "fanart", "backdrop", "thumb")
_MAX_LOCAL_POSTER_BYTES = 25 * 1024 * 1024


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


def _which_media_tool(name: str) -> str | None:
    """查找媒体工具；服务进程 PATH 往往不含用户级 ~/.local/bin，额外补查常见目录。"""
    found = shutil.which(name)
    if found:
        return found
    for directory in (
        Path.home() / ".local" / "bin",
        Path.home() / "bin",
        Path("/usr/local/bin"),
        Path("/opt/homebrew/bin"),
    ):
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def probe_capabilities(*, refresh: bool = False) -> MediaCapabilities:
    global _CAP_CACHE
    if _CAP_CACHE is not None and not refresh:
        return _CAP_CACHE
    ffmpeg = _which_media_tool("ffmpeg")
    ffprobe = _which_media_tool("ffprobe")
    mediainfo = _which_media_tool("mediainfo")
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
            libplacebo = "libplacebo" in filters
            if libplacebo:
                # 滤镜列表里有 libplacebo 不代表运行环境有可用的 Vulkan 设备，
                # 做一次最小试跑，避免选择 libplacebo 后所有截图都失败。
                try:
                    probe = subprocess.run(
                        [
                            ffmpeg,
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            "color=c=black:s=64x64:d=0.1",
                            "-vf",
                            "libplacebo=tonemapping=bt.2390,scale=64:64",
                            "-frames:v",
                            "1",
                            "-f",
                            "null",
                            "-",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    libplacebo = probe.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    libplacebo = False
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


def find_local_poster(local_root: Path, manifest: Sequence[tuple[str, int]]) -> Path | None:
    """从来源目录中挑选可用的本地海报图（cover.jpg / poster.jpg 等）。

    单视频目录允许使用视频旁的同名封面或 cover/poster/folder 等；
    多视频目录只接受根目录的统一封面，避免从合集里随便抓一张剧照当整包海报。
    """
    try:
        root = local_root.resolve(strict=True)
        if not root.is_dir():
            return None
    except OSError:
        return None
    videos = [
        (relative, size) for relative, size in manifest if is_video_file(relative) and size > 0
    ]
    single_video = len(videos) == 1
    primary_stem = Path(videos[0][0]).stem.casefold() if single_video else ""
    ranked: list[tuple[int, int, int, str, Path]] = []
    for relative, size in manifest:
        path_part = Path(relative)
        suffix = path_part.suffix.casefold()
        if suffix not in _POSTER_EXTENSIONS or size <= 0 or size > _MAX_LOCAL_POSTER_BYTES:
            continue
        depth = len(path_part.parts) - 1
        if depth > 0 and not single_video:
            continue
        stem = path_part.stem.casefold()
        name_rank: int | None = None
        if primary_stem and stem == primary_stem:
            name_rank = 0
        elif stem in _POSTER_BASENAMES:
            name_rank = 1 + _POSTER_BASENAMES.index(stem)
        if name_rank is None:
            continue
        try:
            candidate = (root / relative).resolve(strict=True)
            candidate.relative_to(root)
            if candidate.is_symlink() or not candidate.is_file():
                continue
        except (OSError, ValueError):
            continue
        ranked.append((depth, name_rank, _POSTER_EXTENSIONS.index(suffix), relative, candidate))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[:4])
    return ranked[0][4]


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


_BLACK_FRAME_LUMA_THRESHOLD = 12.0


def _build_screenshot_filter(
    fields: dict[str, Any],
    caps: MediaCapabilities,
    hdr_tonemap: str,
) -> str:
    scale = "scale='min(1920,iw)':-2"
    mode = hdr_tonemap.strip().lower() or "auto"
    if not fields.get("hdr") or mode == "off":
        return scale
    if mode in {"auto", "zscale"} and caps.zscale:
        return (
            "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
            "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p," + scale
        )
    if mode in {"auto", "libplacebo"} and caps.libplacebo:
        return (
            "libplacebo=tonemapping=bt.2390:colorspace=bt709:"
            "color_primaries=bt709:color_trc=bt709," + scale
        )
    return scale


def _frame_luma(ffmpeg: str, image: Path) -> float | None:
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-i",
                str(image),
                "-vf",
                "signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"lavfi\.signalstats\.YAVG=([0-9.]+)", proc.stderr + proc.stdout)
    if match is None:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _shot_is_usable(target: Path, ffmpeg: str, *, filter_black_frames: bool) -> tuple[bool, bool]:
    """返回 (是否可用, 是否因黑帧/纯色被过滤)。"""
    if not target.is_file() or target.stat().st_size < 8192:
        return False, False
    if filter_black_frames:
        luma = _frame_luma(ffmpeg, target)
        if luma is not None and luma < _BLACK_FRAME_LUMA_THRESHOLD:
            return False, True
    return True, False


def analyze_media(
    local_root: Path,
    manifest: Sequence[tuple[str, int]],
    source_name: str,
    out_dir: Path,
    *,
    screenshot_count: int = 10,
    capabilities: MediaCapabilities | None = None,
    filter_black_frames: bool = True,
    hdr_tonemap: str = "auto",
    concurrency: int = 2,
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
    parsed_fields = parse_release_fields(source_name, media_info)
    fields = parsed_fields or _parse_fields(media_info)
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
    vf = _build_screenshot_filter(fields, caps, hdr_tonemap)
    ffmpeg = caps.ffmpeg

    def capture(ordinal: int, timestamp: float) -> tuple[GeneratedScreenshot | None, str | None]:
        target = out_dir / f"screenshot-{ordinal:02d}.jpg"
        attempt = 0
        current = timestamp
        black_filtered = False
        while attempt < 3:
            proc = _run(
                [
                    ffmpeg,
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
                    vf,
                    "-q:v",
                    "2",
                    "-y",
                    str(target),
                ],
                timeout=120,
            )
            if proc.returncode == 0:
                usable, was_black = _shot_is_usable(
                    target, ffmpeg, filter_black_frames=filter_black_frames
                )
                if usable:
                    size = target.stat().st_size
                    return GeneratedScreenshot(str(target), ordinal, size), None
                if was_black:
                    black_filtered = True
                    with contextlib.suppress(OSError):
                        target.unlink()
            attempt += 1
            current = max(0.0, current + 5.0)
        if black_filtered:
            return None, f"第 {ordinal} 张截图疑似黑帧/纯色，已跳过"
        return None, f"第 {ordinal} 张截图生成失败"

    workers = max(1, min(concurrency, 6, wanted))
    results: list[tuple[GeneratedScreenshot | None, str | None]] = []
    if workers == 1:
        results = [capture(index, ts) for index, ts in enumerate(timestamps, start=1)]
    elif workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(
                executor.map(
                    lambda pair: capture(pair[0], pair[1]),
                    enumerate(timestamps, start=1),
                )
            )
    else:
        results = [capture(index, ts) for index, ts in enumerate(timestamps, start=1)]
    shots = [shot for shot, _ in results if shot is not None]
    warnings = [warning for _, warning in results if warning is not None]
    if not shots:
        raise MediaAnalysisError("未能生成任何有效截图")
    return MediaAnalysis(
        title=str(fields.get("title") or guess_title(source_name)),
        media_info=media_info,
        fields=fields,
        screenshots=tuple(shots),
        duration_seconds=duration,
        warnings=tuple(warnings),
    )
