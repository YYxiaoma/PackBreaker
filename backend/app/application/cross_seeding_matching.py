"""跨站辅种 · 三层召回与候选证据。

召回只负责找到候选，不负责批准加种：
1. 已知映射：拆包模板里人工确认过的「内容 -> 站点种子」；
2. pieces-hash：源种子与候选种子的内容指纹一致；
3. 名称召回：用解析出的媒体名搜索，取种后按文件清单给出证据。

所有候选最终都必须进入 Piece 验证门，才能执行 ADD。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha1, sha256
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.errors import ApplicationError
from backend.app.domain.cross_seeding import (
    CrossSeedRecallStrategy,
    CrossSeedStrategyUsed,
    normalize_hash,
    normalize_site_key,
    recall_order,
)
from backend.app.domain.media_matching import parse_media_name
from backend.app.domain.task_units import TaskUnitKind
from backend.app.domain.unpack_matching import (
    assess_unpack_candidate,
    build_unpack_search_queries,
)
from backend.app.infrastructure.persistence.models import (
    UnpackTemplateMatchAcceptance,
)
from backend.app.infrastructure.torrent_parser import parse_torrent

_DEFAULT_PER_SITE = 3
_DEFAULT_QUERIES = 2
_DEFAULT_SITE_BUDGET = 12
# 取种是站点请求的大头：先按名称/大小打分排序，只给最像的少数候选取种。
_DEFAULT_MAX_FETCH = 2


@dataclass(frozen=True, slots=True)
class SiteAdapterView:
    site_id: str
    adapter: Any


class SiteProvider(Protocol):
    def enabled_adapters(self) -> tuple[Any, ...]: ...


def _invalid(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_PLAN_INVALID",
        status=422,
        title="辅种计划参数无效",
        detail=detail,
    )


def _recall_strategy(value: str | None) -> CrossSeedRecallStrategy:
    try:
        return CrossSeedRecallStrategy(str(value or "").strip().upper())
    except ValueError as exc:
        raise _invalid("recall_strategy 取值无效") from exc


def _size_compatible(source_size: int, candidate_size: int | None) -> bool:
    """候选体积是否可能和源一致。

    站点偶尔只给近似 MB 值，因此留 1%（且不少于 1 KiB）的容差；一端未知时
    不做判断，宁可用一次取种预算也不漏掉候选。
    """

    if source_size <= 0 or candidate_size is None:
        return True
    tolerance = max(1024, source_size // 100)
    return abs(int(candidate_size) - source_size) <= tolerance


def _pieces_hash(meta: Any) -> str | None:
    if not meta.v1_piece_hashes:
        return None
    return sha1(b"".join(meta.v1_piece_hashes)).hexdigest()


def _merkle_root(meta: Any) -> str | None:
    roots = [item.pieces_root for item in meta.files if item.pieces_root]
    if not roots:
        return None
    return sha256(b"".join(roots)).hexdigest()


def _file_signature(meta: Any) -> str:
    parts = sorted(
        f"{item.path.strip('/')}:{int(item.length)}"
        for item in meta.files
        if not item.padding and not item.zero_length
    )
    return "|".join(parts)


def _candidate_id(site_key: str, torrent_id: str) -> str:
    return f"{site_key}:{torrent_id}"


def _plan_digest(
    source_key: str,
    candidates: list[dict[str, Any]],
    *,
    target_sites: list[str],
    strategy: str,
    dry_run: bool,
) -> str:
    """摘要必须覆盖整份预览语义，而不只是候选 id 集合。

    否则改了源/目标站点、召回策略后仍可能复用旧计划；`dry_run` 虽然早就在
    摘要里，但执行接口允许覆盖它，等于绕过了摘要的语义绑定。
    """

    payload = {
        "source_key": source_key,
        "target_sites": sorted(set(target_sites)),
        "strategy": strategy,
        "dry_run": bool(dry_run),
        "candidates": sorted(
            f"{item.get('site_key')}:{item.get('remote_torrent_id')}:{item.get('info_hash') or ''}"
            for item in candidates
        ),
    }
    return sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _normalized_media_name(value: str) -> str:
    """把名称收敛成稳定 token 串，用于跨站已知映射比对。"""

    text = str(value or "").casefold()
    text = re.sub(r"\.[a-z0-9]{1,5}$", "", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


class CrossSeedMatchingService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        site_provider: SiteProvider,
        *,
        max_per_site: int = _DEFAULT_PER_SITE,
        max_queries: int = _DEFAULT_QUERIES,
        site_budget: int = _DEFAULT_SITE_BUDGET,
        max_fetch_per_site: int = _DEFAULT_MAX_FETCH,
        hash_index: Any | None = None,
        skip_keyword_on_hit: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._site_provider = site_provider
        self._max_per_site = max(1, min(max_per_site, 20))
        self._max_queries = max(1, min(max_queries, 8))
        self._site_budget = max(1, min(site_budget, 100))
        self._max_fetch_per_site = max(1, min(max_fetch_per_site, self._max_per_site))
        # 索引命中只是线索：候选进入执行层后仍要取种做完整 Piece/文件校验。
        self._hash_index = hash_index
        self._skip_keyword_on_hit = skip_keyword_on_hit

    def _index_lookup(self, source: dict[str, Any], sites: list[str]) -> list[dict[str, Any]]:
        """按源种子的 info hash 查索引，命中转成候选。

        IYUU 的查询键是源种子的 infohash（不是 pieces hash），内部再按内容
        指纹匹配到其它站点。索引不可用或没有 infohash 时返回空列表，
        调用方照常走关键词搜索。
        """

        if self._hash_index is None:
            return []
        source_hash = normalize_hash(source.get("torrent_hash"))
        if not source_hash:
            return []
        fingerprint = dict(source.get("fingerprint") or {})
        pieces_hash = str(fingerprint.get("pieces_hash") or "").strip().lower() or None
        try:
            hits = self._hash_index.lookup([source_hash], sites=sites)
        except Exception:  # noqa: BLE001 - 索引故障不能阻断召回
            return []
        results: list[dict[str, Any]] = []
        for hit in hits:
            site_key = normalize_site_key(hit.site_key)
            remote_id = str(hit.remote_torrent_id or "").strip()
            if not site_key or not remote_id or site_key not in sites:
                continue
            candidate_id = _candidate_id(site_key, remote_id)
            results.append(
                {
                    "id": candidate_id,
                    "preview_id": candidate_id,
                    "site_key": site_key,
                    "remote_torrent_id": remote_id,
                    "title": str(source.get("name") or ""),
                    "info_hash": hit.info_hash,
                    "pieces_hash": pieces_hash,
                    "strategy": CrossSeedStrategyUsed.PIECES_HASH.value,
                    "status": "PENDING",
                    # 索引只证明「内容相同」，不代表文件布局一致，置信度封顶 MEDIUM
                    "confidence": "MEDIUM",
                    "evidence": {
                        "source": hit.provider_key,
                        "source_hash": source_hash,
                        "matched_by": "HASH_INDEX",
                        "note": "索引命中，执行前仍须完整 Piece 与文件校验",
                    },
                    "size_delta_bytes": None,
                    "reason": "pieces-hash 索引命中",
                }
            )
        return results

    async def build_preview(
        self,
        source: dict[str, Any],
        target_sites: list[str],
        *,
        strategy: str = "AUTO",
        dry_run: bool = False,
        allow_name_search: bool = True,
    ) -> dict[str, Any]:
        sites = sorted({normalize_site_key(item) for item in target_sites if str(item).strip()})
        if not sites:
            raise _invalid("至少选择一个目标站点")
        source_key = str(source.get("source_key") or "")
        if not source_key:
            raise _invalid("缺少源种子内容键")

        strategy_value = _recall_strategy(strategy)
        layers = recall_order(strategy_value)
        if not allow_name_search:
            # 批次级的名称召回预算用尽时不再为这个源发起站点关键词搜索，
            # 已知映射与 pieces-hash 索引仍照常走 —— 它们不消耗站点搜索额度。
            layers = tuple(item for item in layers if item is not CrossSeedStrategyUsed.NAME)

        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        if CrossSeedStrategyUsed.KNOWN_MAPPING in layers:
            for item in self._known_mapping(source, sites):
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                candidates.append(item)

        # 索引命中优先：一次批量接口就能拿回「hash → 站点种子 id」，
        # 命中站点可以完全跳过关键词搜索，未命中的站点照常回退。
        covered: set[str] = set()
        if CrossSeedStrategyUsed.PIECES_HASH in layers:
            for item in self._index_lookup(source, sites):
                covered.add(str(item["site_key"]))
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                candidates.append(item)

        adapters = [
            binding
            for binding in self._site_provider.enabled_adapters()
            if normalize_site_key(binding.site_id) in sites
        ]
        use_pieces = CrossSeedStrategyUsed.PIECES_HASH in layers
        budget = self._site_budget
        skipped_sites: list[str] = []
        # 名称召回被批次预算关掉时不发关键词搜索，只保留索引与已知映射的命中。
        name_search_enabled = CrossSeedStrategyUsed.NAME in layers
        for binding in adapters[:budget] if name_search_enabled else []:
            site_key = normalize_site_key(binding.site_id)
            if self._skip_keyword_on_hit and site_key in covered:
                skipped_sites.append(site_key)
                continue
            found = await self._search_site(
                binding.adapter, source, site_key, use_pieces=use_pieces
            )
            for item in found:
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                candidates.append(item)
        candidates.sort(key=lambda item: (-_confidence_rank(item["confidence"]), item["id"]))
        return {
            "plan_digest": _plan_digest(
                source_key,
                candidates,
                target_sites=sites,
                strategy=strategy_value.value,
                dry_run=bool(dry_run),
            ),
            "candidates": candidates,
            "source_key": source_key,
            "target_sites": sites,
            "strategy": strategy_value.value,
            "layers": [layer.value for layer in layers],
            "dry_run": bool(dry_run),
            "index_hits": len(covered),
            "index_skipped_sites": skipped_sites,
        }

    def _known_mapping(self, source: dict[str, Any], sites: list[str]) -> list[dict[str, Any]]:
        """按「归一化名称 + 源文件大小」匹配人工确认过的拆包映射。

        旧实现把完整种子名当子串去搜 ``json.dumps(snapshot)``：跨站命名稍有
        差异就漏报，碰巧包含子串又会误报，而且一律 ``HIGH``。现在只比对
        acceptance 自己的结构化字段，大小命中才给高置信度。
        """

        name = str(source.get("name") or "")
        save_path = str(source.get("save_path") or "")
        basename = save_path.rstrip("/\\").replace("\\", "/").split("/")[-1]
        source_names = {
            value
            for value in (_normalized_media_name(name), _normalized_media_name(basename))
            if value
        }
        if not source_names:
            return []
        source_size = int(source.get("size_bytes") or 0)
        result: list[dict[str, Any]] = []
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(UnpackTemplateMatchAcceptance).where(
                        UnpackTemplateMatchAcceptance.site_key.in_(sites)
                    )
                ).all()
            )
        for row in rows:
            row_names = {
                value
                for value in (
                    _normalized_media_name(row.collection_root_name),
                    _normalized_media_name(row.source_relative_path),
                )
                if value
            }
            name_hit = bool(source_names & row_names)
            snapshot = row.candidate_snapshot or {}
            row_size = int(row.source_size_bytes or snapshot.get("size_bytes") or 0)
            size_hit = source_size > 0 and row_size > 0 and source_size == row_size
            if not (name_hit or size_hit):
                continue
            confidence = "HIGH" if name_hit and size_hit else "MEDIUM" if size_hit else "LOW"
            matched_by = (
                "NAME_AND_SIZE" if name_hit and size_hit else "SIZE" if size_hit else "NAME"
            )
            site_key = normalize_site_key(row.site_key)
            candidate_id = _candidate_id(site_key, str(row.candidate_remote_id))
            result.append(
                {
                    "id": candidate_id,
                    "preview_id": candidate_id,
                    "site_key": site_key,
                    "remote_torrent_id": str(row.candidate_remote_id),
                    "title": str(row.candidate_title or name),
                    "info_hash": None,
                    "pieces_hash": None,
                    "strategy": CrossSeedStrategyUsed.KNOWN_MAPPING.value,
                    "status": "PENDING",
                    "confidence": confidence,
                    "evidence": {
                        "source": "UNPACK_TEMPLATE_ACCEPTANCE",
                        "source_relative_path": row.source_relative_path,
                        "source_size_bytes": row_size,
                        "matched_by": matched_by,
                        "accepted_at": row.accepted_at.isoformat() if row.accepted_at else None,
                        "note": "人工确认映射，执行前仍需完整 Piece 验证",
                    },
                    "size_delta_bytes": None,
                    "reason": "已知映射命中",
                }
            )
        return result[: self._max_per_site * len(sites)]

    async def _search_site(
        self,
        adapter: Any,
        source: dict[str, Any],
        site_key: str,
        *,
        use_pieces: bool = True,
    ) -> list[dict[str, Any]]:
        """搜索单站候选。

        ``use_pieces=False``（NAME_ONLY）时不下载种子，只保留名称证据，
        避免为纯名称召回付出每候选一次取种请求。
        """

        raw_name = str(source.get("name") or "")
        if not raw_name:
            return []
        descriptor = parse_media_name(raw_name, total_size=int(source.get("size_bytes") or 0))
        capabilities = await self._capabilities(adapter)
        queries = build_unpack_search_queries(
            descriptor,
            unit_kind=TaskUnitKind.MOVIE,
            capabilities=capabilities,
            max_queries=self._max_queries,
        )
        source_fp = dict(source.get("fingerprint") or {})
        handled: set[str] = set()
        scored: dict[str, tuple[int, Any]] = {}
        for query in queries:
            try:
                page = await adapter.search(query)
            except Exception:  # noqa: BLE001 - 单站失败不能阻断其它目标站
                continue
            # 整页参与打分：站点按热度排序，同款种子常常在 3 条之外；
            # 只保留前几条会把「体积完全一致」的线索漏掉，而整页扫描不额外发请求。
            for candidate in page.items:
                remote_id = str(candidate.torrent_id or "")
                if not remote_id or remote_id in handled:
                    # 多个查询命中同一候选时只打分一次，避免重复请求站点
                    continue
                handled.add(remote_id)
                try:
                    assessment = assess_unpack_candidate(
                        descriptor, candidate.descriptor or parse_media_name(candidate.display_name)
                    )
                except Exception:  # noqa: BLE001 - 打分失败保留候选，交给 Piece 门裁决
                    score, rejected = 0, False
                else:
                    score, rejected = assessment.score_bps, assessment.rejected
                if rejected:
                    continue
                scored[remote_id] = (score, candidate)

        source_size = int(source.get("size_bytes") or 0)

        def _rank(entry: tuple[str, tuple[int, Any]]) -> tuple[int, int, str]:
            remote_id, (score, candidate) = entry
            exact_size = 1 if source_size > 0 and candidate.total_size == source_size else 0
            return (-exact_size, -score, remote_id)

        ranked = sorted(scored.items(), key=_rank)
        fetch_budget = self._max_fetch_per_site if use_pieces else 0
        result: list[dict[str, Any]] = []
        for remote_id, (_score, candidate) in ranked[: self._max_per_site]:
            payload = None
            # 体积对不上就不可能 piece 对齐，别浪费一次取种请求；该候选仍保留
            # 名称证据，交给执行前的 Piece 门裁决。
            if fetch_budget > 0 and _size_compatible(source_size, candidate.total_size):
                fetch_budget -= 1
                try:
                    payload = await adapter.fetch_torrent(remote_id)
                except Exception:  # noqa: BLE001 - 取种失败降级为仅名称证据
                    payload = None
            result.append(self._candidate_from_meta(site_key, candidate, payload, source_fp))
        return result

    @staticmethod
    async def _capabilities(adapter: Any) -> Any:
        method = getattr(adapter, "capabilities", None)
        if method is None:
            from backend.app.domain.site_search import SiteSearchCapabilities

            return SiteSearchCapabilities()
        try:
            return await method()
        except Exception:  # noqa: BLE001
            from backend.app.domain.site_search import SiteSearchCapabilities

            return SiteSearchCapabilities()

    def _candidate_from_meta(
        self,
        site_key: str,
        candidate: Any,
        payload: Any,
        source_fp: dict[str, Any],
    ) -> dict[str, Any]:
        remote_id = str(candidate.torrent_id or "")
        candidate_id = _candidate_id(site_key, remote_id)
        meta = None
        content = getattr(payload, "content", None)
        if content:
            try:
                meta = parse_torrent(content)
            except Exception:  # noqa: BLE001 - 解析失败保留名称证据
                meta = None
        info_hash = getattr(meta, "v1_info_hash", None) or getattr(meta, "v2_info_hash", None)
        pieces_hash = _pieces_hash(meta) if meta else None
        merkle = _merkle_root(meta) if meta else None
        signature = _file_signature(meta) if meta else ""
        size_delta = None
        meta_total_size = getattr(meta, "total_size", None) if meta is not None else None
        if meta_total_size and source_fp.get("total_size"):
            size_delta = abs(int(meta_total_size) - int(source_fp["total_size"]))

        exact_pieces = bool(
            pieces_hash and source_fp.get("pieces_hash") and pieces_hash == source_fp["pieces_hash"]
        ) or bool(
            merkle and source_fp.get("v2_merkle_root") and merkle == source_fp["v2_merkle_root"]
        )
        exact_files = bool(signature and signature == source_fp.get("file_signature"))
        if exact_pieces:
            strategy = CrossSeedStrategyUsed.PIECES_HASH.value
            confidence = "HIGH"
        elif exact_files:
            strategy = CrossSeedStrategyUsed.NAME.value
            confidence = "MEDIUM"
        else:
            strategy = CrossSeedStrategyUsed.NAME.value
            confidence = "LOW"
        return {
            "id": candidate_id,
            "preview_id": candidate_id,  # 与执行记录里的候选 ID 对齐的跨站标识
            "site_key": site_key,
            "remote_torrent_id": remote_id,
            "title": str(getattr(candidate, "display_name", "") or ""),
            "info_hash": str(info_hash).lower() if info_hash else None,
            "pieces_hash": pieces_hash,
            "strategy": strategy,
            "status": "PENDING",
            "confidence": confidence,
            "evidence": {
                "file_signature": signature,
                "meta_digest": getattr(meta, "metainfo_digest", None),
                "payload_sha256": getattr(payload, "sha256_digest", None),
                "exact_pieces": exact_pieces,
                "exact_files": exact_files,
                "note": "名称召回候选，执行前仍需完整 Piece 验证",
            },
            "size_delta_bytes": size_delta,
            "reason": "pieces-hash 命中" if exact_pieces else "名称召回",
        }


def _confidence_rank(value: str | None) -> int:
    return {"HIGH": 3, "MEDIUM": 2, "LOW": 1}.get(str(value or ""), 0)
