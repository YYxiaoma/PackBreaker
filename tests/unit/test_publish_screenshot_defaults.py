import shutil
from pathlib import Path

import pytest

from backend.app.application.publish import (
    _DEFAULT_SELECTED_SCREENSHOTS,
    DEFAULT_PUBLISH_SETTINGS,
    _default_screenshot_indices,
)
from backend.app.infrastructure import publish_media


def test_screenshot_defaults_generate_ten_and_select_five() -> None:
    assert DEFAULT_PUBLISH_SETTINGS["screenshots"]["default_count"] == 10
    assert _DEFAULT_SELECTED_SCREENSHOTS == 5
    indices = _default_screenshot_indices(10)
    assert len(indices) == 5
    assert indices == sorted(set(indices))
    assert indices[0] == 0 and indices[-1] == 9


def test_screenshot_defaults_keep_all_when_fewer_than_limit() -> None:
    assert _default_screenshot_indices(3) == [0, 1, 2]
    assert _default_screenshot_indices(0) == []


def test_auto_seed_is_enabled_by_default() -> None:
    assert DEFAULT_PUBLISH_SETTINGS["seeding"]["auto_seed"] is True


def test_media_tool_lookup_falls_back_to_user_local_bin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    tool = bin_dir / "ffmpeg"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    assert publish_media._which_media_tool("ffmpeg") == str(tool)


def test_hdr_filter_auto_prefers_zscale_before_libplacebo() -> None:
    caps = publish_media.MediaCapabilities(
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        mediainfo="mediainfo",
        zscale=True,
        libplacebo=True,
    )
    vf = publish_media._build_screenshot_filter({"hdr": "DoVi HDR"}, caps, "auto")
    assert vf.startswith("zscale=")
    assert "tonemap=hable" in vf


def test_hdr_filter_libplacebo_uses_valid_bt2390_constant() -> None:
    caps = publish_media.MediaCapabilities(
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        mediainfo="mediainfo",
        zscale=False,
        libplacebo=True,
    )
    vf = publish_media._build_screenshot_filter({"hdr": "HDR10"}, caps, "auto")
    assert vf.startswith("libplacebo=tonemapping=bt.2390:")
