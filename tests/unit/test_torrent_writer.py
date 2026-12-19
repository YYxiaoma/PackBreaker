from __future__ import annotations

import contextlib
import hashlib
from pathlib import Path

import pytest

from backend.app.domain.publish import (
    PublishItemStatus,
    PublishTaskStatus,
    PublishTransitionError,
    aggregate_task_status,
    ensure_item_transition,
    is_task_locked,
)
from backend.app.infrastructure.torrent_writer import (
    TorrentWriteError,
    bdecode,
    bencode,
    build_torrent,
    info_hashes,
    rewrite_torrent_bytes,
    summarize_torrent,
)


def _make_files(root: Path) -> list[str]:
    (root / "a.mkv").write_bytes(b"A" * 40000)
    (root / "sub").mkdir()
    (root / "sub" / "b.nfo").write_bytes(b"hello info")
    return ["a.mkv", "sub/b.nfo"]


def test_bencode_roundtrip() -> None:
    value = {b"a": 1, b"b": [b"x", {b"c": 2}]}
    assert bdecode(bencode(value)) == value


def test_build_v1_multi_file_and_rewrite(tmp_path: Path) -> None:
    root = tmp_path / "Movie.2024"
    root.mkdir()
    manifest = _make_files(root)
    result = build_torrent(
        root,
        manifest,
        fmt="v1",
        source="TEST",
        announce="https://old.example/announce",
        piece_length=65536,
    )
    summary = summarize_torrent(result.torrent_bytes)
    assert summary.name == "Movie.2024"
    assert sorted(summary.files) == [
        ("a.mkv", 40000),
        ("sub/b.nfo", 10),
    ]
    assert result.infohash_v1 == summary.infohash_v1
    assert result.infohash_v2 is None
    assert summary.total_bytes == 40010
    decoded = bdecode(result.torrent_bytes)
    assert isinstance(decoded, dict)
    info = decoded[b"info"]
    assert isinstance(info, dict)
    assert info[b"pieces"] == hashlib.sha1(b"A" * 40000 + b"hello info").digest()

    rewritten = rewrite_torrent_bytes(
        result.torrent_bytes,
        announce="https://new.example/announce",
        info_source="ROUSI",
    )
    rewritten_info = bdecode(rewritten)
    assert isinstance(rewritten_info, dict)
    new_info = rewritten_info[b"info"]
    old_info = decoded[b"info"]
    assert isinstance(new_info, dict) and isinstance(old_info, dict)
    assert new_info[b"pieces"] == old_info[b"pieces"]
    assert new_info[b"source"] == b"ROUSI"
    assert rewritten_info[b"announce"] == b"https://new.example/announce"
    assert info_hashes(rewritten)[0] != result.infohash_v1


def test_build_v2_and_hybrid(tmp_path: Path) -> None:
    root = tmp_path / "Movie.2024"
    root.mkdir()
    manifest = _make_files(root)
    for fmt, expect_v2 in (("v2", True), ("hybrid", True)):
        result = build_torrent(root, manifest, fmt=fmt, piece_length=16384)
        summary = summarize_torrent(result.torrent_bytes)
        assert summary.total_bytes == 40010
        assert (summary.infohash_v2 is not None) is expect_v2
        assert (summary.infohash_v1 is not None) is (fmt != "v2")
    hybrid = build_torrent(root, manifest, fmt="hybrid", piece_length=16384)
    decoded = bdecode(hybrid.torrent_bytes)
    assert isinstance(decoded, dict)
    info = decoded[b"info"]
    assert isinstance(info, dict)
    # 40000 % 16384 != 0 -> hybrid 需要补齐到 piece 边界
    assert any(isinstance(entry, dict) and entry.get(b"attr") == b"p" for entry in info[b"files"])
    assert b"piece layers" in decoded


def test_invalid_format_rejected(tmp_path: Path) -> None:
    root = tmp_path / "x"
    root.mkdir()
    (root / "a.bin").write_bytes(b"1")
    with pytest.raises(TorrentWriteError):
        build_torrent(root, ["missing.bin"], fmt="v1")
    with pytest.raises(TorrentWriteError):
        build_torrent(root, ["a.bin"], fmt="v9")


def test_item_transitions_and_lock() -> None:
    ensure_item_transition(
        PublishItemStatus.ANALYZING.value, PublishItemStatus.PENDING_REVIEW.value
    )
    with pytest.raises(PublishTransitionError):
        ensure_item_transition(
            PublishItemStatus.ANALYZING.value, PublishItemStatus.PUBLISHING.value
        )
    assert is_task_locked([PublishItemStatus.PENDING_REVIEW.value]) is False
    assert (
        is_task_locked([PublishItemStatus.PENDING_REVIEW.value, PublishItemStatus.SUBMITTED.value])
        is True
    )
    assert (
        aggregate_task_status([PublishItemStatus.SEEDING.value, PublishItemStatus.SEEDING.value])
        is PublishTaskStatus.COMPLETED
    )
    assert (
        aggregate_task_status([PublishItemStatus.SEEDING.value, PublishItemStatus.FAILED.value])
        is PublishTaskStatus.PARTIAL_SUCCESS
    )
    assert (
        aggregate_task_status([PublishItemStatus.PUBLISHING.value]) is PublishTaskStatus.PUBLISHING
    )


def test_hybrid_checkpoint_resume_matches_full_build(tmp_path: Path) -> None:
    root = tmp_path / "checkpoint-media"
    root.mkdir()
    (root / "a.bin").write_bytes(b"a" * 50000)
    (root / "b.bin").write_bytes(b"b" * 70000)
    files = ["a.bin", "b.bin"]

    full = build_torrent(root, files, fmt="hybrid", private=True)
    states: list[dict[str, object]] = []

    class StopBuild(Exception):
        pass

    def progress(done: int, total: int) -> None:
        del total
        if done > 50000 and states:
            raise StopBuild

    with contextlib.suppress(StopBuild):
        build_torrent(
            root,
            files,
            fmt="hybrid",
            private=True,
            progress=progress,
            checkpoint_callback=states.append,
        )
    assert states
    resumed = build_torrent(root, files, fmt="hybrid", private=True, checkpoint=states[-1])
    assert resumed.infohash_v1 == full.infohash_v1
    assert resumed.infohash_v2 == full.infohash_v2
    assert resumed.torrent_bytes == full.torrent_bytes
