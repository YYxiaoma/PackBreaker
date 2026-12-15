"""跨站辅种 · 统一验证门与执行闭环。

执行顺序固定在代码里，不提供旁路：

1. 取候选 ``.torrent`` 并解析（失败即拒绝，不做名称放行）；
2. 目标下载器同 infohash 去重（已存在只记 ``EXISTS``，不重复 ADD）；
3. 只读文件映射 + Piece/Merkle 完整验证，未达证据等级一律拒绝；
4. 写 journal intent → 暂停 ADD → 回读观测 → 启动做种；
5. 观测不到结果时记 ``RECONCILE_REQUIRED``，由对账接口收敛，不盲目重发。

本模块只读源媒体：不做 Hardlink / COPY 物化，不改动源 inode。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.domain.cross_seeding import (
    CrossSeedCandidateStatus,
    CrossSeedRunResult,
    CrossSeedRunStatus,
    normalize_hash,
    normalize_site_key,
)
from backend.app.domain.cross_seeding_index import HashHitState
from backend.app.domain.file_mapping import (
    AutoMappingDecision,
    SourceFileCandidate,
    auto_map_files,
)
from backend.app.domain.operation import OperationStatus
from backend.app.domain.torrent import TorrentKind
from backend.app.domain.verification import (
    EVIDENCE_VERIFIED_LEVELS,
    DownloaderKind,
    VerificationLevel,
)
from backend.app.infrastructure.adapters.downloaders import (
    QbittorrentAddRequest,
    TransmissionAddRequest,
)
from backend.app.infrastructure.authorized_paths import AuthorizedPathScope
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedCandidate,
    CrossSeedOperationJournal,
    CrossSeedRun,
    new_uuid,
    utc_now,
)
from backend.app.infrastructure.piece_verifier import (
    V1FileMapping,
    verify_hybrid,
    verify_v1_pieces,
    verify_v2_files,
)
from backend.app.infrastructure.source_inventory import (
    current_file_snapshot,
    scan_source_inventory,
)
from backend.app.infrastructure.torrent_parser import parse_torrent

logger = logging.getLogger("packbreaker.cross_seeding")

CROSS_SEED_ADD_OPERATION = "CROSS_SEED_ADD"
CROSS_SEED_OWNERSHIP_TAG = "packbreaker-crossseed"
_MAX_SOURCE_FILES = 20_000
# ADD 完成后下载器可能要几分钟才把大种子挂进列表。1 秒的回读窗口会把慢
# 下载器误判成「回读不到」，留下大量假 RECONCILE_REQUIRED。指数退避到约 9 秒。
_OBSERVE_ATTEMPTS = 6
_OBSERVE_INITIAL_DELAY = 0.2
_OBSERVE_MAX_DELAY = 3.0


class SourcePathUnavailable(RuntimeError):
    """源种子路径在下载器视图里不存在；必须拒绝，不能猜别的目录。"""


class WriteDownloaderService(Protocol):
    def list_downloaders(self) -> list[Any]: ...

    def write_binding(self, downloader_id: str) -> Any: ...


class SiteAdapterProvider(Protocol):
    def enabled_adapters(self) -> tuple[Any, ...]: ...


@dataclass(frozen=True, slots=True)
class CandidateOutcome:
    candidate_id: str
    site_key: str
    status: str
    result: str | None
    error_code: str | None
    detail: str
    journal_id: str | None = None
    torrent_hash: str | None = None
    verification_level: str | None = None
    added: bool = False
    existed: bool = False
    reconcile_required: bool = False

    def as_view(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "site_key": self.site_key,
            "status": self.status,
            "result": self.result,
            "error_code": self.error_code,
            "detail": self.detail,
            "journal_id": self.journal_id,
            "torrent_hash": self.torrent_hash,
            "verification_level": self.verification_level,
        }


def _journal_key(*, run_id: str, info_hash: str, downloader_id: str) -> str:
    raw = f"cross-seed-add-v1|{run_id}|{info_hash}|{downloader_id}"
    return sha256(raw.encode("utf-8")).hexdigest()[:64]


def _snapshot_files(meta: Any) -> str:
    parts = sorted(
        f"{item.path.strip('/')}:{int(item.length)}"
        for item in meta.files
        if not item.padding and not item.zero_length
    )
    return "|".join(parts)


def _v1_mappings(decisions: tuple[AutoMappingDecision, ...]) -> tuple[V1FileMapping, ...]:
    return tuple(
        V1FileMapping(
            item.torrent_path,
            item.state,
            Path(item.source_path) if item.source_path is not None else None,
        )
        for item in decisions
    )


class CrossSeedExecutionService:
    """把候选变成下载器里的做种任务；任何一步不满足安全门都终止该候选。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        downloader_service: WriteDownloaderService,
        site_provider: SiteAdapterProvider,
        *,
        path_scope: AuthorizedPathScope | None = None,
        sample_pieces: int = 0,
        max_candidates: int = 20,
        auto_start: bool = True,
        hash_index: Any | None = None,
    ) -> None:
        if sample_pieces < 0:
            raise ValueError("sample_pieces 不能为负数")
        self._session_factory = session_factory
        self._downloaders = downloader_service
        self._site_provider = site_provider
        self._path_scope = path_scope
        self._sample_pieces = sample_pieces
        self._max_candidates = max(1, min(max_candidates, 100))
        self._auto_start = auto_start
        # 索引命中若 Piece 校验不符，要把这条命中标成无效，避免下次重复取种
        self._hash_index = hash_index

    async def execute_candidates(
        self,
        *,
        run_id: str,
        source: dict[str, Any],
        candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        outcomes: list[CandidateOutcome] = []
        for item in candidates[: self._max_candidates]:
            outcomes.append(await self._execute_one(run_id, source, item))
        return self._finish_run(run_id, outcomes)

    async def reconcile_run(self, *, run_id: str) -> dict[str, Any]:
        """只回读下载器状态来收敛 journal，不重发 ADD。"""

        with self._session_factory() as session:
            journals = list(
                session.scalars(
                    select(CrossSeedOperationJournal).where(
                        CrossSeedOperationJournal.run_id == run_id
                    )
                ).all()
            )
            journal_views = [
                {
                    "id": row.id,
                    "candidate_id": row.candidate_id,
                    "downloader_id": row.downloader_id,
                    "torrent_hash": row.torrent_hash,
                    "status": row.status,
                }
                for row in journals
            ]
        pending = [item for item in journal_views if item["torrent_hash"]]
        if not pending:
            return {"run_id": run_id, "reconciled": 0, "pending": 0}
        observed_by_downloader: dict[str, set[str]] = {}
        for item in pending:
            downloader_id = str(item["downloader_id"])
            if downloader_id in observed_by_downloader:
                continue
            adapter = self._downloaders.write_binding(downloader_id).adapter
            hashes = tuple(
                str(entry["torrent_hash"])
                for entry in pending
                if str(entry["downloader_id"]) == downloader_id and entry["torrent_hash"]
            )
            observed_by_downloader[downloader_id] = {
                state.torrent_hash.lower() for state in await adapter.get_torrents(hashes)
            }
        reconciled = 0
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            for item in pending:
                row = session.get(CrossSeedOperationJournal, str(item["id"]))
                if row is None or row.status != OperationStatus.RECONCILE_REQUIRED.value:
                    continue
                present = str(item["torrent_hash"]).lower() in observed_by_downloader.get(
                    str(item["downloader_id"]), set()
                )
                row.status = (
                    OperationStatus.APPLIED.value if present else OperationStatus.NOOP.value
                )
                row.after_snapshot = {
                    "reconciled_at": now.isoformat(),
                    "present": present,
                }
                row.updated_at = now
                if row.candidate_id:
                    candidate = session.get(CrossSeedCandidate, row.candidate_id)
                    if candidate is not None:
                        candidate.status = (
                            CrossSeedCandidateStatus.ADDED.value
                            if present
                            else CrossSeedCandidateStatus.FAILED.value
                        )
                        candidate.reason = "对账确认已加入" if present else "对账确认未加入"
                        candidate.updated_at = now
                reconciled += 1
            if reconciled:
                self._refresh_run_after_reconcile(session, run_id, now)
            session.commit()
        return {"run_id": run_id, "reconciled": reconciled, "pending": len(pending)}

    @staticmethod
    def _refresh_run_after_reconcile(session: Session, run_id: str, now: datetime) -> None:
        """对账收敛后重算运行结果，避免执行记录永远停在「待对账」。"""

        run = session.get(CrossSeedRun, run_id)
        if run is None or run.result != CrossSeedRunResult.PENDING_RECONCILE.value:
            return
        statuses = [
            row.status
            for row in session.scalars(
                select(CrossSeedCandidate).where(CrossSeedCandidate.run_id == run_id)
            ).all()
        ]
        if CrossSeedCandidateStatus.ADDED.value in statuses:
            run.result = CrossSeedRunResult.SUCCESS.value
            run.error_code = None
            run.error_detail = "对账后确认已加入做种"
        elif statuses and all(
            value
            in {
                CrossSeedCandidateStatus.SKIPPED.value,
                CrossSeedCandidateStatus.REJECTED.value,
                CrossSeedCandidateStatus.FAILED.value,
            }
            for value in statuses
        ):
            run.result = CrossSeedRunResult.FAILED.value
            run.error_code = "CROSS_SEED_RECONCILE_MISSING"
            run.error_detail = "对账确认未加入下载器"
        run.updated_at = now

    async def _execute_one(
        self, run_id: str, source: dict[str, Any], item: dict[str, Any]
    ) -> CandidateOutcome:
        candidate_id = str(item.get("id") or "")
        site_key = normalize_site_key(item.get("site_key"))
        remote_id = str(item.get("remote_torrent_id") or "")

        adapter = self._site_adapter(site_key)
        if adapter is None:
            return self._reject(
                run_id, candidate_id, site_key, "CROSS_SEED_SITE_UNAVAILABLE", "目标站点未启用"
            )
        try:
            payload = await adapter.fetch_torrent(remote_id)
        except Exception as exc:  # noqa: BLE001 - 取种失败只影响该候选
            # 站点明确说「这个种子没了/取不到 bencode」：把索引命中标成已删，
            # 下次召回不会再把它当「该站已覆盖」，从而回退到关键词搜索。
            if getattr(exc, "code", None) in {"SITE_NOT_FOUND", "SITE_INVALID_RESPONSE"}:
                self._mark_index_deleted(source, site_key)
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_SITE_UNAVAILABLE",
                f"取种失败：{_adapter_failure_text(exc)}",
            )
        content = getattr(payload, "content", None)
        if not content:
            return self._reject(
                run_id, candidate_id, site_key, "CROSS_SEED_SITE_UNAVAILABLE", "站点未返回种子内容"
            )
        try:
            meta = parse_torrent(content)
        except Exception as exc:  # noqa: BLE001
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_CANDIDATE_REJECTED",
                f"种子解析失败：{type(exc).__name__}",
            )
        info_hash = str(
            getattr(meta, "v1_info_hash", None) or getattr(meta, "v2_info_hash", "")
        ).lower()
        if not info_hash:
            return self._reject(
                run_id, candidate_id, site_key, "CROSS_SEED_CANDIDATE_REJECTED", "种子缺少 infohash"
            )

        downloader_id = str(source.get("downloader_id") or "")
        if not downloader_id:
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_DOWNLOADER_UNAVAILABLE",
                "源种子缺少下载器标识",
            )
        try:
            binding = self._downloaders.write_binding(downloader_id)
        except Exception as exc:  # noqa: BLE001
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_DOWNLOADER_UNAVAILABLE",
                f"下载器不可用：{type(exc).__name__}",
            )
        downloader_adapter = binding.adapter
        downloader_kind = self._downloader_kind(downloader_id)

        if await self._already_present(downloader_adapter, info_hash):
            self._mark_candidate(
                run_id,
                candidate_id,
                status=CrossSeedCandidateStatus.SKIPPED,
                reason="下载器已存在同 hash 种子",
            )
            return CandidateOutcome(
                candidate_id=candidate_id,
                site_key=site_key,
                status=CrossSeedCandidateStatus.SKIPPED.value,
                result=CrossSeedRunResult.EXISTS.value,
                error_code="CROSS_SEED_ALREADY_EXISTS",
                detail="下载器已存在同 hash 种子，未重复添加",
                torrent_hash=info_hash,
                existed=True,
            )

        try:
            verification = self._verify_against_source(meta, source, binding)
        except SourcePathUnavailable as exc:
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_SOURCE_MISSING",
                str(exc),
                torrent_hash=info_hash,
            )
        except Exception as exc:  # noqa: BLE001 - 映射/读取失败一律拒绝
            self._mark_index_invalid(source, site_key)
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_CANDIDATE_REJECTED",
                f"内容验证无法完成：{type(exc).__name__}",
                torrent_hash=info_hash,
            )
        if verification.level not in EVIDENCE_VERIFIED_LEVELS:
            self._mark_index_invalid(source, site_key)
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_CANDIDATE_REJECTED",
                f"内容证据不足：{verification.level.value}",
                torrent_hash=info_hash,
                verification_level=verification.level,
            )

        save_path = str(source.get("save_path") or "")
        if not save_path:
            return self._reject(
                run_id,
                candidate_id,
                site_key,
                "CROSS_SEED_PLAN_INVALID",
                "源种子缺少保存路径",
                torrent_hash=info_hash,
            )

        journal_id = self._write_intent(
            run_id=run_id,
            candidate_id=candidate_id,
            info_hash=info_hash,
            downloader_id=downloader_id,
            save_path=save_path,
            verification=verification,
            meta=meta,
            site_key=site_key,
            remote_id=remote_id,
        )
        status, detail, error_code = await self._add_and_observe(
            journal_id=journal_id,
            run_id=run_id,
            candidate_id=candidate_id,
            downloader_adapter=downloader_adapter,
            downloader_kind=downloader_kind,
            content=content,
            save_path=save_path,
            info_hash=info_hash,
            verification=verification.level,
        )
        return CandidateOutcome(
            candidate_id=candidate_id,
            site_key=site_key,
            status=status,
            result=(
                CrossSeedRunResult.SUCCESS.value
                if status == CrossSeedCandidateStatus.ADDED.value
                else None
            ),
            error_code=error_code,
            detail=detail,
            journal_id=journal_id,
            torrent_hash=info_hash,
            verification_level=verification.level.value,
            added=status == CrossSeedCandidateStatus.ADDED.value,
            reconcile_required=status == CrossSeedCandidateStatus.FAILED.value
            and error_code == "CROSS_SEED_RECONCILE_REQUIRED",
        )

    def _site_adapter(self, site_key: str) -> Any | None:
        for binding in self._site_provider.enabled_adapters():
            if normalize_site_key(getattr(binding, "site_id", "")) == site_key:
                return binding.adapter
        return None

    def _downloader_kind(self, downloader_id: str) -> DownloaderKind:
        for view in self._downloaders.list_downloaders():
            if view.id == downloader_id:
                return DownloaderKind(view.type)
        return DownloaderKind.QBITTORRENT

    @staticmethod
    async def _already_present(adapter: Any, info_hash: str) -> bool:
        try:
            states = await adapter.get_torrents((info_hash,))
        except Exception:  # noqa: BLE001 - 查重失败不阻断，ADD 自身仍会拒绝重复
            return False
        return any(str(getattr(state, "torrent_hash", "")).lower() == info_hash for state in states)

    def _verify_against_source(self, meta: Any, source: dict[str, Any], binding: Any) -> Any:
        """在源内容根上做只读 Piece / Merkle 全量验证。"""
        root = self._source_root(source, binding)
        sources = self._source_files(root)
        decisions = auto_map_files(meta, sources)
        mappings = _v1_mappings(decisions)
        if meta.torrent_kind is TorrentKind.V1:
            return verify_v1_pieces(meta, mappings, sample_pieces=self._sample_pieces)
        if meta.torrent_kind is TorrentKind.V2:
            return verify_v2_files(meta, mappings)
        return verify_hybrid(meta, mappings)

    def _source_root(self, source: dict[str, Any], binding: Any) -> Path:
        remote_save_path = str(source.get("save_path") or "")
        container_root = Path(binding.container_path(remote_save_path))
        name = str(source.get("name") or "")
        candidate = container_root / name if name else container_root
        if candidate.exists():
            if self._path_scope is not None and candidate.is_dir():
                self._path_scope.resolve_existing_directory(candidate.as_posix())
            return candidate
        # 有些下载器的 save_path 已经指向内容目录/文件本身，再拼一次种子名
        # 才会不存在。仅在这种情况下接受 container_root，绝不退回扫描整个
        # 下载目录 —— 那会把几十万个无关文件拖进 Piece 验证。
        if container_root.exists() and (not name or container_root.name == name):
            if self._path_scope is not None and container_root.is_dir():
                self._path_scope.resolve_existing_directory(container_root.as_posix())
            return container_root
        raise SourcePathUnavailable(f"源种子路径不存在：{candidate.as_posix()}")

    @staticmethod
    def _source_files(root: Path) -> tuple[Any, ...]:
        if root.is_file():
            snapshot = current_file_snapshot(root)
            return (
                SourceFileCandidate(
                    relative_path=root.name,
                    source_path=root.as_posix(),
                    length=snapshot.size,
                    snapshot=snapshot,
                ),
            )
        return scan_source_inventory(root, max_files=_MAX_SOURCE_FILES)

    def _write_intent(
        self,
        *,
        run_id: str,
        candidate_id: str,
        info_hash: str,
        downloader_id: str,
        save_path: str,
        verification: Any,
        meta: Any,
        site_key: str,
        remote_id: str,
    ) -> str:
        key = _journal_key(run_id=run_id, info_hash=info_hash, downloader_id=downloader_id)
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            existing = session.scalar(
                select(CrossSeedOperationJournal).where(
                    CrossSeedOperationJournal.idempotency_key == key
                )
            )
            if existing is not None:
                return existing.id
            row = CrossSeedOperationJournal(
                id=new_uuid(),
                run_id=run_id,
                candidate_id=candidate_id or None,
                idempotency_key=key,
                operation_type=CROSS_SEED_ADD_OPERATION,
                downloader_id=downloader_id,
                torrent_hash=info_hash,
                remote_save_path=save_path,
                verification_level=verification.level.value,
                target={"downloader_id": downloader_id, "save_path": save_path},
                intent={
                    "site_key": site_key,
                    "remote_torrent_id": remote_id,
                    "info_hash": info_hash,
                    "file_signature": _snapshot_files(meta),
                    "total_size": int(getattr(meta, "total_size", 0) or 0),
                    "verification_level": verification.level.value,
                    "skip_checking": False,
                },
                status=OperationStatus.INTENT_RECORDED.value,
                before_snapshot=None,
                after_snapshot=None,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return row.id

    async def _add_and_observe(
        self,
        *,
        journal_id: str,
        run_id: str,
        candidate_id: str,
        downloader_adapter: Any,
        downloader_kind: DownloaderKind,
        content: bytes,
        save_path: str,
        info_hash: str,
        verification: VerificationLevel,
    ) -> tuple[str, str, str | None]:
        added_hash: str | None = None
        error_code: str | None = None
        try:
            if downloader_kind is DownloaderKind.TRANSMISSION:
                result = await downloader_adapter.add_torrent(
                    TransmissionAddRequest(
                        torrent_content=content,
                        save_path=save_path,
                        labels=(CROSS_SEED_OWNERSHIP_TAG,),
                        paused=True,
                    )
                )
                added_hash = result.torrent_hash
                await downloader_adapter.verify_torrent(added_hash)
            else:
                result = await downloader_adapter.add_torrent(
                    QbittorrentAddRequest(
                        torrent_content=content,
                        save_path=save_path,
                        verification_level=verification,
                        skip_checking=False,
                        tags=(CROSS_SEED_OWNERSHIP_TAG,),
                        paused=True,
                    )
                )
                added_hash = result.added_torrent_ids[0] if result.added_torrent_ids else info_hash
        except Exception as exc:  # noqa: BLE001 - 写入结果未知，交给对账
            error_code = "CROSS_SEED_RECONCILE_REQUIRED"
            logger.warning(
                "跨站辅种 ADD 结果未知 run=%s candidate=%s error=%s",
                run_id,
                candidate_id,
                type(exc).__name__,
            )
            self._finish_journal(
                journal_id,
                status=OperationStatus.RECONCILE_REQUIRED,
                after={"error": type(exc).__name__},
                error_code=error_code,
            )
            self._mark_candidate(
                run_id,
                candidate_id,
                status=CrossSeedCandidateStatus.FAILED,
                reason="ADD 结果未知，等待对账",
                error_code=error_code,
            )
            return (
                CrossSeedCandidateStatus.FAILED.value,
                "ADD 未确认，已记入对账队列",
                error_code,
            )

        observed = await self._observe(downloader_adapter, added_hash or info_hash)
        if not observed:
            self._finish_journal(
                journal_id,
                status=OperationStatus.RECONCILE_REQUIRED,
                after={"torrent_hash": added_hash, "observed": False},
                error_code="CROSS_SEED_RECONCILE_REQUIRED",
            )
            self._mark_candidate(
                run_id,
                candidate_id,
                status=CrossSeedCandidateStatus.FAILED,
                reason="ADD 后回读不到任务，等待对账",
                error_code="CROSS_SEED_RECONCILE_REQUIRED",
            )
            return (
                CrossSeedCandidateStatus.FAILED.value,
                "ADD 后回读不到任务，已记入对账队列",
                "CROSS_SEED_RECONCILE_REQUIRED",
            )

        started = False
        if self._auto_start:
            try:
                await downloader_adapter.start_torrent(added_hash or info_hash)
                started = True
            except Exception as exc:  # noqa: BLE001 - 已加入但未启动，仍需对账
                logger.info(
                    "跨站辅种启动做种失败 run=%s candidate=%s error=%s",
                    run_id,
                    candidate_id,
                    type(exc).__name__,
                )
        self._finish_journal(
            journal_id,
            status=OperationStatus.APPLIED,
            after={"torrent_hash": added_hash, "observed": True, "started": started},
            error_code=None,
        )
        self._mark_candidate(
            run_id,
            candidate_id,
            status=CrossSeedCandidateStatus.ADDED,
            reason="已加入下载器并启动做种" if started else "已加入下载器（暂停）",
            error_code=None,
        )
        return (
            CrossSeedCandidateStatus.ADDED.value,
            "已加入下载器并启动做种" if started else "已加入下载器（暂停）",
            None,
        )

    @staticmethod
    async def _observe(adapter: Any, info_hash: str) -> bool:
        delay = _OBSERVE_INITIAL_DELAY
        for attempt in range(_OBSERVE_ATTEMPTS):
            try:
                states = await adapter.get_torrents((info_hash,))
            except Exception:  # noqa: BLE001 - 回读接口抖动时继续退避重试
                logger.debug(
                    "跨站辅种回读失败 info_hash=%s attempt=%s",
                    info_hash,
                    attempt + 1,
                    exc_info=True,
                )
            else:
                if any(
                    str(getattr(state, "torrent_hash", "")).lower() == info_hash for state in states
                ):
                    return True
            if attempt < _OBSERVE_ATTEMPTS - 1:
                await asyncio.sleep(delay)
                delay = min(delay * 2, _OBSERVE_MAX_DELAY)
        return False

    def _finish_journal(
        self,
        journal_id: str,
        *,
        status: OperationStatus,
        after: dict[str, Any],
        error_code: str | None,
    ) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedOperationJournal, journal_id)
            if row is None:
                return
            row.status = status.value
            row.after_snapshot = after
            row.last_error_code = error_code
            row.updated_at = now
            session.commit()

    def _mark_candidate(
        self,
        run_id: str,
        candidate_id: str,
        *,
        status: CrossSeedCandidateStatus,
        reason: str,
        error_code: str | None = None,
    ) -> None:
        if not candidate_id:
            return
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedCandidate, candidate_id)
            if row is None or row.run_id != run_id:
                return
            row.status = status.value
            row.reason = reason
            evidence = dict(row.evidence or {})
            evidence["execution"] = {
                "status": status.value,
                "reason": reason,
                "error_code": error_code,
            }
            row.evidence = evidence
            row.updated_at = now
            session.commit()

    def _reject(
        self,
        run_id: str,
        candidate_id: str,
        site_key: str,
        error_code: str,
        detail: str,
        *,
        torrent_hash: str | None = None,
        verification_level: VerificationLevel | None = None,
    ) -> CandidateOutcome:
        self._mark_candidate(
            run_id,
            candidate_id,
            status=CrossSeedCandidateStatus.REJECTED,
            reason=detail,
            error_code=error_code,
        )
        return CandidateOutcome(
            candidate_id=candidate_id,
            site_key=site_key,
            status=CrossSeedCandidateStatus.REJECTED.value,
            result=CrossSeedRunResult.FAILED.value,
            error_code=error_code,
            detail=detail,
            torrent_hash=torrent_hash,
            verification_level=verification_level.value if verification_level else None,
        )

    def _mark_index_deleted(self, source: dict[str, Any], site_key: str) -> None:
        """取种确认站点已删种/取不到时，把这条索引命中标成 SITE_DELETED。"""

        if self._hash_index is None:
            return
        source_hash = normalize_hash(source.get("torrent_hash"))
        if not source_hash:
            return
        try:
            self._hash_index.mark(source_hash, site_key, HashHitState.SITE_DELETED)
        except Exception as exc:  # noqa: BLE001 - 标记失败不能改变本次拒绝结果
            logger.warning(
                "索引命中删种标记失败 site=%s error_type=%s", site_key, type(exc).__name__
            )

    def _mark_index_invalid(self, source: dict[str, Any], site_key: str) -> None:
        """Piece 校验不符时把索引命中标成无效，7 天内不再为同一 hash 取种。"""

        if self._hash_index is None:
            return
        source_hash = normalize_hash(source.get("torrent_hash"))
        if not source_hash:
            return
        try:
            self._hash_index.mark(source_hash, site_key, HashHitState.INVALID)
        except Exception as exc:  # noqa: BLE001 - 标记失败不能改变本次拒绝结果
            logger.warning(
                "索引命中失效标记失败 site=%s error_type=%s", site_key, type(exc).__name__
            )

    def _finish_run(self, run_id: str, outcomes: list[CandidateOutcome]) -> dict[str, Any]:
        added = sum(1 for item in outcomes if item.added)
        existed = sum(1 for item in outcomes if item.existed)
        reconcile = sum(1 for item in outcomes if item.reconcile_required)
        failed = sum(
            1
            for item in outcomes
            if not item.added and not item.existed and not item.reconcile_required
        )
        if not outcomes:
            result = CrossSeedRunResult.SKIPPED.value
            error_code = "CROSS_SEED_NO_CANDIDATE"
            detail = "没有可执行候选"
        elif added:
            result = CrossSeedRunResult.SUCCESS.value
            error_code = None
            detail = f"成功辅种 {added} 个候选"
        elif reconcile:
            result = CrossSeedRunResult.PENDING_RECONCILE.value
            error_code = "CROSS_SEED_RECONCILE_REQUIRED"
            detail = f"{reconcile} 个候选等待对账"
        elif existed and not failed:
            result = CrossSeedRunResult.EXISTS.value
            error_code = "CROSS_SEED_ALREADY_EXISTS"
            detail = "目标下载器已存在同内容种子"
        else:
            result = CrossSeedRunResult.FAILED.value
            error_code = next(
                (item.error_code for item in outcomes if item.error_code),
                "CROSS_SEED_CANDIDATE_REJECTED",
            )
            detail = next((item.detail for item in outcomes if item.error_code), "全部候选被拒绝")

        journal_ids = [item.journal_id for item in outcomes if item.journal_id]
        torrent_hash = next((item.torrent_hash for item in outcomes if item.torrent_hash), None)
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None:
                return {"run_id": run_id, "accepted": False}
            run.status = CrossSeedRunStatus.COMPLETED.value
            run.result = result
            run.error_code = error_code
            run.error_detail = detail
            run.operation_journal_id = journal_ids[0] if journal_ids else None
            run.torrent_hash = torrent_hash
            run.finished_at = now
            run.duration_ms = max(0, int((now - run.started_at).total_seconds() * 1000))
            run.updated_at = now
            session.commit()
        return {
            "run_id": run_id,
            "accepted": True,
            "result": result,
            "error_code": error_code,
            "detail": detail,
            "added": added,
            "existed": existed,
            "reconcile_required": reconcile,
            "failed": failed,
            "outcomes": [item.as_view() for item in outcomes],
        }


def _adapter_failure_text(exc: Exception) -> str:
    """把站点适配器异常收敛成可展示的原因。

    只带 ``SiteAdapterError`` 的稳定错误码与已脱敏消息（适配器保证消息里不含
    站点响应原文与 announce URL），其它异常仍只暴露类型名，避免把第三方响应
    带进 UI / 执行记录。
    """

    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        message = str(exc).strip().replace("\n", " ")[:120]
        return f"{code}：{message}" if message else code
    return type(exc).__name__
