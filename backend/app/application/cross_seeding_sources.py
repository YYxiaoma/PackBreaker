"""跨站辅种 · 源种子扫描与同内容分组。

只读下载器已完成任务；导出 .torrent 也只读，不改动源 inode。
内容指纹只用于召回与分组，不能替代后续 Piece 验证。
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha1, sha256
from typing import Any, Protocol

from backend.app.domain.cross_seeding import (
    ContentFingerprint,
    CrossSeedStrategyUsed,
    normalize_hash,
    normalize_site_key,
)
from backend.app.domain.torrent_identity import identity_from_comment, identity_from_trackers
from backend.app.infrastructure.adapters.downloaders import (
    DownloaderAdapterError,
    DownloaderTorrent,
)
from backend.app.infrastructure.torrent_parser import parse_torrent

logger = logging.getLogger("packbreaker.cross_seeding")

_SEEDING_STATUSES = frozenset(
    {
        "seeding",
        "seed pending",
        "seed_pending",
        "uploading",
        "stalledup",
        "queuedup",
        "forcedup",
        "pausedup",
        "stoppedup",
        "completed",
    }
)
# Transmission RPC 的 status 是数字码：5=SEED_WAIT、6=SEED。
# qB 返回文本状态；两者必须都认，否则 TR 上几千个已完成种子会被整批漏扫。
_TRANSMISSION_SEEDING_CODES = frozenset({"5", "6"})
_COMPLETION_THRESHOLD = 0.999
_DEFAULT_MAX_EXPORT = 200
# 本地目录回读（Transmission 挂载种子目录）不消耗网络预算，但仍设上限，
# 避免异常大的下载器把一次扫描拖成无界任务。
_MAX_LOCAL_EXPORT = 20000


class CrossSeedSourceReader(Protocol):
    async def read(self) -> list[dict[str, Any]]: ...


class DownloaderSourceService(Protocol):
    def list_downloaders(self) -> list[Any]: ...

    async def list_all_torrents(self, downloader_id: str) -> tuple[DownloaderTorrent, ...]: ...

    def write_binding(self, downloader_id: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class _Collected:
    downloader_id: str
    downloader_name: str
    torrent: DownloaderTorrent
    site_key: str | None
    fingerprint: ContentFingerprint


def _file_signature(name: str, size: int, files: tuple[Any, ...] | None) -> str:
    if files:
        parts = sorted(
            f"{item.path.strip('/')}:{int(item.length)}"
            for item in files
            if not item.padding and not item.zero_length
        )
        if parts:
            return "|".join(parts)
    return f"{name}:{size}"


def _fingerprint(
    torrent: DownloaderTorrent,
    payload: bytes | None,
) -> ContentFingerprint:
    pieces_hash: str | None = None
    v2_merkle_root: str | None = None
    piece_length = 0
    files: tuple[Any, ...] | None = None
    if payload:
        try:
            meta = parse_torrent(payload)
            if meta.v1_piece_hashes:
                pieces_hash = sha1(b"".join(meta.v1_piece_hashes)).hexdigest()
            roots = [item.pieces_root for item in meta.files if item.pieces_root]
            if roots:
                v2_merkle_root = sha256(b"".join(roots)).hexdigest()
            piece_length = meta.piece_length
            files = meta.files
        except Exception as exc:  # noqa: BLE001 - 种子解析失败不能中断整轮扫描
            logger.warning(
                "跨站辅种源种子解析失败 hash=%s error=%s",
                torrent.torrent_hash,
                type(exc).__name__,
            )
    return ContentFingerprint(
        torrent_hash=normalize_hash(torrent.torrent_hash),
        pieces_hash=pieces_hash,
        v2_merkle_root=v2_merkle_root,
        piece_length=piece_length,
        total_size=torrent.size_bytes,
        file_count=len(files) if files else 1,
        file_signature=_file_signature(torrent.name, torrent.size_bytes, files),
    )


def _site_key(torrent: DownloaderTorrent) -> str | None:
    identity = identity_from_comment(torrent.comment)
    if identity is None:
        identity = identity_from_trackers(torrent.tracker_urls or (torrent.tracker,))
    return normalize_site_key(identity.site_key) if identity else None


class CrossSeedSourceScanner:
    def __init__(
        self,
        downloader_service: DownloaderSourceService,
        *,
        max_export: int = _DEFAULT_MAX_EXPORT,
    ) -> None:
        self._downloaders = downloader_service
        self._max_export = max(0, min(max_export, 2000))

    async def scan(self) -> list[dict[str, Any]]:
        collected: list[_Collected] = []
        for view in self._downloaders.list_downloaders():
            if not view.enabled:
                continue
            # 每个下载器独立预算：本地读盘不算网络导出，否则一个几千种的
            # 下载器会把预算吃光，后面的下载器整批退化成名称召回。
            binding = self._downloaders.write_binding(view.id)
            adapter = binding.adapter
            local_export = bool(getattr(adapter, "export_reads_local_torrent", False))
            export_budget = _MAX_LOCAL_EXPORT if local_export else self._max_export
            torrents = await self._downloaders.list_all_torrents(view.id)
            for torrent in torrents:
                if torrent.progress < _COMPLETION_THRESHOLD:
                    continue
                status = torrent.status.strip().lower()
                transmission_seed = (
                    str(getattr(view, "type", "")).upper() == "TRANSMISSION"
                    and status in _TRANSMISSION_SEEDING_CODES
                )
                if status not in _SEEDING_STATUSES and not transmission_seed:
                    continue
                payload: bytes | None = None
                if export_budget > 0:
                    exporter = getattr(adapter, "export_torrent", None)
                    if callable(exporter):
                        try:
                            payload = await exporter(torrent.torrent_hash)
                        except DownloaderAdapterError as exc:
                            if exc.code == "DOWNLOADER_EXPORT_UNSUPPORTED":
                                # 这个下载器整轮都导不出，别再为每条种子白跑一次请求。
                                export_budget = 0
                                logger.warning(
                                    "下载器不支持导出种子，改用名称召回 downloader=%s detail=%s",
                                    view.name,
                                    str(exc),
                                )
                            else:
                                logger.info(
                                    "跨站辅种导出种子失败 hash=%s code=%s",
                                    torrent.torrent_hash,
                                    exc.code,
                                )
                        except Exception as exc:  # noqa: BLE001 - 导出失败降级为名称召回
                            logger.info(
                                "跨站辅种导出种子失败 hash=%s error=%s",
                                torrent.torrent_hash,
                                type(exc).__name__,
                            )
                        finally:
                            export_budget = max(0, export_budget - 1)
                collected.append(
                    _Collected(
                        downloader_id=view.id,
                        downloader_name=view.name,
                        torrent=torrent,
                        site_key=_site_key(torrent),
                        fingerprint=_fingerprint(torrent, payload),
                    )
                )

        groups: dict[str, list[_Collected]] = defaultdict(list)
        for item in collected:
            groups[item.fingerprint.content_key].append(item)

        result: list[dict[str, Any]] = []
        for key, members in groups.items():
            members.sort(
                key=lambda item: item.torrent.added_at or item.torrent.seeding_time_seconds or 0
            )
            representative = members[0]
            strategies = [CrossSeedStrategyUsed.NAME.value]
            if representative.fingerprint.pieces_hash or representative.fingerprint.v2_merkle_root:
                strategies.insert(0, CrossSeedStrategyUsed.PIECES_HASH.value)
            sites = sorted({item.site_key for item in members if item.site_key})
            result.append(
                {
                    "source_key": key,
                    "downloader_id": representative.downloader_id,
                    "downloader_name": representative.downloader_name,
                    "torrent_hash": normalize_hash(representative.torrent.torrent_hash),
                    "site_key": representative.site_key,
                    "name": representative.torrent.name,
                    "size_bytes": representative.torrent.size_bytes,
                    "save_path": representative.torrent.save_path,
                    "strategies": strategies,
                    "seeded_sites": sites,
                    "status": "SCANNED",
                    "member_count": len(members),
                    "fingerprint": {
                        "pieces_hash": representative.fingerprint.pieces_hash,
                        "v2_merkle_root": representative.fingerprint.v2_merkle_root,
                        "piece_length": representative.fingerprint.piece_length,
                        "total_size": representative.fingerprint.total_size,
                        "file_count": representative.fingerprint.file_count,
                        "file_signature": representative.fingerprint.file_signature,
                    },
                }
            )
        result.sort(key=lambda item: (-item["size_bytes"], item["name"]))
        return result


async def scan_cross_seed_sources(
    downloader_service: DownloaderSourceService, *, max_export: int = _DEFAULT_MAX_EXPORT
) -> list[dict[str, Any]]:
    return await CrossSeedSourceScanner(downloader_service, max_export=max_export).scan()


def run_scan(coroutine: Any) -> list[dict[str, Any]]:
    """同步 API 边界使用；事件循环不存在时新建，已有循环由调用方处理。"""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    raise RuntimeError("cross-seed source scan must be awaited inside an event loop")
