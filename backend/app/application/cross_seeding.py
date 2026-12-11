"""跨站辅种应用服务。

提供计划任务 CRUD、执行记录查询、统计卡片、源种子扫描与候选预览。

实际的外部写（下载器 ADD）不在这里同步执行：手动执行、计划任务立即执行与
失败重试都只往 ``cross_seed_run`` 落一条待执行的运行记录并立即返回，
由 ``CrossSeedDriver`` 在后台认领并推进。这样 202 的语义才是真的，
前端也不会因为几十 GB 的 Piece 校验而超时。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding_execution import CrossSeedExecutionService
from backend.app.application.cross_seeding_matching import CrossSeedMatchingService
from backend.app.application.cross_seeding_sources import CrossSeedSourceScanner
from backend.app.application.errors import ApplicationError
from backend.app.domain.cross_seeding import (
    CrossSeedCandidateStatus,
    CrossSeedCatchUpMode,
    CrossSeedRecallStrategy,
    CrossSeedRunResult,
    CrossSeedRunSource,
    CrossSeedRunStatus,
    CrossSeedRunTrigger,
    CrossSeedScheduleMode,
    CrossSeedTaskStatus,
    next_schedule_at,
    scan_schedule_windows,
    validate_schedule,
)
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedCandidate,
    CrossSeedRun,
    CrossSeedScanJob,
    CrossSeedSource,
    CrossSeedTask,
    new_uuid,
    utc_now,
)

if TYPE_CHECKING:
    from backend.app.application.downloaders import DownloaderService
    from backend.app.infrastructure.authorized_paths import AuthorizedPathScope

# 预览计划只用于把 preview 与 execute 串起来，超过上限后最旧的计划自然失效，
# 避免长期运行时无限增长。
_MAX_PLANS = 50

logger = logging.getLogger("packbreaker.cross_seeding")


def _invalid(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_PLAN_INVALID",
        status=422,
        title="辅种计划参数无效",
        detail=detail,
    )


def _not_found() -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_TASK_NOT_FOUND",
        status=404,
        title="辅种计划任务不存在",
        detail="指定的计划任务不存在或已被删除",
    )


def _version_conflict() -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_VERSION_CONFLICT",
        status=409,
        title="辅种计划任务版本冲突",
        detail="计划任务已被其它请求修改，请刷新后重试",
    )


def _scan_not_found() -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_SCAN_NOT_FOUND",
        status=404,
        title="扫描任务不存在",
        detail="指定的扫描任务不存在或已被清理",
    )


def _next_run_at_for(
    *,
    schedule_mode: str,
    cron_expression: str | None,
    interval_minutes: int | None,
    status: str,
    after: datetime,
    timezone: str,
) -> datetime | None:
    """计算计划任务的下次触发时间；暂停或手动模式下为 ``None``。"""

    if status != CrossSeedTaskStatus.ENABLED.value:
        return None
    try:
        mode = CrossSeedScheduleMode(str(schedule_mode))
    except ValueError:
        return None
    return next_schedule_at(
        mode,
        after=after,
        timezone=timezone,
        cron_expression=cron_expression,
        interval_minutes=interval_minutes,
    )


def _require_schedulable(*, schedule_mode: str, status: str, next_run: datetime | None) -> None:
    """启用中的定时任务必须能算出下一次触发时间。

    ``0 0 31 2 *`` 这类永远不会命中的 cron 能通过格式校验，却会让调度器每轮
    都发现「到点了但排不出下一次」，于是每分钟入队一次。宁可在建任务时拒绝。
    """

    if schedule_mode in ("", CrossSeedScheduleMode.MANUAL.value):
        return
    if status != CrossSeedTaskStatus.ENABLED.value:
        return
    if next_run is None:
        raise _invalid("调度配置在未来两年内没有可执行时间，请检查 cron 表达式")


def _enum(value: Any, enum_type: Any, field: str) -> Any:
    try:
        return enum_type(str(value or "").strip().upper())
    except ValueError as exc:
        raise _invalid(f"{field} 取值无效") from exc


def _bounded_int(value: Any, *, default: int, low: int, high: int, field: str) -> int:
    """把可选的整数字段收敛到区间内；``None`` 或空串回落到默认值。"""

    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise _invalid(f"{field} 必须是整数") from exc
    if not low <= number <= high:
        raise _invalid(f"{field} 必须位于 {low} 到 {high} 之间")
    return number


def _source_key(payload: dict[str, Any]) -> str:
    explicit = str(payload.get("source_key") or "").strip()
    if explicit:
        return explicit[:64]
    downloader_id = str(payload.get("source_downloader_id") or "").strip()
    torrent_hash = str(payload.get("source_torrent_hash") or "").strip().lower()
    if not downloader_id or not torrent_hash:
        raise _invalid("缺少源下载器或源种子 hash")
    return sha256(f"{downloader_id}:{torrent_hash}".encode()).hexdigest()[:32]


def _task_payload(
    payload: dict[str, Any],
    *,
    partial: bool = False,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """归一化任务字段。

    ``partial=True`` 时只写回 payload 显式提供的字段，未提供的字段保持数据库现值，
    避免「暂停任务」这类局部操作把召回策略、调度周期等配置静默重置为默认值。
    ``current`` 提供局部更新时校验调度配置所需的上下文。
    """

    base = current or {}
    result: dict[str, Any] = {}
    simple_text = {
        "name": ("name", 255),
        "source_downloader_id": ("source_downloader_id", 36),
        "source_torrent_hash": ("source_torrent_hash", 128),
        "source_torrent_name": ("source_torrent_name", 4096),
        "source_save_path": ("source_save_path", 4096),
    }
    for key, (column, limit) in simple_text.items():
        if key not in payload and partial:
            continue
        value = payload.get(key)
        if value is not None and len(str(value)) > limit:
            raise _invalid(f"{key} 超出长度限制")
        if value is not None:
            result[column] = str(value)
        elif not partial:
            result[column] = ""

    if "source_key" in payload or not partial:
        result["source_key"] = _source_key(payload)

    for key in ("source_group", "content_fingerprint"):
        if key in payload or not partial:
            value = payload.get(key) or {}
            if not isinstance(value, dict):
                raise _invalid(f"{key} 必须是对象")
            result[key] = value

    if "target_sites" in payload or not partial:
        sites = payload.get("target_sites") or []
        if not isinstance(sites, list) or not sites:
            raise _invalid("至少选择一个目标站点")
        result["target_sites"] = [str(item).strip().lower() for item in sites if str(item).strip()]
        if not result["target_sites"]:
            raise _invalid("目标站点不能为空")

    if "recall_strategy" in payload or not partial:
        result["recall_strategy"] = _enum(
            payload.get("recall_strategy")
            or base.get("recall_strategy")
            or CrossSeedRecallStrategy.AUTO.value,
            CrossSeedRecallStrategy,
            "recall_strategy",
        ).value

    schedule_explicit = "schedule_mode" in payload or not partial
    schedule = _enum(
        payload.get("schedule_mode")
        or base.get("schedule_mode")
        or CrossSeedScheduleMode.MANUAL.value,
        CrossSeedScheduleMode,
        "schedule_mode",
    )
    if schedule_explicit:
        result["schedule_mode"] = schedule.value

    cron_explicit = "cron_expression" in payload
    cron_value = payload.get("cron_expression") if cron_explicit else base.get("cron_expression")
    if cron_explicit and cron_value is not None and len(str(cron_value)) > 64:
        raise _invalid("cron_expression 超出长度限制")
    interval_value = (
        payload.get("interval_minutes")
        if "interval_minutes" in payload
        else base.get("interval_minutes")
    )
    valid, detail = validate_schedule(
        schedule, cron_expression=cron_value, interval_minutes=interval_value
    )
    if not valid:
        raise _invalid(detail)

    if schedule_explicit:
        # 显式切换调度模式时，清掉不属于该模式的周期字段
        result["cron_expression"] = (
            str(cron_value) if schedule is CrossSeedScheduleMode.CRON and cron_value else None
        )
        result["interval_minutes"] = (
            int(interval_value)
            if schedule is CrossSeedScheduleMode.INTERVAL and interval_value
            else None
        )
    else:
        # 未切换模式：只回写与当前模式匹配、且显式提供的周期字段
        if cron_explicit and schedule is CrossSeedScheduleMode.CRON:
            result["cron_expression"] = str(cron_value) if cron_value is not None else None
        if "interval_minutes" in payload and schedule is CrossSeedScheduleMode.INTERVAL:
            result["interval_minutes"] = int(interval_value) if interval_value else None

    if "catch_up_mode" in payload or not partial:
        result["catch_up_mode"] = _enum(
            payload.get("catch_up_mode")
            or base.get("catch_up_mode")
            or CrossSeedCatchUpMode.SINGLE.value,
            CrossSeedCatchUpMode,
            "catch_up_mode",
        ).value
    if "catch_up_max_windows" in payload:
        result["catch_up_max_windows"] = _bounded_int(
            payload.get("catch_up_max_windows"),
            default=6,
            low=1,
            high=72,
            field="catch_up_max_windows",
        )
    elif not partial:
        result["catch_up_max_windows"] = 6
    if "catch_up_lookback_minutes" in payload:
        result["catch_up_lookback_minutes"] = _bounded_int(
            payload.get("catch_up_lookback_minutes"),
            default=1440,
            low=60,
            high=10080,
            field="catch_up_lookback_minutes",
        )
    elif not partial:
        result["catch_up_lookback_minutes"] = 1440

    if "dry_run" in payload or not partial:
        result["dry_run"] = bool(payload.get("dry_run", False))
    if "notify" in payload or not partial:
        result["notify"] = bool(payload.get("notify", True))
    if "status" in payload or not partial:
        result["status"] = _enum(
            payload.get("status") or base.get("status") or CrossSeedTaskStatus.ENABLED.value,
            CrossSeedTaskStatus,
            "status",
        ).value
    return result


def _task_view(row: CrossSeedTask) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "source_key": row.source_key,
        "source_downloader_id": row.source_downloader_id,
        "source_torrent_hash": row.source_torrent_hash,
        "source_torrent_name": row.source_torrent_name,
        "source_save_path": row.source_save_path,
        "source_group": row.source_group,
        "content_fingerprint": row.content_fingerprint,
        "recall_strategy": row.recall_strategy,
        "target_sites": row.target_sites,
        "schedule_mode": row.schedule_mode,
        "cron_expression": row.cron_expression,
        "interval_minutes": row.interval_minutes,
        "dry_run": row.dry_run,
        "notify": row.notify,
        "status": row.status,
        "last_run_at": row.last_run_at,
        "next_run_at": row.next_run_at,
        "last_window_at": row.last_window_at,
        "catch_up_mode": row.catch_up_mode,
        "catch_up_max_windows": row.catch_up_max_windows,
        "catch_up_lookback_minutes": row.catch_up_lookback_minutes,
        "last_catch_up": row.last_catch_up,
        "last_result": row.last_result,
        "version": row.version,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _run_view(row: CrossSeedRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "source": row.source,
        "trigger_label": row.trigger_label,
        "trigger_kind": row.trigger_kind,
        "schedule_window_start": row.schedule_window_start,
        "schedule_window_end": row.schedule_window_end,
        "catch_up_windows": row.catch_up_windows,
        "source_key": row.source_key,
        "source_torrent_name": row.source_torrent_name,
        "source_site_key": row.source_site_key,
        "target_site_key": row.target_site_key,
        "strategy": row.strategy,
        "status": row.status,
        "result": row.result,
        "error_code": row.error_code,
        "error_detail": row.error_detail,
        "duration_ms": row.duration_ms,
        "torrent_hash": row.torrent_hash,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


def _source_view(row: CrossSeedSource) -> dict[str, Any]:
    return {
        "source_key": row.source_key,
        "downloader_id": row.downloader_id,
        "downloader_name": row.downloader_name,
        "torrent_hash": row.torrent_hash,
        "site_key": row.site_key,
        "name": row.name,
        "size_bytes": int(row.size_bytes or 0),
        "save_path": row.save_path,
        "strategies": list(row.strategies or []),
        "seeded_sites": list(row.seeded_sites or []),
        "status": row.status,
        "member_count": int(row.member_count or 1),
        "fingerprint": dict(row.fingerprint or {}),
    }


def _scan_view(row: CrossSeedScanJob) -> dict[str, Any]:
    return {
        "scan_id": row.id,
        "status": row.status,
        "trigger_label": row.trigger_label,
        "scanned": int(row.scanned_count or 0),
        "added": int(row.added_count or 0),
        "removed": int(row.removed_count or 0),
        "message": row.message,
        "error_code": row.error_code,
        "error_detail": row.error_detail,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
    }


def _source_from_task(task: dict[str, Any]) -> dict[str, Any]:
    """源种子不在扫描表里时，用计划任务自身携带的字段还原执行所需上下文。

    任务创建时保存了下载器、保存路径、种子名与内容指纹，足够驱动召回与
    ADD；这样即使数据库被重建或源种子被移出下载器，计划任务仍然可执行。
    """

    fingerprint = dict(task.get("content_fingerprint") or {})
    group = dict(task.get("source_group") or {})
    return {
        "source_key": str(task.get("source_key") or ""),
        "downloader_id": str(task.get("source_downloader_id") or ""),
        "downloader_name": None,
        "torrent_hash": str(task.get("source_torrent_hash") or ""),
        "site_key": group.get("site_key"),
        "name": str(task.get("source_torrent_name") or ""),
        "size_bytes": int(fingerprint.get("total_size") or 0),
        "save_path": str(task.get("source_save_path") or ""),
        "strategies": [],
        "seeded_sites": [],
        "status": "TASK",
        "member_count": int(group.get("member_count") or 1),
        "fingerprint": fingerprint,
    }


class CrossSeedService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        downloader_service: DownloaderService | None = None,
        site_service: Any | None = None,
        *,
        max_export: int = 200,
        path_scope: AuthorizedPathScope | None = None,
        sample_pieces: int = 0,
        timezone: str = "Asia/Shanghai",
        hash_index: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._timezone = timezone
        self._downloader_service = downloader_service
        self._hash_index = hash_index
        self._scanner = (
            CrossSeedSourceScanner(downloader_service, max_export=max_export)
            if downloader_service is not None
            else None
        )
        self._matching = (
            CrossSeedMatchingService(session_factory, site_service, hash_index=hash_index)
            if site_service is not None
            else None
        )
        self._execution = (
            CrossSeedExecutionService(
                session_factory,
                downloader_service,
                site_service,
                path_scope=path_scope,
                sample_pieces=sample_pieces,
                hash_index=hash_index,
            )
            if downloader_service is not None and site_service is not None
            else None
        )
        self._plans: dict[str, dict[str, Any]] = {}

    def summary(self) -> dict[str, Any]:
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        with self._session_factory() as session:
            source_count = session.scalar(select(func.count()).select_from(CrossSeedSource)) or 0
            run_count = session.scalar(select(func.count()).select_from(CrossSeedRun)) or 0
            success = (
                session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result == CrossSeedRunResult.SUCCESS.value,
                        CrossSeedRun.started_at >= today,
                    )
                )
                or 0
            )
            failed = (
                session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result == CrossSeedRunResult.FAILED.value,
                        CrossSeedRun.started_at >= today,
                    )
                )
                or 0
            )
            skipped = (
                session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result.in_(
                            (CrossSeedRunResult.SKIPPED.value, CrossSeedRunResult.DRY_RUN.value)
                        ),
                        CrossSeedRun.started_at >= today,
                    )
                )
                or 0
            )
            sites: set[str] = set()
            for values in session.scalars(select(CrossSeedTask.target_sites)):
                sites.update(str(item) for item in (values or []))
            candidate_count = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedCandidate)
                    .where(CrossSeedCandidate.created_at >= today)
                )
                or 0
            )
            auto_approved = self._auto_approved(session)
        return {
            "source_count": int(source_count),
            "candidate_count": int(candidate_count),
            "success_today": int(success),
            "failed_today": int(failed),
            "skipped_today": int(skipped),
            "site_count": len(sites),
            "run_count": int(run_count),
            "auto_approved": auto_approved,
        }

    @staticmethod
    def _auto_approved(session: Session) -> bool:
        """是否存在「到点就直接执行（非试运行）」的启用中计划任务。

        接了定时调度之后不能再无条件返回 False —— 否则「自动批准：关闭」
        与「每天 4 点真的会去 ADD」自相矛盾。
        """

        count = session.scalar(
            select(func.count())
            .select_from(CrossSeedTask)
            .where(
                CrossSeedTask.status == CrossSeedTaskStatus.ENABLED.value,
                CrossSeedTask.schedule_mode != CrossSeedScheduleMode.MANUAL.value,
                CrossSeedTask.dry_run.is_(False),
            )
        )
        return (count or 0) > 0

    def list_sources(self, *, keyword: str = "") -> list[dict[str, Any]]:
        needle = keyword.strip().casefold()
        query = select(CrossSeedSource)
        if needle:
            pattern = f"%{needle}%"
            query = query.where(
                or_(
                    func.lower(CrossSeedSource.name).like(pattern),
                    func.lower(CrossSeedSource.site_key).like(pattern),
                )
            )
        query = query.order_by(CrossSeedSource.size_bytes.desc(), CrossSeedSource.name.asc())
        with self._session_factory() as session:
            return [_source_view(row) for row in session.scalars(query).all()]

    async def scan_sources(self) -> dict[str, Any]:
        """同步扫描；HTTP 入口改为 ``enqueue_scan`` + 轮询，这里留给内部与测试。"""

        if self._scanner is None:
            return {"accepted": False, "scanned": 0, "message": "未配置下载器服务"}
        scanned = await self._scanner.scan()
        stats = self._store_sources(scanned)
        return {
            "accepted": True,
            "scanned": int(stats["total"]),
            "message": f"已扫描 {stats['total']} 组可辅种源种子",
        }

    def enqueue_scan(self, *, trigger_label: str = "手动扫描") -> dict[str, Any]:
        """把扫描排进后台队列；已有排队或执行中的扫描时复用同一条记录。"""

        if self._scanner is None:
            raise _invalid("未配置下载器服务，无法扫描源种子")
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            existing = session.scalar(
                select(CrossSeedScanJob)
                .where(
                    CrossSeedScanJob.status.in_(("PENDING", "RUNNING")),
                    CrossSeedScanJob.finished_at.is_(None),
                )
                .order_by(CrossSeedScanJob.created_at.desc())
                .limit(1)
            )
            if existing is not None:
                return {
                    **_scan_view(existing),
                    "accepted": True,
                    "detail": "已有扫描任务在排队或执行中",
                }
            job = CrossSeedScanJob(
                id=new_uuid(),
                status="PENDING",
                trigger_label=trigger_label,
                created_at=now,
                updated_at=now,
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            return {**_scan_view(job), "accepted": True, "detail": "已入队，等待后台扫描"}

    def get_scan(self, scan_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            row = session.get(CrossSeedScanJob, scan_id)
            if row is None:
                raise _scan_not_found()
            return _scan_view(row)

    def list_runnable_scan_ids(
        self, *, limit: int = 1, stale_seconds: int = 600
    ) -> tuple[str, ...]:
        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        with self._session_factory() as session:
            rows = session.scalars(
                select(CrossSeedScanJob.id)
                .where(
                    CrossSeedScanJob.status.in_(("PENDING", "RUNNING")),
                    CrossSeedScanJob.finished_at.is_(None),
                    or_(
                        CrossSeedScanJob.claimed_at.is_(None),
                        CrossSeedScanJob.claimed_at < cutoff,
                    ),
                )
                .order_by(CrossSeedScanJob.created_at.asc())
                .limit(max(1, limit))
            ).all()
            return tuple(str(item) for item in rows)

    def claim_scan_job(self, scan_id: str, *, stale_seconds: int = 600) -> bool:
        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedScanJob, scan_id)
            if (
                row is None
                or row.status not in {"PENDING", "RUNNING"}
                or row.finished_at is not None
            ):
                return False
            if row.claimed_at is not None and row.claimed_at >= cutoff:
                return False
            row.status = "RUNNING"
            row.claimed_at = now
            row.started_at = row.started_at or now
            row.updated_at = now
            session.commit()
            return True

    async def execute_claimed_scan(self, scan_id: str) -> dict[str, Any] | None:
        """执行一条已认领的扫描任务，成功与失败都写回同一行。"""

        scanner = self._scanner
        if scanner is None:
            return self._finish_scan(
                scan_id,
                status="FAILED",
                error_code="CROSS_SEED_SCAN_UNAVAILABLE",
                error_detail="未配置下载器服务",
            )
        try:
            scanned = await scanner.scan()
            stats = self._store_sources(scanned)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 扫描失败要收敛记录，不能一直 RUNNING
            logger.exception("跨站辅种源种子扫描失败 scan_id=%s", scan_id)
            return self._finish_scan(
                scan_id,
                status="FAILED",
                error_code="CROSS_SEED_SCAN_FAILED",
                error_detail=f"{type(exc).__name__}: {exc}",
            )
        return self._finish_scan(
            scan_id,
            status="COMPLETED",
            scanned=int(stats["total"]),
            added=int(stats["added"]),
            removed=int(stats["removed"]),
            message=f"已扫描 {stats['total']} 组可辅种源种子",
        )

    def _finish_scan(
        self,
        scan_id: str,
        *,
        status: str,
        scanned: int = 0,
        added: int = 0,
        removed: int = 0,
        message: str | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedScanJob, scan_id)
            if row is None:
                return None
            row.status = status
            row.scanned_count = scanned
            row.added_count = added
            row.removed_count = removed
            row.message = message
            row.error_code = error_code
            row.error_detail = error_detail
            row.finished_at = now
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return _scan_view(row)

    def _store_sources(self, scanned: list[dict[str, Any]]) -> dict[str, int]:
        """整表覆盖写：本轮仍在的源更新字段，消失的源删除。

        ``IGNORED`` / ``SELECTED`` 是人工标注，重扫只更新客观字段，
        不覆盖这两个状态。
        """

        now = utc_now()
        added = 0
        removed = 0
        with self._session_factory() as session:
            begin_immediate_write(session)
            existing = {
                row.source_key: row for row in session.scalars(select(CrossSeedSource)).all()
            }
            seen: set[str] = set()
            for item in scanned:
                key = str(item.get("source_key") or "")
                if not key:
                    continue
                seen.add(key)
                row = existing.get(key)
                if row is None:
                    added += 1
                    row = CrossSeedSource(source_key=key, status="SCANNED", created_at=now)
                    session.add(row)
                if row.status not in {"IGNORED", "SELECTED"}:
                    row.status = str(item.get("status") or "SCANNED")
                row.downloader_id = str(item.get("downloader_id") or "")
                row.downloader_name = item.get("downloader_name")
                row.torrent_hash = str(item.get("torrent_hash") or "")
                row.site_key = item.get("site_key")
                row.name = str(item.get("name") or "")
                row.size_bytes = int(item.get("size_bytes") or 0)
                row.save_path = str(item.get("save_path") or "")
                row.strategies = list(item.get("strategies") or [])
                row.seeded_sites = list(item.get("seeded_sites") or [])
                row.member_count = int(item.get("member_count") or 1)
                row.fingerprint = dict(item.get("fingerprint") or {})
                row.scanned_at = now
                row.updated_at = now
            # 空结果多半是下载器临时不可用，不能据此清空源列表 —— 否则一次
            # 抖动就会让预览与「重试」全部失效。有结果时才做差集删除。
            if seen:
                for key, row in existing.items():
                    if key not in seen:
                        removed += 1
                        session.delete(row)
            session.commit()
        return {"total": len(seen), "added": added, "removed": removed}

    def list_tasks(
        self,
        *,
        status: str | None = None,
        target_site: str | None = None,
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        query = select(CrossSeedTask)
        if status:
            query = query.where(CrossSeedTask.status == status)
        if keyword:
            pattern = f"%{keyword}%"
            query = query.where(CrossSeedTask.name.like(pattern))
        query = query.order_by(CrossSeedTask.updated_at.desc())
        with self._session_factory() as session:
            rows = list(session.scalars(query).all())
        if target_site:
            rows = [row for row in rows if target_site in (row.target_sites or [])]
        total = len(rows)
        start = (page - 1) * page_size
        items = [_task_view(row) for row in rows[start : start + page_size]]
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            row = session.get(CrossSeedTask, task_id)
            if row is None:
                raise _not_found()
            return _task_view(row)

    def create_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = _task_payload(payload)
        now = utc_now()
        next_run = _next_run_at_for(
            schedule_mode=str(values.get("schedule_mode") or ""),
            cron_expression=values.get("cron_expression"),
            interval_minutes=values.get("interval_minutes"),
            status=str(values.get("status") or ""),
            after=now,
            timezone=self._timezone,
        )
        _require_schedulable(
            schedule_mode=str(values.get("schedule_mode") or ""),
            status=str(values.get("status") or ""),
            next_run=next_run,
        )
        values["next_run_at"] = next_run
        row = CrossSeedTask(**values, created_at=now, updated_at=now)
        with self._session_factory() as session:
            begin_immediate_write(session)
            session.add(row)
            session.commit()
            session.refresh(row)
            return _task_view(row)

    def update_task(
        self, task_id: str, *, expected_version: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedTask, task_id)
            if row is None:
                raise _not_found()
            if row.version != expected_version:
                raise _version_conflict()
            values = _task_payload(payload, partial=True, current=_task_view(row))
            for key, value in values.items():
                setattr(row, key, value)
            now = utc_now()
            # 只有调度相关字段变化才重排，避免「改个名字」把本该在下一分钟
            # 触发的窗口往后推。历史数据 next_run_at 为空时补一次排期。
            schedule_touched = bool(
                {"schedule_mode", "cron_expression", "interval_minutes", "status"} & values.keys()
            )
            if schedule_touched or row.next_run_at is None:
                next_run = _next_run_at_for(
                    schedule_mode=row.schedule_mode,
                    cron_expression=row.cron_expression,
                    interval_minutes=row.interval_minutes,
                    status=row.status,
                    after=now,
                    timezone=self._timezone,
                )
                _require_schedulable(
                    schedule_mode=row.schedule_mode, status=row.status, next_run=next_run
                )
                row.next_run_at = next_run
                # 暂停后就地忘掉锚点：恢复时从「现在」重新起算，
                # 不把暂停期间的窗口当成漏跑补一遍。
                if row.status != CrossSeedTaskStatus.ENABLED.value:
                    row.last_window_at = None
            row.version += 1
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return _task_view(row)

    def set_task_status(self, task_id: str, status: str) -> dict[str, Any]:
        try:
            value = CrossSeedTaskStatus(status.strip().upper())
        except ValueError as exc:
            raise _invalid("status 取值无效") from exc
        return self.update_task(
            task_id,
            expected_version=self.get_task(task_id)["version"],
            payload={"status": value.value},
        )

    def delete_task(self, task_id: str, *, expected_version: int) -> dict[str, Any]:
        """删除计划任务定义；历史执行记录保留，task_id 由外键置空。

        已入队的执行不会被这里取消：它们带着自己的运行上下文继续由 driver
        收敛，避免「点了删除、后台却在 ADD 一半被掐断」留下半截 journal。
        """

        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedTask, task_id)
            if row is None:
                raise _not_found()
            if row.version != expected_version:
                raise _version_conflict()
            session.delete(row)
            session.commit()
        return {"deleted": True, "id": task_id}

    async def run_task_now(self, task_id: str) -> dict[str, Any]:
        """立即执行计划任务：只入队，召回与 ADD 由后台 driver 推进。

        打开时同一任务的重复点击会落在同一分钟桶里，被幂等键合并，
        不会重复建运行记录。
        """

        task = self.get_task(task_id)
        if self._matching is None or self._execution is None:
            raise _invalid("站点或下载器服务不可用，无法执行计划任务")
        now = utc_now()
        run_id, _, reused = self._persist_run(
            plan=None,
            task=task,
            source=_source_from_task(task),
            dry_run=bool(task["dry_run"]),
            task_id=task["id"],
            trigger_label=task["name"],
            idempotency_key=f"task-run:{task['id']}:{now:%Y%m%d%H%M}",
            needs_plan=True,
            trigger_kind=CrossSeedRunTrigger.MANUAL.value,
        )
        with self._session_factory() as session:
            begin_immediate_write(session)
            task_row = session.get(CrossSeedTask, task_id)
            if task_row is not None:
                task_row.last_run_at = now
                # 手动执行同样吃掉当前调度窗口：把锚点推到「现在」，
                # 避免紧接着的补跑又把这一窗口算一遍。
                task_row.last_window_at = now
                task_row.next_run_at = _next_run_at_for(
                    schedule_mode=task_row.schedule_mode,
                    cron_expression=task_row.cron_expression,
                    interval_minutes=task_row.interval_minutes,
                    status=task_row.status,
                    after=now,
                    timezone=self._timezone,
                )
                task_row.updated_at = now
                session.commit()
        return {
            "run_id": run_id,
            "accepted": True,
            "status": CrossSeedRunStatus.RUNNING.value,
            "result": None,
            "detail": "已入队，等待后台执行" if not reused else "该任务已在本分钟入队",
        }

    def list_due_task_ids(self, *, now: datetime | None = None, limit: int = 10) -> tuple[str, ...]:
        """到点该触发的计划任务；``next_run_at`` 为空视为「尚未排期，立即排」."""

        current = now or utc_now()
        with self._session_factory() as session:
            rows = session.scalars(
                select(CrossSeedTask.id)
                .where(
                    CrossSeedTask.status == CrossSeedTaskStatus.ENABLED.value,
                    CrossSeedTask.schedule_mode != CrossSeedScheduleMode.MANUAL.value,
                    or_(CrossSeedTask.next_run_at.is_(None), CrossSeedTask.next_run_at <= current),
                )
                .order_by(CrossSeedTask.next_run_at.asc(), CrossSeedTask.id.asc())
                .limit(max(1, limit))
            ).all()
            return tuple(str(item) for item in rows)

    def enqueue_scheduled_task(self, task_id: str, *, now: datetime | None = None) -> str | None:
        """兼容包装：只入队一条运行，返回首个运行 id。"""

        run_ids = self.enqueue_scheduled_tasks(task_id, now=now, budget=1)
        return run_ids[0] if run_ids else None

    def enqueue_scheduled_tasks(
        self, task_id: str, *, now: datetime | None = None, budget: int = 1
    ) -> tuple[str, ...]:
        """把到点的计划任务入队，并按补跑策略展开停机跨过的窗口。

        返回实际新建（或已存在）的运行 id；空元组表示任务已暂停、已改为
        手动或还没到点。``budget`` 是本轮允许入队的运行条数（全局背压），
        ``PER_WINDOW`` 只入队预算内的窗口，未入队的窗口留给下个 tick。

        幂等性由窗口唯一索引与窗口级幂等键保证：重启后从同一个锚点重新
        枚举，得到的窗口集合相同，重复入队会撞键并复用已有运行记录。
        """

        current = now or utc_now()
        task = self.get_task(task_id)
        if task["status"] != CrossSeedTaskStatus.ENABLED.value:
            return ()
        if task["schedule_mode"] == CrossSeedScheduleMode.MANUAL.value:
            return ()
        due = task["next_run_at"]
        if due is not None and due > current:
            return ()
        # 先算下一次窗口：算不出来（cron 永不命中）就暂停任务，
        # 否则 next_run_at 会一直是空，调度器每分钟都认为它「到点」。
        next_run = _next_run_at_for(
            schedule_mode=task["schedule_mode"],
            cron_expression=task["cron_expression"],
            interval_minutes=task["interval_minutes"],
            status=task["status"],
            after=current,
            timezone=self._timezone,
        )
        if next_run is None:
            self._pause_unschedulable(task_id, current)
            return ()
        try:
            schedule_mode = CrossSeedScheduleMode(str(task["schedule_mode"]))
        except ValueError:
            self._pause_unschedulable(task_id, current)
            return ()
        try:
            catch_up = CrossSeedCatchUpMode(
                str(task.get("catch_up_mode") or CrossSeedCatchUpMode.SINGLE.value)
            )
        except ValueError:
            catch_up = CrossSeedCatchUpMode.SINGLE

        last_window = task.get("last_window_at")
        anchor = last_window or due or current
        source = _source_from_task(task)
        run_ids: list[str] = []
        new_last_window: datetime | None = last_window
        summary: dict[str, Any] | None = None

        if catch_up is CrossSeedCatchUpMode.NONE:
            # 历史行为：只补一条，幂等键沿用分钟桶。
            run_id, _, _ = self._persist_run(
                plan=None,
                task=task,
                source=source,
                dry_run=bool(task["dry_run"]),
                task_id=task["id"],
                trigger_label=f"定时：{task['name']}",
                idempotency_key=f"task-run:{task['id']}:{current:%Y%m%d%H%M}",
                needs_plan=True,
                trigger_kind=CrossSeedRunTrigger.SCHEDULE.value,
                window_start=due or current,
                window_end=due or current,
            )
            run_ids.append(run_id)
            new_last_window = due or current
        else:
            scan = scan_schedule_windows(
                schedule_mode,
                anchor=anchor,
                now=current,
                timezone=self._timezone,
                cron_expression=task["cron_expression"],
                interval_minutes=task["interval_minutes"],
                max_windows=int(task.get("catch_up_max_windows") or 6),
                lookback_minutes=int(task.get("catch_up_lookback_minutes") or 1440),
                # 锚点本身已经消费过，从它的下一个窗口开始数，
                # 否则已消费窗口会占掉一个补跑名额。
                include_anchor=last_window is None,
            )
            # 锚点本身是「已消费」的窗口，严格大于它的才算漏跑。
            windows = [item for item in scan.windows if last_window is None or item > last_window]
            if not windows:
                # 到点了却没有新窗口（锚点正好落在当前窗口）：按准点补一条，
                # 否则 next_run_at 前移之后这次触发会凭空消失。
                window = due or current
                run_id, _, _ = self._persist_run(
                    plan=None,
                    task=task,
                    source=source,
                    dry_run=bool(task["dry_run"]),
                    task_id=task["id"],
                    trigger_label=f"定时：{task['name']}",
                    idempotency_key=f"task-run:{task['id']}:{current:%Y%m%d%H%M}",
                    needs_plan=True,
                    trigger_kind=CrossSeedRunTrigger.SCHEDULE.value,
                    window_start=window,
                    window_end=window,
                )
                run_ids.append(run_id)
                new_last_window = window
            elif catch_up is CrossSeedCatchUpMode.SINGLE:
                first, last = windows[0], windows[-1]
                # 只有一个窗口且没有丢弃时，这就是一次普通准点触发；
                # 多窗口或存在丢弃才需要打补跑标记。
                is_catch_up = len(windows) > 1 or scan.dropped > 0 or scan.truncated > 0
                run_id, _, _ = self._persist_run(
                    plan=None,
                    task=task,
                    source=source,
                    dry_run=bool(task["dry_run"]),
                    task_id=task["id"],
                    trigger_label=(
                        f"补跑：{task['name']}" if is_catch_up else f"定时：{task['name']}"
                    ),
                    idempotency_key=f"task-window:{task['id']}:{first.isoformat()}",
                    needs_plan=True,
                    trigger_kind=(
                        CrossSeedRunTrigger.CATCH_UP.value
                        if is_catch_up
                        else CrossSeedRunTrigger.SCHEDULE.value
                    ),
                    window_start=first,
                    window_end=last,
                    catch_up_windows=len(windows),
                )
                run_ids.append(run_id)
                # 合并语义下，超出上限未入队的窗口也算「已被这一次代表」，
                # 锚点推进到扫描终点，避免下个 tick 再追同一批。
                new_last_window = scan.scanned_through or last
                if is_catch_up:
                    summary = {
                        "missed": len(windows) + scan.dropped + scan.truncated,
                        "enqueued": 1,
                        "dropped": scan.dropped + scan.truncated,
                        "at": current.isoformat(),
                    }
            else:
                remaining = max(1, int(budget))
                for window in windows[:remaining]:
                    run_id, _, _ = self._persist_run(
                        plan=None,
                        task=task,
                        source=source,
                        dry_run=bool(task["dry_run"]),
                        task_id=task["id"],
                        trigger_label=f"补跑：{task['name']}",
                        idempotency_key=f"task-window:{task['id']}:{window.isoformat()}",
                        needs_plan=True,
                        trigger_kind=CrossSeedRunTrigger.CATCH_UP.value,
                        window_start=window,
                        window_end=window,
                        catch_up_windows=1,
                    )
                    run_ids.append(run_id)
                    new_last_window = window
                pending = len(windows) - len(run_ids)
                summary = {
                    "missed": len(windows) + scan.dropped + scan.truncated,
                    "enqueued": len(run_ids),
                    "dropped": scan.dropped + scan.truncated,
                    "pending": pending,
                    "at": current.isoformat(),
                }
                if pending > 0:
                    # 未入队的窗口不推进锚点，下个 tick 继续。排期也必须
                    # 留在「现在」，否则下一个窗口在 30 分钟后，积压会被拖长。
                    next_run = current

        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedTask, task_id)
            if row is not None:
                row.last_run_at = current
                row.next_run_at = next_run
                row.last_window_at = new_last_window
                if summary is not None:
                    row.last_catch_up = summary
                row.updated_at = current
                session.commit()
        return tuple(run_ids)

    def _pause_unschedulable(self, task_id: str, now: datetime) -> None:
        logger.warning("计划任务无法排出下一次触发时间，已自动暂停 task_id=%s", task_id)
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedTask, task_id)
            if row is not None:
                row.status = CrossSeedTaskStatus.PAUSED.value
                row.next_run_at = None
                row.updated_at = now
                session.commit()

    def _persist_run(
        self,
        *,
        plan: dict[str, Any] | None,
        source: dict[str, Any],
        dry_run: bool,
        task_id: str | None,
        trigger_label: str,
        idempotency_key: str,
        needs_plan: bool = False,
        task: dict[str, Any] | None = None,
        trigger_kind: str = CrossSeedRunTrigger.MANUAL.value,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        catch_up_windows: int = 1,
    ) -> tuple[str, list[dict[str, Any]], bool]:
        now = utc_now()
        # 需要先生成计划的运行（计划任务立即执行）现在只有任务配置，
        # 目标站与策略先按任务写，等 driver 召回后再按计划回填。
        target_sites = (
            list(plan.get("target_sites") or [])
            if plan is not None
            else list((task or {}).get("target_sites") or [])
        )
        strategy = (
            str(plan.get("strategy") or "AUTO")
            if plan is not None
            else str((task or {}).get("recall_strategy") or "AUTO")
        )
        source_key = (
            str(plan["source_key"]) if plan is not None else str(source.get("source_key") or "")
        )
        finished = now if (dry_run and plan is not None) else None
        run = CrossSeedRun(
            task_id=task_id,
            source=(CrossSeedRunSource.TASK.value if task_id else CrossSeedRunSource.MANUAL.value),
            trigger_label=trigger_label,
            source_key=source_key,
            source_torrent_name=str(source.get("name") or "源种子"),
            source_site_key=source.get("site_key"),
            target_site_key=str((target_sites or [""])[0]),
            strategy=strategy,
            status=(
                CrossSeedRunStatus.COMPLETED.value if finished else CrossSeedRunStatus.RUNNING.value
            ),
            result=CrossSeedRunResult.DRY_RUN.value if finished else None,
            duration_ms=0,
            idempotency_key=idempotency_key,
            trigger_kind=trigger_kind,
            schedule_window_start=window_start,
            schedule_window_end=window_end,
            catch_up_windows=max(1, int(catch_up_windows)),
            needs_plan=needs_plan,
            started_at=now,
            finished_at=finished,
            created_at=now,
            updated_at=now,
        )
        persisted: list[dict[str, Any]] = []
        with self._session_factory() as session:
            begin_immediate_write(session)
            existing = session.scalar(
                select(CrossSeedRun).where(CrossSeedRun.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return existing.id, [], True
            session.add(run)
            session.flush()
            for item in (plan.get("candidates") if plan is not None else None) or []:
                row = CrossSeedCandidate(
                    run_id=run.id,
                    site_key=str(item.get("site_key") or ""),
                    remote_torrent_id=str(item.get("remote_torrent_id") or ""),
                    title=str(item.get("title") or ""),
                    info_hash=item.get("info_hash"),
                    pieces_hash=item.get("pieces_hash"),
                    strategy=item.get("strategy"),
                    status=str(item.get("status") or CrossSeedCandidateStatus.PENDING.value),
                    confidence=item.get("confidence"),
                    evidence=dict(item.get("evidence") or {}),
                    size_delta_bytes=item.get("size_delta_bytes"),
                    reason=item.get("reason"),
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                persisted.append(
                    {
                        "id": row.id,
                        "site_key": row.site_key,
                        "remote_torrent_id": row.remote_torrent_id,
                        "title": row.title,
                        "info_hash": row.info_hash,
                    }
                )
            session.commit()
        return run.id, persisted, False

    def list_runs(
        self,
        *,
        task_id: str | None = None,
        source: str | None = None,
        result: str | None = None,
        target_site: str | None = None,
        strategy: str | None = None,
        error_code: str | None = None,
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        query = select(CrossSeedRun)
        if task_id:
            query = query.where(CrossSeedRun.task_id == task_id)
        if source:
            query = query.where(CrossSeedRun.source == source)
        if result:
            query = query.where(CrossSeedRun.result == result)
        if target_site:
            query = query.where(CrossSeedRun.target_site_key == target_site)
        if strategy:
            query = query.where(CrossSeedRun.strategy == strategy)
        if error_code:
            query = query.where(CrossSeedRun.error_code == error_code)
        if keyword:
            pattern = f"%{keyword}%"
            query = query.where(CrossSeedRun.source_torrent_name.like(pattern))
        query = query.order_by(CrossSeedRun.started_at.desc())
        with self._session_factory() as session:
            rows = list(session.scalars(query).all())
            total = len(rows)
            start = (page - 1) * page_size
            items = [_run_view(row) for row in rows[start : start + page_size]]
            counts = {
                "success": session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result == CrossSeedRunResult.SUCCESS.value
                    )
                )
                or 0,
                "failed": session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result == CrossSeedRunResult.FAILED.value
                    )
                )
                or 0,
                "skipped": session.scalar(
                    select(func.count()).where(
                        CrossSeedRun.result.in_(
                            (CrossSeedRunResult.SKIPPED.value, CrossSeedRunResult.DRY_RUN.value)
                        )
                    )
                )
                or 0,
            }
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "counts": counts,
        }

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            row = session.get(CrossSeedRun, run_id)
            if row is None:
                raise _not_found()
            candidates = list(
                session.scalars(
                    select(CrossSeedCandidate)
                    .where(CrossSeedCandidate.run_id == run_id)
                    .order_by(CrossSeedCandidate.created_at.asc())
                ).all()
            )
            detail = _run_view(row)
            detail["candidates"] = [
                {
                    "id": item.id,
                    # 执行记录用数据库 uuid，预览用 site:torrent_id；把后者一并
                    # 暴露出来，前端才能把预览候选与执行结果对上。
                    "preview_id": f"{item.site_key}:{item.remote_torrent_id}",
                    "site_key": item.site_key,
                    "remote_torrent_id": item.remote_torrent_id,
                    "title": item.title,
                    "info_hash": item.info_hash,
                    "pieces_hash": item.pieces_hash,
                    "strategy": item.strategy,
                    "status": item.status,
                    "confidence": item.confidence,
                    "evidence": item.evidence,
                    "size_delta_bytes": item.size_delta_bytes,
                    "reason": item.reason,
                }
                for item in candidates
            ]
            return detail

    async def retry_run(self, run_id: str) -> dict[str, Any]:
        detail = self.get_run(run_id)
        if self._execution is None:
            raise _invalid("下载器或站点服务不可用，无法重试")
        source = self._source_by_key(detail["source_key"])
        if source is None and detail.get("task_id"):
            try:
                source = _source_from_task(self.get_task(detail["task_id"]))
            except ApplicationError:
                source = None
        if source is None:
            raise _invalid("源种子已不在扫描结果中，请先执行扫描再重试")
        retryable = {
            CrossSeedCandidateStatus.FAILED.value,
            CrossSeedCandidateStatus.REJECTED.value,
        }
        candidates = [
            {
                "id": item["id"],
                "site_key": item["site_key"],
                "remote_torrent_id": item["remote_torrent_id"],
                "title": item["title"],
                "info_hash": item["info_hash"],
                "status": CrossSeedCandidateStatus.PENDING.value,
            }
            for item in detail["candidates"]
            if item.get("status") in retryable
        ]
        if not candidates:
            raise _invalid("该执行记录没有可重试的候选")

        now = utc_now()
        retry_key = f"retry:{run_id}:{now:%Y%m%d%H%M}"
        retry = CrossSeedRun(
            task_id=detail["task_id"],
            source=detail["source"],
            trigger_label=f"重试：{detail['trigger_label']}",
            source_key=detail["source_key"],
            source_torrent_name=detail["source_torrent_name"],
            source_site_key=detail["source_site_key"],
            target_site_key=detail["target_site_key"],
            strategy=detail["strategy"],
            status=CrossSeedRunStatus.RUNNING.value,
            idempotency_key=retry_key,
            started_at=now,
            created_at=now,
            updated_at=now,
        )
        with self._session_factory() as session:
            begin_immediate_write(session)
            duplicated = session.scalar(
                select(CrossSeedRun).where(CrossSeedRun.idempotency_key == retry_key)
            )
            if duplicated is not None:
                return {
                    "run_id": duplicated.id,
                    "accepted": True,
                    "status": CrossSeedRunStatus.RUNNING.value,
                    "detail": "该记录已在本分钟发起过重试",
                }
            session.add(retry)
            session.flush()
            for item in candidates:
                session.add(
                    CrossSeedCandidate(
                        run_id=retry.id,
                        site_key=str(item["site_key"]),
                        remote_torrent_id=str(item["remote_torrent_id"]),
                        title=str(item["title"]),
                        info_hash=item.get("info_hash"),
                        strategy=detail["strategy"],
                        status=CrossSeedCandidateStatus.PENDING.value,
                        evidence={"retry_of": item["id"]},
                        created_at=now,
                        updated_at=now,
                    )
                )
            session.commit()
        return {
            "run_id": retry.id,
            "accepted": True,
            "status": CrossSeedRunStatus.RUNNING.value,
            "detail": "已入队，等待后台执行",
        }

    async def reconcile_run(self, run_id: str) -> dict[str, Any]:
        self.get_run(run_id)
        if self._execution is None:
            raise _invalid("下载器服务不可用，无法对账")
        return await self._execution.reconcile_run(run_id=run_id)

    def _source_by_key(self, source_key: str) -> dict[str, Any] | None:
        if not source_key:
            return None
        with self._session_factory() as session:
            row = session.get(CrossSeedSource, source_key)
            return _source_view(row) if row is not None else None

    async def preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        source_key = str(payload.get("source_key") or "")
        if not source_key:
            raise _invalid("缺少源种子")
        source = self._source_by_key(source_key)
        if source is None:
            raise _invalid("源种子尚未扫描，请先执行扫描")
        if self._matching is None:
            raise _invalid("站点服务不可用，无法生成候选")
        result = await self._matching.build_preview(
            source,
            list(payload.get("target_sites") or []),
            strategy=str(payload.get("recall_strategy") or "AUTO"),
            dry_run=bool(payload.get("dry_run", False)),
        )
        self._remember_plan(result)
        return result

    def _remember_plan(self, plan: dict[str, Any]) -> None:
        self._plans[plan["plan_digest"]] = plan
        while len(self._plans) > _MAX_PLANS:
            self._plans.pop(next(iter(self._plans)))

    async def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        plan_digest = str(payload.get("plan_digest") or "")
        if not plan_digest:
            raise _invalid("缺少 plan_digest")
        plan = self._plans.get(plan_digest)
        if plan is None:
            raise _invalid("执行计划不存在或已过期，请重新预览")
        # 试运行语义由预览计划决定，不能在执行时用 payload 翻面绕过摘要绑定。
        dry_run = bool(plan.get("dry_run", False))
        if "dry_run" in payload and bool(payload["dry_run"]) != dry_run:
            raise _invalid("试运行模式与预览计划不一致，请重新生成候选")
        expected = payload.get("expected_candidate_count")
        if expected is not None and int(expected) != len(plan.get("candidates") or []):
            raise _invalid("候选数量与预览计划不一致")
        source = self._source_by_key(str(plan["source_key"]))
        if source is None:
            raise _invalid("源种子尚未扫描，请先执行扫描")
        execution = self._execution
        if not dry_run and execution is None:
            raise _invalid("下载器或站点服务不可用，无法执行辅种")

        idempotency_key = f"{'dry-run' if dry_run else 'execute'}:{plan_digest}"
        run_id, persisted, reused = self._persist_run(
            plan=plan,
            source=source,
            dry_run=dry_run,
            task_id=None,
            trigger_label="手动辅种（试运行）" if dry_run else "手动辅种",
            idempotency_key=idempotency_key,
        )
        if reused:
            with self._session_factory() as session:
                existing = session.get(CrossSeedRun, run_id)
                return {
                    "run_id": run_id,
                    "accepted": True,
                    "status": existing.status if existing is not None else None,
                    "result": existing.result if existing is not None else None,
                    "detail": "该计划已执行过，返回原执行记录",
                }
        if dry_run:
            return {
                "run_id": run_id,
                "accepted": True,
                "status": CrossSeedRunStatus.COMPLETED.value,
                "result": CrossSeedRunResult.DRY_RUN.value,
                "detail": f"试运行：记录 {len(persisted)} 个候选",
            }
        return {
            "run_id": run_id,
            "accepted": True,
            "status": CrossSeedRunStatus.RUNNING.value,
            "detail": "已入队，等待后台执行",
        }

    # ------------------------------------------------------------------
    # 后台执行队列：CrossSeedDriver 认领并推进，HTTP 侧只负责入队
    # ------------------------------------------------------------------

    def list_runnable_run_ids(self, *, limit: int = 4, stale_seconds: int = 600) -> tuple[str, ...]:
        """待执行或认领已过期的运行记录，按入队顺序返回。"""

        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        with self._session_factory() as session:
            rows = session.scalars(
                select(CrossSeedRun.id)
                .where(
                    CrossSeedRun.status == CrossSeedRunStatus.RUNNING.value,
                    CrossSeedRun.finished_at.is_(None),
                    or_(
                        CrossSeedRun.claimed_at.is_(None),
                        CrossSeedRun.claimed_at < cutoff,
                    ),
                )
                .order_by(CrossSeedRun.started_at.asc())
                .limit(max(1, limit))
            ).all()
            return tuple(str(item) for item in rows)

    def claim_run(self, run_id: str, *, stale_seconds: int = 600) -> bool:
        """抢占一条运行记录；抢不到说明已完成或已被别的 worker 拿走。

        读判与写入在同一个 immediate 事务里，SQLite 的写锁保证不会双认领。
        """

        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedRun, run_id)
            if (
                row is None
                or row.status != CrossSeedRunStatus.RUNNING.value
                or row.finished_at is not None
            ):
                return False
            if row.claimed_at is not None and row.claimed_at >= cutoff:
                return False
            row.claimed_at = now
            row.updated_at = now
            session.commit()
            return True

    async def execute_claimed_run(self, run_id: str) -> dict[str, Any] | None:
        """推进一条已认领的运行：必要时先召回，再走统一执行链。"""

        execution = self._execution
        if execution is None:
            # 不能静默返回：运行记录会永远停在 RUNNING，用户看不到任何失败。
            return self._abort_run(run_id, "CROSS_SEED_SITE_UNAVAILABLE", "站点或下载器服务不可用")
        context = self._load_run_context(run_id)
        if context is None:
            return self._abort_run(run_id, "CROSS_SEED_RUN_NOT_FOUND", "运行记录不存在")
        task = context["task"]
        if context["needs_plan"]:
            prepared = await self._prepare_plan(run_id, task)
            if prepared != "READY":
                return None if prepared is None else {"run_id": run_id, "result": prepared}
            context = self._load_run_context(run_id)
            if context is None:
                return None
        source = self._source_by_key(context["source_key"])
        if source is None and task is not None:
            source = _source_from_task(task)
        if source is None or not source.get("downloader_id") or not source.get("save_path"):
            return self._abort_run(run_id, "CROSS_SEED_SOURCE_MISSING", "源种子已不存在于下载器")
        result = await execution.execute_candidates(
            run_id=run_id, source=source, candidates=context["candidates"]
        )
        self._sync_task_result(run_id)
        return result

    def _sync_task_result(self, run_id: str) -> None:
        """把运行结果回写到任务的 ``last_result``。

        列表里的「最近结果」列与结果筛选都读这个字段；不回写的话列永远是
        「—」、筛选永远为空。只改结果字段，不动 ``version`` —— 否则一次后台
        执行就会让用户正在编辑的 `If-Match` 失效。
        """

        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None or not run.task_id:
                return
            task = session.get(CrossSeedTask, run.task_id)
            if task is None:
                return
            task.last_result = run.result
            session.commit()

    def _load_run_context(self, run_id: str) -> dict[str, Any] | None:
        with self._session_factory() as session:
            row = session.get(CrossSeedRun, run_id)
            if row is None:
                return None
            task_row = session.get(CrossSeedTask, row.task_id) if row.task_id else None
            candidates = [
                {
                    "id": item.id,
                    "site_key": item.site_key,
                    "remote_torrent_id": item.remote_torrent_id,
                    "title": item.title,
                    "info_hash": item.info_hash,
                }
                for item in session.scalars(
                    select(CrossSeedCandidate)
                    .where(CrossSeedCandidate.run_id == run_id)
                    .order_by(CrossSeedCandidate.created_at.asc())
                ).all()
            ]
            return {
                "source_key": row.source_key,
                "needs_plan": bool(row.needs_plan),
                "task": _task_view(task_row) if task_row is not None else None,
                "candidates": candidates,
            }

    async def _prepare_plan(self, run_id: str, task: dict[str, Any] | None) -> str | None:
        if task is None:
            self._abort_run(run_id, "CROSS_SEED_TASK_NOT_FOUND", "计划任务已被删除")
            return None
        matching = self._matching
        if matching is None:
            self._abort_run(run_id, "CROSS_SEED_SITE_UNAVAILABLE", "站点服务不可用")
            return None
        source = self._source_by_key(task["source_key"]) or _source_from_task(task)
        try:
            plan = await matching.build_preview(
                source,
                list(task["target_sites"]),
                strategy=str(task["recall_strategy"] or "AUTO"),
                dry_run=bool(task["dry_run"]),
            )
        except ApplicationError as exc:
            self._abort_run(run_id, exc.code, exc.detail)
            return None
        except Exception as exc:  # noqa: BLE001 - 召回失败必须收敛运行记录，不能让它一直转圈
            logger.exception("跨站辅种召回失败 run_id=%s", run_id)
            self._abort_run(run_id, "CROSS_SEED_PLAN_FAILED", type(exc).__name__)
            return None
        self._attach_plan(run_id, plan)
        if bool(task["dry_run"]):
            self._finish_dry_run(run_id, plan)
            return CrossSeedRunResult.DRY_RUN.value
        return "READY"

    def _attach_plan(self, run_id: str, plan: dict[str, Any]) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None:
                return
            run.target_site_key = str((plan.get("target_sites") or [""])[0])
            run.strategy = str(plan.get("strategy") or run.strategy or "AUTO")
            run.needs_plan = False
            run.updated_at = now
            existing = {
                (item.site_key, item.remote_torrent_id)
                for item in session.scalars(
                    select(CrossSeedCandidate).where(CrossSeedCandidate.run_id == run_id)
                ).all()
            }
            for item in plan.get("candidates") or []:
                key = (str(item.get("site_key") or ""), str(item.get("remote_torrent_id") or ""))
                if key in existing:
                    continue
                existing.add(key)
                session.add(
                    CrossSeedCandidate(
                        run_id=run_id,
                        site_key=key[0],
                        remote_torrent_id=key[1],
                        title=str(item.get("title") or ""),
                        info_hash=item.get("info_hash"),
                        pieces_hash=item.get("pieces_hash"),
                        strategy=item.get("strategy"),
                        status=str(item.get("status") or CrossSeedCandidateStatus.PENDING.value),
                        confidence=item.get("confidence"),
                        evidence=dict(item.get("evidence") or {}),
                        size_delta_bytes=item.get("size_delta_bytes"),
                        reason=item.get("reason"),
                        created_at=now,
                        updated_at=now,
                    )
                )
            session.commit()

    def _finish_dry_run(self, run_id: str, plan: dict[str, Any]) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None:
                return
            run.status = CrossSeedRunStatus.COMPLETED.value
            run.result = CrossSeedRunResult.DRY_RUN.value
            run.error_code = None
            run.error_detail = f"试运行：召回 {len(plan.get('candidates') or [])} 个候选"
            run.finished_at = now
            run.duration_ms = int((now - run.started_at).total_seconds() * 1000)
            run.updated_at = now
            session.commit()
        self._sync_task_result(run_id)

    def _abort_run(self, run_id: str, code: str, detail: str) -> dict[str, Any] | None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None:
                return None
            run.status = CrossSeedRunStatus.COMPLETED.value
            run.result = CrossSeedRunResult.FAILED.value
            run.error_code = code
            run.error_detail = detail
            run.finished_at = now
            run.duration_ms = int((now - run.started_at).total_seconds() * 1000)
            run.updated_at = now
            session.commit()
        self._sync_task_result(run_id)
        return {
            "run_id": run_id,
            "accepted": True,
            "status": CrossSeedRunStatus.COMPLETED.value,
            "result": CrossSeedRunResult.FAILED.value,
            "error_code": code,
            "detail": detail,
        }

    def settings(self) -> dict[str, Any]:
        with self._session_factory() as session:
            auto_approved = self._auto_approved(session)
        index = self._hash_index
        index_enabled = bool(index is not None and index.enabled)
        return {
            "auto_approved": auto_approved,
            "request_budget": 300,
            "request_interval_seconds": 6,
            "cache_ttl_hours": 24,
            "skip_checking": False,
            # 索引层只展示「是否启用 / 有哪些供给方」，凭证永远不出后端
            "index_enabled": index_enabled,
            "index_providers": list(index.provider_keys) if index_enabled and index else [],
        }

    async def refresh_hash_index(self, *, limit: int = 200) -> dict[str, Any]:
        """用已扫描源种子的 info hash 批量刷新索引。

        IYUU 的批量查询以源种子 infohash 为键。``limit`` 是本次最多提交的
        hash 数（默认一批 200 个），避免前端请求被多批站点响应拖到超时；
        调用方重复触发即可逐步覆盖全量。
        """

        index = self._hash_index
        if index is None or not index.enabled:
            raise _invalid("pieces-hash 索引未启用")
        hashes: list[str] = []
        with self._session_factory() as session:
            rows = session.scalars(
                select(CrossSeedSource).where(CrossSeedSource.status != "IGNORED")
            ).all()
        for row in rows:
            torrent_hash = str(row.torrent_hash or "").strip().lower()
            if torrent_hash:
                hashes.append(torrent_hash)
            if len(hashes) >= max(1, min(int(limit), 2000)):
                break
        result: dict[str, Any] = await index.refresh(hashes)
        return result

    def clear_cache(self) -> dict[str, Any]:
        """清理预览计划缓存（执行幂等缓存的来源）；扫描结果已落库，不受影响。"""

        cleared = len(self._plans)
        self._plans.clear()
        return {"cleared": True, "plans_cleared": cleared}
