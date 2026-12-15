from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from backend.app.application.cross_seeding_sources import CrossSeedSourceScanner
from backend.app.infrastructure.adapters.downloaders import (
    DownloaderAdapterError,
    DownloaderTorrent,
)


class _FakeDownloaderService:
    def __init__(
        self,
        torrents: tuple[DownloaderTorrent, ...],
        kind: str = "QBITTORRENT",
        exporter: Any = None,
        local_export: bool = False,
    ) -> None:
        self._torrents = torrents
        self._kind = kind
        self._exporter = exporter
        self._local_export = local_export

    def list_downloaders(self) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(id="downloader-a", name="合成下载器", type=self._kind, enabled=True)
        ]

    async def list_all_torrents(self, downloader_id: str) -> tuple[DownloaderTorrent, ...]:
        assert downloader_id == "downloader-a"
        return self._torrents

    def write_binding(self, downloader_id: str) -> SimpleNamespace:
        adapter = SimpleNamespace()
        if self._exporter is not None:
            adapter.export_torrent = self._exporter
        if self._local_export:
            adapter.export_reads_local_torrent = True
        return SimpleNamespace(adapter=adapter)


def _torrent(hash_value: str, tracker: str) -> DownloaderTorrent:
    return DownloaderTorrent(
        torrent_hash=hash_value,
        name="Movie.A.2024.1080p.BluRay.mkv",
        status="seeding",
        progress=1.0,
        size_bytes=4096,
        category=None,
        tags=(),
        tracker=tracker,
        save_path="/downloads/Movie.A.2024",
        content_path="/downloads/Movie.A.2024/Movie.A.2024.1080p.BluRay.mkv",
        tracker_urls=(tracker,),
    )


def test_scanner_groups_same_content_and_collects_sites() -> None:
    torrents = (
        _torrent("a" * 40, "https://hdtime.org/announce?passkey=x"),
        _torrent("b" * 40, "https://m-team.cc/announce.php?passkey=y"),
    )
    service = _FakeDownloaderService(torrents)
    items = asyncio.run(CrossSeedSourceScanner(service).scan())

    assert len(items) == 1
    item = items[0]
    assert item["member_count"] == 2
    assert item["status"] == "SCANNED"
    assert set(item["seeded_sites"]) == {"hdtime", "mteam"}
    assert item["strategies"] == ["NAME"]


def test_transmission_numeric_seeding_status_is_collected() -> None:
    torrent = _torrent("c" * 40, "https://m-team.cc/announce.php?passkey=y")
    torrent = replace(torrent, status="6")  # Transmission RPC: SEED
    service = _FakeDownloaderService((torrent,), kind="TRANSMISSION")

    items = asyncio.run(CrossSeedSourceScanner(service).scan())

    assert len(items) == 1
    assert items[0]["torrent_hash"] == "c" * 40


def test_transmission_numeric_downloading_status_is_skipped() -> None:
    torrent = _torrent("d" * 40, "https://m-team.cc/announce.php?passkey=y")
    torrent = replace(torrent, status="4")  # Transmission RPC: DOWNLOAD
    service = _FakeDownloaderService((torrent,), kind="TRANSMISSION")

    assert asyncio.run(CrossSeedSourceScanner(service).scan()) == []


def test_unsupported_export_stops_retrying_remaining_torrents() -> None:
    calls: list[str] = []

    async def exporter(torrent_hash: str) -> bytes:
        calls.append(torrent_hash)
        raise DownloaderAdapterError(
            "DOWNLOADER_EXPORT_UNSUPPORTED", "Transmission 4.1 仅返回种子文件路径"
        )

    torrents = tuple(
        _torrent(str(index) * 40, "https://m-team.cc/announce.php?passkey=y")
        for index in range(1, 4)
    )
    service = _FakeDownloaderService(torrents, kind="TRANSMISSION", exporter=exporter)

    items = asyncio.run(CrossSeedSourceScanner(service).scan())

    # 导出整轮不可用：只试一次，三条同名同大小种子仍被归为一组
    assert len(calls) == 1
    assert len(items) == 1
    assert items[0]["member_count"] == 3


def test_local_torrent_export_ignores_network_export_budget() -> None:
    calls: list[str] = []

    async def exporter(torrent_hash: str) -> bytes:
        calls.append(torrent_hash)
        return b"d4:infod4:name1:xee"

    torrents = tuple(
        _torrent(str(index) * 40, "https://m-team.cc/announce.php?passkey=y")
        for index in range(1, 4)
    )
    service = _FakeDownloaderService(
        torrents, kind="TRANSMISSION", exporter=exporter, local_export=True
    )

    items = asyncio.run(CrossSeedSourceScanner(service, max_export=1).scan())

    # 挂载目录读盘不走网络：预算为 1 也仍然逐条导出，不会退化成名称召回。
    assert len(calls) == 3
    assert items[0]["member_count"] == 3
