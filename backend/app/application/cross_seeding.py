"""跨站辅种应用服务。

提供计划任务 CRUD、执行记录查询、统计卡片、源种子扫描与候选预览。

计划任务是**作用域型**的：绑定「扫描哪些下载器 + 过滤条件 + 目标站点 + 预算」，
每个调度窗口产生一条批次（``cross_seed_batch``），批次扫描范围内源、按预算
逐片派发子运行（``cross_seed_run``，仍然是一个源种子一次执行），最后聚合结果。
手动「单种子辅种」保留为即时执行入口，不建批次。

实际的外部写（下载器 ADD）不在这里同步执行：所有执行都只往 ``cross_seed_run``
落一条待执行的运行记录并立即返回，由 ``CrossSeedDriver`` 在后台认领并推进。
这样 202 的语义才是真的，前端也不会因为几十 GB 的 Piece 校验而超时。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding_execution import CrossSeedExecutionService
from backend.app.application.cross_seeding_matching import CrossSeedMatchingService
from backend.app.application.cross_seeding_sources import CrossSeedSourceScanner, ScanOutcome
from backend.app.application.errors import ApplicationError
from backend.app.domain.cross_seed_filter import SourceFilter
from backend.app.domain.cross_seeding import (
    DEFAULT_MAX_ADDS_PER_RUN,
    DEFAULT_MAX_NAME_SEARCH_PER_RUN,
    DEFAULT_MAX_SOURCES_PER_RUN,
    DEFAULT_ONLY_NEW_SINCE_LAST_RUN,
    CrossSeedBatchItemReason,
    CrossSeedBatchItemState,
    CrossSeedBatchPhase,
    CrossSeedBatchStatus,
    CrossSeedCandidateStatus,
    CrossSeedCatchUpMode,
    CrossSeedRecallStrategy,
    CrossSeedRunResult,
    CrossSeedRunSource,
    CrossSeedRunStatus,
    CrossSeedRunTrigger,
    CrossSeedScheduleMode,
    CrossSeedSourceStateStatus,
    CrossSeedTaskStatus,
    next_schedule_at,
    normalize_site_key,
    scan_schedule_windows,
    validate_schedule,
)
from backend.app.domain.notification import NotificationEventType
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedBatch,
    CrossSeedBatchItem,
    CrossSeedCandidate,
    CrossSeedRun,
    CrossSeedScanJob,
    CrossSeedSource,
    CrossSeedSourceState,
    CrossSeedTask,
    Site,
    new_uuid,
    utc_now,
)

if TYPE_CHECKING:
    from backend.app.application.downloaders import DownloaderService
    from backend.app.infrastructure.authorized_paths import AuthorizedPathScope

# 预览计划只用于把 preview 与 execute 串起来，超过上限后最旧的计划自然失效，
# 避免长期运行时无限增长。
_MAX_PLANS = 50
# 单次 tick 最多派发多少个源：批次可以跨 tick 推进，但一次建几千条子运行会把
# 执行队列一次塞满，反而拖慢「手动立即执行」。
_DEFAULT_DISPATCH_LIMIT = 100
# 每个任务保留最近多少个批次的明细；更老的批次只留聚合统计。
_BATCH_ITEM_RETENTION = 10

logger = logging.getLogger("packbreaker.cross_seeding")


def _invalid(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_PLAN_INVALID",
        status=422,
        title="辅种计划参数无效",
        detail=detail,
    )


def _filter_invalid(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_FILTER_INVALID",
        status=422,
        title="辅种过滤条件无效",
        detail=detail,
    )


def _scope_empty(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_SCOPE_EMPTY",
        status=422,
        title="辅种范围为空",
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


def _batch_not_found() -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_BATCH_NOT_FOUND",
        status=404,
        title="执行批次不存在",
        detail="指定的批次不存在或已被清理",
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


def _filter_from_payload(payload: Any) -> SourceFilter:
    """把请求体里的过滤器收敛成领域对象；非法配置转成稳定错误码。"""

    try:
        return SourceFilter.from_payload(payload)
    except ValueError as exc:
        raise _filter_invalid(str(exc)) from exc


def _downloader_ids(payload: Any) -> list[str]:
    if isinstance(payload, str):
        payload = [payload]
    if not isinstance(payload, (list, tuple, set)):
        raise _invalid("source_downloader_ids 必须是下载器 id 数组")
    result: list[str] = []
    for item in payload:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    if not result:
        raise _invalid("至少选择一个要扫描的下载器")
    if len(result) > 32:
        raise _invalid("最多选择 32 个下载器")
    return result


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
    name = payload.get("name")
    if name is not None or not partial:
        text = str(name or "").strip()
        if not text:
            raise _invalid("请填写任务名")
        if len(text) > 255:
            raise _invalid("name 超出长度限制")
        result["name"] = text

    if "source_downloader_ids" in payload or not partial:
        result["source_downloader_ids"] = _downloader_ids(payload.get("source_downloader_ids"))

    if "source_filters" in payload or not partial:
        source_filter = _filter_from_payload(payload.get("source_filters") or {})
        result["source_filters"] = source_filter.to_payload()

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

    # 预算字段：0 表示「不限」（仅 max_sources 允许 0）
    if "max_sources_per_run" in payload:
        result["max_sources_per_run"] = _bounded_int(
            payload.get("max_sources_per_run"),
            default=DEFAULT_MAX_SOURCES_PER_RUN,
            low=0,
            high=20000,
            field="max_sources_per_run",
        )
    elif not partial:
        result["max_sources_per_run"] = DEFAULT_MAX_SOURCES_PER_RUN
    if "max_adds_per_run" in payload:
        result["max_adds_per_run"] = _bounded_int(
            payload.get("max_adds_per_run"),
            default=DEFAULT_MAX_ADDS_PER_RUN,
            low=1,
            high=500,
            field="max_adds_per_run",
        )
    elif not partial:
        result["max_adds_per_run"] = DEFAULT_MAX_ADDS_PER_RUN
    if "max_name_search_per_run" in payload:
        result["max_name_search_per_run"] = _bounded_int(
            payload.get("max_name_search_per_run"),
            default=DEFAULT_MAX_NAME_SEARCH_PER_RUN,
            low=0,
            high=500,
            field="max_name_search_per_run",
        )
    elif not partial:
        result["max_name_search_per_run"] = DEFAULT_MAX_NAME_SEARCH_PER_RUN

    if "skip_seeded_sites" in payload or not partial:
        result["skip_seeded_sites"] = bool(payload.get("skip_seeded_sites", True))
    if "only_new_since_last_run" in payload or not partial:
        result["only_new_since_last_run"] = bool(
            payload.get("only_new_since_last_run", DEFAULT_ONLY_NEW_SINCE_LAST_RUN)
        )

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
    try:
        filter_summary = _filter_from_payload(row.source_filters).describe()
    except ApplicationError:
        filter_summary = ["过滤条件无法解析"]
    return {
        "id": row.id,
        "name": row.name,
        "source_downloader_ids": list(row.source_downloader_ids or []),
        "source_filters": dict(row.source_filters or {}),
        "filter_summary": filter_summary,
        "max_sources_per_run": int(row.max_sources_per_run or 0),
        "max_adds_per_run": int(row.max_adds_per_run or 0),
        "max_name_search_per_run": int(row.max_name_search_per_run or 0),
        "skip_seeded_sites": bool(row.skip_seeded_sites),
        "only_new_since_last_run": bool(row.only_new_since_last_run),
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
        "batch_id": row.batch_id,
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
        "allow_name_search": bool(row.allow_name_search),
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
        "member_downloaders": list(row.member_downloaders or []),
        "torrent_hashes": list(row.torrent_hashes or []),
        "fingerprint": dict(row.fingerprint or {}),
        "first_seen_at": row.first_seen_at,
    }


def _scan_view(row: CrossSeedScanJob) -> dict[str, Any]:
    return {
        "scan_id": row.id,
        "status": row.status,
        "trigger_label": row.trigger_label,
        "downloader_ids": list(row.downloader_ids or []),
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


def _batch_view(row: CrossSeedBatch, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "trigger_label": row.trigger_label,
        "trigger_kind": row.trigger_kind,
        "schedule_window_start": row.schedule_window_start,
        "schedule_window_end": row.schedule_window_end,
        "catch_up_windows": int(row.catch_up_windows or 1),
        "status": row.status,
        "phase": row.phase,
        "dry_run": bool(row.dry_run),
        "downloader_ids": list(row.downloader_ids or []),
        "target_sites": list(row.target_sites or []),
        "stats": dict(stats if stats is not None else (row.stats or {})),
        "skip_reasons": dict(row.skip_reasons or {}),
        "result": row.result,
        "error_code": row.error_code,
        "error_detail": row.error_detail,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
    }


def _batch_item_view(row: CrossSeedBatchItem) -> dict[str, Any]:
    return {
        "source_key": row.source_key,
        "source_name": row.source_name,
        "size_bytes": int(row.size_bytes or 0),
        "state": row.state,
        "skip_reason": row.skip_reason,
        "skip_detail": row.skip_detail,
        "run_id": row.run_id,
        "updated_at": row.updated_at,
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
        dispatch_limit: int = _DEFAULT_DISPATCH_LIMIT,
        notification_service: Any | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._timezone = timezone
        self._downloader_service = downloader_service
        self._site_service = site_service
        self._hash_index = hash_index
        # 通知是可选的旁路能力：未装配（测试、单测）时直接跳过，不影响主流程。
        self._notifications = notification_service
        self._dispatch_limit = max(1, int(dispatch_limit))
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

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------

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
            last_scanned_at = session.scalar(select(func.max(CrossSeedSource.scanned_at)))
        return {
            "source_count": int(source_count),
            "last_scanned_at": last_scanned_at,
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

    # ------------------------------------------------------------------
    # 源种子
    # ------------------------------------------------------------------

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

    async def facets(self, *, downloader_ids: list[str] | None = None) -> dict[str, Any]:
        """给前端选过滤条件用的候选值：标签、分类、目录。

        直接读下载器当前列表，而不是读扫描结果 —— 扫描只保留「已通过过滤器」的
        源，用它反推候选值会形成鸡生蛋：第一次配置时什么都选不到。
        """

        if self._downloader_service is None:
            raise _invalid("未配置下载器服务，无法读取过滤候选值")
        wanted = {str(item) for item in (downloader_ids or []) if str(item)}
        tags: dict[str, int] = {}
        categories: dict[str, int] = {}
        paths: dict[str, int] = {}
        total = 0
        for view in self._downloader_service.list_downloaders():
            if not view.enabled:
                continue
            if wanted and view.id not in wanted:
                continue
            try:
                torrents = await self._downloader_service.list_all_torrents(view.id)
            except Exception:  # noqa: BLE001 - 单台不可用不影响其它下载器的候选值
                continue
            for torrent in torrents:
                total += 1
                for tag in torrent.tags or ():
                    text = str(tag).strip()
                    if text:
                        tags[text] = tags.get(text, 0) + 1
                if torrent.category:
                    categories[str(torrent.category)] = categories.get(str(torrent.category), 0) + 1
                path = str(torrent.save_path or "").strip()
                if path:
                    paths[path] = paths.get(path, 0) + 1
        return {
            "total": total,
            "tags": _sorted_facets(tags),
            "categories": _sorted_facets(categories),
            "paths": _sorted_facets(paths, limit=200),
        }

    # ------------------------------------------------------------------
    # 扫描（手动）
    # ------------------------------------------------------------------

    async def scan_sources(self, *, downloader_ids: list[str] | None = None) -> dict[str, Any]:
        """同步扫描；HTTP 入口改为 ``enqueue_scan`` + 轮询，这里留给内部与测试。"""

        if self._scanner is None:
            return {"accepted": False, "scanned": 0, "message": "未配置下载器服务"}
        outcome = await self._scanner.scan_with_stats(downloader_ids=downloader_ids)
        stats = self._store_sources(
            outcome.items, scope_downloader_ids=list(outcome.downloader_ids)
        )
        return {
            "accepted": True,
            "scanned": int(stats["total"]),
            "message": f"已扫描 {stats['total']} 组可辅种源种子",
        }

    def enqueue_scan(
        self,
        *,
        trigger_label: str = "手动扫描",
        downloader_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """把扫描排进后台队列；已有排队或执行中的扫描时复用同一条记录。"""

        if self._scanner is None:
            raise _invalid("未配置下载器服务，无法扫描源种子")
        now = utc_now()
        scope = [str(item) for item in (downloader_ids or []) if str(item)]
        with self._session_factory() as session:
            begin_immediate_write(session)
            ongoing = list(
                session.scalars(
                    select(CrossSeedScanJob)
                    .where(
                        CrossSeedScanJob.status.in_(("PENDING", "RUNNING")),
                        CrossSeedScanJob.finished_at.is_(None),
                    )
                    .order_by(CrossSeedScanJob.created_at.desc())
                    .limit(20)
                ).all()
            )
            # 只有既有扫描能覆盖这次请求的范围才复用：全量扫描（空范围）覆盖任何
            # 请求；同范围重复点击合并；其余情况（比如正在扫 A 又点了扫 B）另建
            # 一条，否则新范围会被静默忽略。
            wanted_scope = set(scope)
            for candidate in ongoing:
                existing_scope = {str(item) for item in (candidate.downloader_ids or []) if item}
                if not existing_scope or existing_scope == wanted_scope:
                    return {
                        **_scan_view(candidate),
                        "accepted": True,
                        "detail": "已有扫描任务在排队或执行中",
                    }
            job = CrossSeedScanJob(
                id=new_uuid(),
                status="PENDING",
                trigger_label=trigger_label,
                downloader_ids=scope,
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
        scope: list[str] = []
        with self._session_factory() as session:
            row = session.get(CrossSeedScanJob, scan_id)
            if row is not None:
                scope = list(row.downloader_ids or [])
        try:
            outcome = await scanner.scan_with_stats(downloader_ids=scope)
            stats = self._store_sources(
                outcome.items,
                scope_downloader_ids=list(outcome.downloader_ids) or scope,
            )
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

    def _store_sources(
        self,
        scanned: list[dict[str, Any]],
        *,
        scope_downloader_ids: list[str] | None = None,
        prune: bool = True,
    ) -> dict[str, int]:
        """按**扫描范围**覆盖写：范围内仍在的源更新字段，范围内消失的源删除。

        此前是整表覆盖写：任务 A 只扫下载器 1、任务 B 只扫下载器 2 时，后跑的
        那轮会把另一台的源当成「已消失」删掉，预览与重试随即失效。现在只对本次
        扫描真的读到的下载器做差集删除；``scope`` 为空（全部下载器）时保持旧行为。

        ``IGNORED`` / ``SELECTED`` 是人工标注，重扫只更新客观字段，
        不覆盖这两个状态；``first_seen_at`` 是增量基线，同样只在首次入库时写入。

        ``prune=False`` 用于**带过滤条件的扫描**：此时 ``scanned`` 只是过滤后的
        子集，差集删除会把被过滤掉的源整批抹掉 —— 实际踩到过一次：带 hash 过滤
        的干跑批次把 1247 个源删到只剩 1 个。带过滤的批次只 upsert、不删除。
        """

        now = utc_now()
        added = 0
        removed = 0
        scope = [str(item) for item in (scope_downloader_ids or []) if str(item)]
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
                    row = CrossSeedSource(
                        source_key=key,
                        status="SCANNED",
                        first_seen_at=now,
                        created_at=now,
                    )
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
                row.member_downloaders = list(item.get("member_downloaders") or [])
                row.torrent_hashes = list(item.get("torrent_hashes") or [])
                row.fingerprint = dict(item.get("fingerprint") or {})
                row.scanned_at = now
                row.updated_at = now
            # 空结果多半是下载器临时不可用，不能据此清空源列表 —— 否则一次
            # 抖动就会让预览与「重试」全部失效。有结果时才做差集删除。
            if seen and prune:
                for key, row in existing.items():
                    if key in seen:
                        continue
                    members = set(row.member_downloaders or []) or {row.downloader_id}
                    if scope and not members & set(scope):
                        continue
                    removed += 1
                    session.delete(row)
            session.commit()
        return {"total": len(seen), "added": added, "removed": removed}

    # ------------------------------------------------------------------
    # 计划任务
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # 作用域校验
    # ------------------------------------------------------------------

    def _validate_scope(
        self,
        *,
        downloader_ids: list[str] | None,
        target_sites: list[str] | None,
    ) -> None:
        """拒绝不存在的下载器 id 与未启用的站点，避免任务建完扫出 0 个源。

        未装配对应服务（单测、脚本）时跳过：无法校验不等于要拒绝。
        """

        if downloader_ids and self._downloader_service is not None:
            known_downloaders = {view.id for view in self._downloader_service.list_downloaders()}
            unknown = [item for item in downloader_ids if item not in known_downloaders]
            if unknown:
                raise _invalid(f"下载器不存在或已删除：{'、'.join(unknown[:3])}")
        if target_sites and self._site_service is not None:
            with self._session_factory() as session:
                known_sites = {
                    normalize_site_key(item)
                    for item in session.scalars(
                        select(Site.type).where(Site.enabled.is_(True))
                    ).all()
                }
            unknown_sites = [
                item for item in target_sites if normalize_site_key(item) not in known_sites
            ]
            if unknown_sites:
                raise _invalid(f"站点未启用或不存在：{'、'.join(unknown_sites[:3])}")

    def create_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = _task_payload(payload)
        self._validate_scope(
            downloader_ids=list(values.get("source_downloader_ids") or []),
            target_sites=list(values.get("target_sites") or []),
        )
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
            self._validate_scope(
                downloader_ids=values.get("source_downloader_ids"),
                target_sites=values.get("target_sites"),
            )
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
        """删除计划任务定义；历史批次与执行记录保留，task_id 由外键置空。

        批次的作用域配置存在任务上，因此未完成的批次会以
        ``CROSS_SEED_TASK_NOT_FOUND`` 收敛；但已经派发出去的子运行带着自己的
        源与候选上下文，仍会跑完 —— 避免「点了删除、后台却在 ADD 一半被掐断」
        留下半截 journal。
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
        """兼容包装：只入队一条批次，返回首个批次 id。"""

        batch_ids = self.enqueue_scheduled_tasks(task_id, now=now, budget=1)
        return batch_ids[0] if batch_ids else None

    def enqueue_scheduled_tasks(
        self, task_id: str, *, now: datetime | None = None, budget: int = 1
    ) -> tuple[str, ...]:
        """把到点的计划任务入队为批次，并按补跑策略展开停机跨过的窗口。

        返回实际新建（或已存在）的批次 id；空元组表示任务已暂停、已改为
        手动或还没到点。``budget`` 是本轮允许入队的批次数（全局背压），
        ``PER_WINDOW`` 只入队预算内的窗口，未入队的窗口留给下个 tick。

        幂等性由窗口唯一索引与窗口级幂等键保证：重启后从同一个锚点重新
        枚举，得到的窗口集合相同，重复入队会撞键并复用已有批次。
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
        batch_ids: list[str] = []
        new_last_window: datetime | None = last_window
        summary: dict[str, Any] | None = None

        if catch_up is CrossSeedCatchUpMode.NONE:
            # 历史行为：只补一条，幂等键沿用分钟桶。
            batch_id, _ = self._create_batch(
                task=task,
                trigger_label=f"定时：{task['name']}",
                trigger_kind=CrossSeedRunTrigger.SCHEDULE.value,
                idempotency_key=f"task-run:{task['id']}:{current:%Y%m%d%H%M}",
                window_start=due or current,
                window_end=due or current,
            )
            batch_ids.append(batch_id)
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
                batch_id, _ = self._create_batch(
                    task=task,
                    trigger_label=f"定时：{task['name']}",
                    trigger_kind=CrossSeedRunTrigger.SCHEDULE.value,
                    idempotency_key=f"task-run:{task['id']}:{current:%Y%m%d%H%M}",
                    window_start=window,
                    window_end=window,
                )
                batch_ids.append(batch_id)
                new_last_window = window
            elif catch_up is CrossSeedCatchUpMode.SINGLE:
                first, last = windows[0], windows[-1]
                # 只有一个窗口且没有丢弃时，这就是一次普通准点触发；
                # 多窗口或存在丢弃才需要打补跑标记。
                is_catch_up = len(windows) > 1 or scan.dropped > 0 or scan.truncated > 0
                batch_id, _ = self._create_batch(
                    task=task,
                    trigger_label=(
                        f"补跑：{task['name']}" if is_catch_up else f"定时：{task['name']}"
                    ),
                    trigger_kind=(
                        CrossSeedRunTrigger.CATCH_UP.value
                        if is_catch_up
                        else CrossSeedRunTrigger.SCHEDULE.value
                    ),
                    idempotency_key=f"task-window:{task['id']}:{first.isoformat()}",
                    window_start=first,
                    window_end=last,
                    catch_up_windows=len(windows),
                )
                batch_ids.append(batch_id)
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
                    batch_id, _ = self._create_batch(
                        task=task,
                        trigger_label=f"补跑：{task['name']}",
                        trigger_kind=CrossSeedRunTrigger.CATCH_UP.value,
                        idempotency_key=f"task-window:{task['id']}:{window.isoformat()}",
                        window_start=window,
                        window_end=window,
                        catch_up_windows=1,
                    )
                    batch_ids.append(batch_id)
                    new_last_window = window
                pending = len(windows) - len(batch_ids)
                summary = {
                    "missed": len(windows) + scan.dropped + scan.truncated,
                    "enqueued": len(batch_ids),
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
        return tuple(batch_ids)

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

    async def run_task_now(self, task_id: str) -> dict[str, Any]:
        """立即执行计划任务：只入队一条批次，召回与 ADD 由后台 driver 推进。

        同一任务的重复点击会落在同一分钟桶里，被幂等键合并，
        不会重复建批次。
        """

        task = self.get_task(task_id)
        if self._matching is None or self._execution is None:
            raise _invalid("站点或下载器服务不可用，无法执行计划任务")
        if not task["source_downloader_ids"]:
            raise _scope_empty("任务没有选择要扫描的下载器")
        now = utc_now()
        batch_id, reused = self._create_batch(
            task=task,
            trigger_label=task["name"],
            trigger_kind=CrossSeedRunTrigger.MANUAL.value,
            idempotency_key=f"task-run:{task['id']}:{now:%Y%m%d%H%M}",
            window_start=None,
            window_end=None,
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
            "batch_id": batch_id,
            "run_id": batch_id,
            "accepted": True,
            "status": CrossSeedBatchStatus.RUNNING.value,
            "result": None,
            "detail": "已入队，等待后台执行" if not reused else "该任务已在本分钟入队",
        }

    # ------------------------------------------------------------------
    # 批次队列：driver 认领并推进
    # ------------------------------------------------------------------

    def _create_batch(
        self,
        *,
        task: dict[str, Any],
        trigger_label: str,
        trigger_kind: str,
        idempotency_key: str,
        window_start: datetime | None,
        window_end: datetime | None,
        catch_up_windows: int = 1,
    ) -> tuple[str, bool]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            existing = session.scalar(
                select(CrossSeedBatch).where(CrossSeedBatch.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return existing.id, True
            row = CrossSeedBatch(
                id=new_uuid(),
                task_id=str(task["id"]),
                trigger_label=trigger_label[:255],
                trigger_kind=trigger_kind,
                schedule_window_start=window_start,
                schedule_window_end=window_end,
                catch_up_windows=max(1, int(catch_up_windows)),
                status=CrossSeedBatchStatus.RUNNING.value,
                phase=CrossSeedBatchPhase.SCAN.value,
                dry_run=bool(task["dry_run"]),
                downloader_ids=list(task["source_downloader_ids"] or []),
                target_sites=list(task["target_sites"] or []),
                stats={},
                skip_reasons={},
                idempotency_key=idempotency_key,
                started_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.commit()
            return row.id, False

    def list_runnable_batch_ids(
        self, *, limit: int = 2, stale_seconds: int = 600
    ) -> tuple[str, ...]:
        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        with self._session_factory() as session:
            rows = session.scalars(
                select(CrossSeedBatch.id)
                .where(
                    CrossSeedBatch.status == CrossSeedBatchStatus.RUNNING.value,
                    CrossSeedBatch.finished_at.is_(None),
                    or_(
                        CrossSeedBatch.claimed_at.is_(None),
                        CrossSeedBatch.claimed_at < cutoff,
                    ),
                )
                .order_by(CrossSeedBatch.started_at.asc())
                .limit(max(1, limit))
            ).all()
            return tuple(str(item) for item in rows)

    def claim_batch(self, batch_id: str, *, stale_seconds: int = 600) -> bool:
        cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_seconds))
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if (
                row is None
                or row.status != CrossSeedBatchStatus.RUNNING.value
                or row.finished_at is not None
            ):
                return False
            if row.claimed_at is not None and row.claimed_at >= cutoff:
                return False
            row.claimed_at = now
            row.updated_at = now
            session.commit()
            return True

    def release_batch(self, batch_id: str) -> None:
        """一次推进结束后释放认领，让下个 tick 立刻可以继续推同一批次。

        与运行记录的差别在于：批次会跨多个 tick，如果照运行那样「认领后等
        完成」，一次 7000 源的扫描会让它独占十几分钟，无法逐步推进。
        """

        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if row is None or row.status != CrossSeedBatchStatus.RUNNING.value:
                return
            row.claimed_at = None
            row.updated_at = utc_now()
            session.commit()

    async def advance_batch(self, batch_id: str) -> dict[str, Any] | None:
        """推进一步批次：扫描 → 派发 → 等执行 → 收尾。

        每次调用最多走三步（扫描一次、派发一片、检查收尾），保证一个 tick 里
        既能把小批次一次跑完，又不会被大批次拖住。
        """

        for _ in range(3):
            row = self._batch_row(batch_id)
            if row is None:
                return None
            if row["status"] != CrossSeedBatchStatus.RUNNING.value:
                return self.get_batch(batch_id)
            task = self._task_for_batch(row)
            if task is None and row["phase"] != CrossSeedBatchPhase.DONE.value:
                self._fail_batch(batch_id, "CROSS_SEED_TASK_NOT_FOUND", "计划任务已被删除")
                return self.get_batch(batch_id)
            if row["phase"] == CrossSeedBatchPhase.SCAN.value:
                if not await self._batch_scan(row, task):
                    return None
                continue
            if row["phase"] == CrossSeedBatchPhase.DISPATCH.value:
                progressed = self._batch_dispatch(row, task)
                if not progressed:
                    break
                continue
            if row["phase"] == CrossSeedBatchPhase.EXECUTE.value:
                if self._pending_item_count(batch_id) > 0 and self._budget_left(row, task) > 0:
                    self._set_phase(batch_id, CrossSeedBatchPhase.DISPATCH)
                    continue
                if self._open_run_count(batch_id) > 0:
                    break
                self._finalize_batch(batch_id)
                return self.get_batch(batch_id)
            break
        return self.get_batch(batch_id)

    def _batch_row(self, batch_id: str) -> dict[str, Any] | None:
        with self._session_factory() as session:
            row = session.get(CrossSeedBatch, batch_id)
            return _batch_view(row) if row is not None else None

    def _task_for_batch(self, batch: dict[str, Any]) -> dict[str, Any] | None:
        task_id = batch.get("task_id")
        if not task_id:
            return None
        with self._session_factory() as session:
            row = session.get(CrossSeedTask, str(task_id))
            return _task_view(row) if row is not None else None

    async def _batch_scan(self, batch: dict[str, Any], task: dict[str, Any] | None) -> bool:
        batch_id = str(batch["id"])
        scanner = self._scanner
        if scanner is None:
            self._fail_batch(batch_id, "CROSS_SEED_SCAN_UNAVAILABLE", "未配置下载器服务")
            return False
        if task is None:
            self._fail_batch(batch_id, "CROSS_SEED_TASK_NOT_FOUND", "计划任务已被删除")
            return False
        downloader_ids = list(task.get("source_downloader_ids") or [])
        if not downloader_ids:
            self._fail_batch(batch_id, "CROSS_SEED_SCOPE_EMPTY", "任务没有选择要扫描的下载器")
            return False
        try:
            source_filter = _filter_from_payload(task.get("source_filters") or {})
        except ApplicationError as exc:
            self._fail_batch(batch_id, exc.code, exc.detail)
            return False
        try:
            outcome = await scanner.scan_with_stats(
                downloader_ids=downloader_ids,
                source_filter=source_filter,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 扫描失败要收敛批次
            logger.exception("辅种批次扫描失败 batch_id=%s", batch_id)
            self._fail_batch(batch_id, "CROSS_SEED_SCAN_FAILED", f"{type(exc).__name__}: {exc}")
            return False

        self._store_sources(
            outcome.items,
            scope_downloader_ids=list(outcome.downloader_ids) or downloader_ids,
            # 带过滤条件的扫描结果是子集，不能据此做差集删除。
            prune=source_filter.is_empty,
        )
        self._materialize_batch_items(batch_id, outcome, task)
        done = self._finalize_if_empty(batch_id, outcome.filtered)
        if done:
            return True
        self._set_phase(batch_id, CrossSeedBatchPhase.DISPATCH)
        return True

    def _last_completed_batch_at(self, task_id: str, *, exclude: str) -> datetime | None:
        with self._session_factory() as session:
            value = session.scalar(
                select(func.max(CrossSeedBatch.finished_at)).where(
                    CrossSeedBatch.task_id == task_id,
                    CrossSeedBatch.id != exclude,
                    CrossSeedBatch.status == CrossSeedBatchStatus.COMPLETED.value,
                    # 试运行不产生任何真实动作，不能推进「只跑新增」的基线，
                    # 否则用户试运行一次再关掉试运行，第一批正式执行会空转。
                    CrossSeedBatch.dry_run.is_(False),
                )
            )
            return value

    def _materialize_batch_items(
        self,
        batch_id: str,
        outcome: ScanOutcome,
        task: dict[str, Any],
    ) -> None:
        """把扫描命中的源落成批次明细，并在扫描阶段就判掉「不是新增」的源。"""

        keys = [str(item["source_key"]) for item in outcome.items if item.get("source_key")]
        first_seen: dict[str, datetime] = {}
        deferred: set[str] = set()
        with self._session_factory() as session:
            if keys:
                for source_row in session.scalars(
                    select(CrossSeedSource).where(CrossSeedSource.source_key.in_(keys))
                ).all():
                    first_seen[source_row.source_key] = source_row.first_seen_at
                    if source_row.deferred_at is not None:
                        deferred.add(source_row.source_key)
        # 首次批次必须全量：没有「上次成功批次」就没有增量基线。
        last_success = (
            self._last_completed_batch_at(str(task["id"]), exclude=batch_id)
            if task.get("only_new_since_last_run")
            else None
        )

        now = utc_now()
        not_new = 0
        rows: list[CrossSeedBatchItem] = []
        for item in outcome.items:
            key = str(item.get("source_key") or "")
            if not key:
                continue
            state = CrossSeedBatchItemState.PENDING.value
            reason = CrossSeedBatchItemReason.NONE.value
            detail: str | None = None
            seen_at = first_seen.get(key)
            # 上次因名称召回预算被拒、还没真正评估过的源，不受「只跑新增」限制。
            if (
                last_success is not None
                and seen_at is not None
                and seen_at <= last_success
                and key not in deferred
            ):
                state = CrossSeedBatchItemState.SKIPPED.value
                reason = CrossSeedBatchItemReason.NOT_NEW.value
                detail = "上次成功批次之前已入库"
                not_new += 1
            rows.append(
                CrossSeedBatchItem(
                    batch_id=batch_id,
                    source_key=key,
                    source_name=str(item.get("name") or "")[:4096],
                    size_bytes=int(item.get("size_bytes") or 0),
                    state=state,
                    skip_reason=reason,
                    skip_detail=detail,
                    created_at=now,
                    updated_at=now,
                )
            )
        fresh_skip = {str(reason): int(count) for reason, count in outcome.filtered.items()}
        if not_new:
            fresh_skip[CrossSeedBatchItemReason.NOT_NEW.value] = not_new
        with self._session_factory() as session:
            begin_immediate_write(session)
            # 扫描阶段若因进程中断被重试，整批重写（先删后批量插）比逐条 merge
            # 幂等且快得多：几千个源只是一次 DELETE + 一次 executemany。
            session.execute(
                delete(CrossSeedBatchItem).where(CrossSeedBatchItem.batch_id == batch_id)
            )
            session.add_all(rows)
            batch = session.get(CrossSeedBatch, batch_id)
            if batch is not None:
                batch.stats = {
                    **(batch.stats or {}),
                    "considered": outcome.considered,
                    "matched": outcome.matched,
                    "sources": outcome.total,
                    "not_new": not_new,
                }
                batch.skip_reasons = fresh_skip
                batch.updated_at = now
            session.commit()

    def _finalize_if_empty(self, batch_id: str, filtered: dict[str, int]) -> bool:
        pending = self._pending_item_count(batch_id)
        if pending > 0:
            return False
        with self._session_factory() as session:
            total = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedBatchItem)
                    .where(CrossSeedBatchItem.batch_id == batch_id)
                )
                or 0
            )
        if total > 0:
            # 全部被 NOT_NEW / 过滤器挡掉：批次正常结束，结果为 SKIPPED。
            self._finalize_batch(batch_id)
            return True
        detail = "过滤后没有可辅种的源种子"
        if filtered:
            detail = f"{detail}（{', '.join(f'{k}:{v}' for k, v in filtered.items())}）"
        self._finish_batch_skipped(batch_id, detail)
        return True

    def _finish_batch_skipped(self, batch_id: str, detail: str) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if row is None:
                return
            row.status = CrossSeedBatchStatus.COMPLETED.value
            row.phase = CrossSeedBatchPhase.DONE.value
            row.result = CrossSeedRunResult.SKIPPED.value
            row.error_detail = detail
            row.claimed_at = None
            row.finished_at = now
            row.updated_at = now
            session.commit()
        self._sync_task_result(batch_id)

    def _batch_dispatch(self, batch: dict[str, Any], task: dict[str, Any] | None) -> bool:
        """按预算派发一片源，返回是否还有下一步可推。"""

        batch_id = str(batch["id"])
        if task is None:
            self._fail_batch(batch_id, "CROSS_SEED_TASK_NOT_FOUND", "计划任务已被删除")
            return False
        max_sources = int(task.get("max_sources_per_run") or 0)
        max_adds = max(1, int(task.get("max_adds_per_run") or 1))
        max_name = max(0, int(task.get("max_name_search_per_run") or 0))
        sites = [str(item) for item in (task.get("target_sites") or [])]

        with self._session_factory() as session:
            pending = list(
                session.scalars(
                    select(CrossSeedBatchItem)
                    .where(
                        CrossSeedBatchItem.batch_id == batch_id,
                        CrossSeedBatchItem.state == CrossSeedBatchItemState.PENDING.value,
                    )
                    .order_by(CrossSeedBatchItem.source_key.asc())
                    .limit(self._dispatch_limit)
                ).all()
            )
            dispatched_total = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedBatchItem)
                    .where(
                        CrossSeedBatchItem.batch_id == batch_id,
                        CrossSeedBatchItem.state.in_(
                            (
                                CrossSeedBatchItemState.DISPATCHED.value,
                                CrossSeedBatchItemState.DONE.value,
                            )
                        ),
                    )
                )
                or 0
            )
            added_total = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedRun)
                    .where(
                        CrossSeedRun.batch_id == batch_id,
                        CrossSeedRun.result == CrossSeedRunResult.SUCCESS.value,
                    )
                )
                or 0
            )
            name_used = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedRun)
                    .where(
                        CrossSeedRun.batch_id == batch_id,
                        CrossSeedRun.allow_name_search.is_(True),
                    )
                )
                or 0
            )
            # 已派发但还没收尾的源也要占 ADD 名额：否则同一 tick 内连派两片，
            # 预算要等执行完才生效，一次就会超发一倍。
            inflight = (
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedBatchItem)
                    .where(
                        CrossSeedBatchItem.batch_id == batch_id,
                        CrossSeedBatchItem.state == CrossSeedBatchItemState.DISPATCHED.value,
                    )
                )
                or 0
            )

        if not pending:
            self._set_phase(batch_id, CrossSeedBatchPhase.EXECUTE)
            return True
        remaining_sources = max_sources - dispatched_total if max_sources > 0 else len(pending)
        remaining_adds = max_adds - added_total - inflight
        if remaining_adds <= 0:
            self._skip_pending(
                batch_id,
                CrossSeedBatchItemReason.ADD_BUDGET,
                "本轮 ADD 预算已用尽",
                defer=True,
            )
            self._set_phase(batch_id, CrossSeedBatchPhase.EXECUTE)
            return True
        if remaining_sources <= 0:
            self._skip_pending(
                batch_id,
                CrossSeedBatchItemReason.SOURCE_BUDGET,
                "本轮源处理上限已用尽",
                defer=True,
            )
            self._set_phase(batch_id, CrossSeedBatchPhase.EXECUTE)
            return True

        slice_size = max(1, min(len(pending), remaining_sources, remaining_adds))
        dispatched = 0
        cleared_deferrals: list[str] = []
        for item in pending[:slice_size]:
            source = self._source_by_key(item.source_key)
            if source is None:
                self._mark_item(
                    item,
                    CrossSeedBatchItemState.SKIPPED,
                    CrossSeedBatchItemReason.SOURCE_MISSING,
                    "源种子已不存在于扫描结果",
                )
                continue
            if bool(task.get("skip_seeded_sites")) and self._fully_seeded(item.source_key, sites):
                self._mark_item(
                    item,
                    CrossSeedBatchItemState.SKIPPED,
                    CrossSeedBatchItemReason.ALREADY_SEEDED,
                    "目标站点均已辅种",
                )
                continue
            allow_name = name_used < max_name
            if allow_name:
                name_used += 1
                cleared_deferrals.append(item.source_key)
            run_id, _, _ = self._persist_run(
                plan=None,
                task=task,
                source=source,
                dry_run=bool(task.get("dry_run")),
                task_id=str(task["id"]),
                batch_id=batch_id,
                trigger_label=str(batch.get("trigger_label") or task["name"]),
                idempotency_key=f"run:{batch_id}:{item.source_key}",
                needs_plan=True,
                trigger_kind=str(batch.get("trigger_kind") or CrossSeedRunTrigger.SCHEDULE.value),
                allow_name_search=allow_name,
            )
            self._mark_item(
                item,
                CrossSeedBatchItemState.DISPATCHED,
                CrossSeedBatchItemReason.NONE,
                None,
                run_id=run_id,
            )
            dispatched += 1
        if cleared_deferrals:
            self._clear_deferrals(cleared_deferrals)
        if dispatched == 0 and self._pending_item_count(batch_id) == 0:
            self._set_phase(batch_id, CrossSeedBatchPhase.EXECUTE)
            return True
        return True

    def _clear_deferrals(self, source_keys: list[str]) -> None:
        """给了名称召回机会就清掉补跑标记：这次无论结果如何都已真正评估过。"""

        if not source_keys:
            return
        with self._session_factory() as session:
            begin_immediate_write(session)
            session.execute(
                update(CrossSeedSource)
                .where(
                    CrossSeedSource.source_key.in_(source_keys),
                    CrossSeedSource.deferred_at.is_not(None),
                )
                .values(deferred_at=None, updated_at=utc_now())
            )
            session.commit()

    def _mark_deferred_if_unresolved(
        self,
        run_id: str,
        source_key: str,
        *,
        allow_name_search: bool,
        task: dict[str, Any] | None,
    ) -> None:
        """把「这次没真正评估掉」的源登记为下一批补跑。

        两类：
        - 名称召回被批次预算拒掉且无候选。预算本来就是 0 的任务不登记，否则每批
          都会把这些源按「仅索引」重派一遍，白白占派发名额；
        - 运行因站点不可用失败（取种超时、索引命中失效/已删种等）。这是环境问题
          不是源本身的问题，下一批应当重试，而不是被「只跑新增」永久跳过。
        """

        budget = int((task or {}).get("max_name_search_per_run") or 0)
        denied_name = (not allow_name_search) and budget > 0
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            row = session.get(CrossSeedSource, source_key)
            if run is None or row is None:
                return
            no_candidate_denied = (
                denied_name
                and run.result == CrossSeedRunResult.SKIPPED.value
                and run.error_code == "CROSS_SEED_NO_CANDIDATE"
            )
            site_unavailable = (
                run.result == CrossSeedRunResult.FAILED.value
                and run.error_code == "CROSS_SEED_SITE_UNAVAILABLE"
            )
            if row.deferred_at is None and (no_candidate_denied or site_unavailable):
                row.deferred_at = now
                session.commit()

    def _fully_seeded(self, source_key: str, sites: list[str]) -> bool:
        """该源在每个目标站点都已辅种成功（ADDED/EXISTS）时返回 True。"""

        if not sites:
            return False
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(CrossSeedSourceState).where(
                        CrossSeedSourceState.source_key == source_key,
                        CrossSeedSourceState.target_site_key.in_(sites),
                    )
                ).all()
            )
        if not rows:
            return False
        covered = {
            row.target_site_key
            for row in rows
            if row.status
            in (
                CrossSeedSourceStateStatus.ADDED.value,
                CrossSeedSourceStateStatus.EXISTS.value,
            )
        }
        return set(sites) <= covered

    def _mark_item(
        self,
        item: CrossSeedBatchItem,
        state: str,
        reason: str,
        detail: str | None,
        *,
        run_id: str | None = None,
    ) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatchItem, (item.batch_id, item.source_key))
            if row is None:
                return
            row.state = state
            row.skip_reason = reason
            row.skip_detail = detail
            if run_id is not None:
                row.run_id = run_id
            row.updated_at = now
            session.commit()

    def _skip_pending(
        self,
        batch_id: str,
        reason: str,
        detail: str,
        *,
        defer: bool = False,
    ) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            rows = list(
                session.scalars(
                    select(CrossSeedBatchItem).where(
                        CrossSeedBatchItem.batch_id == batch_id,
                        CrossSeedBatchItem.state == CrossSeedBatchItemState.PENDING.value,
                    )
                ).all()
            )
            if not rows:
                return
            for row in rows:
                row.state = CrossSeedBatchItemState.SKIPPED.value
                row.skip_reason = reason
                row.skip_detail = detail
                row.updated_at = now
            if defer:
                # 因预算没轮到的源并没有被评估过：不登记补跑的话，下一批算
                # NOT_NEW 时会把它们当「上次成功前已入库」永久跳过，只跑新增
                # 模式下大库第一批之后就不会再处理剩下的源了。
                session.execute(
                    update(CrossSeedSource)
                    .where(
                        CrossSeedSource.source_key.in_([row.source_key for row in rows]),
                        CrossSeedSource.deferred_at.is_(None),
                    )
                    .values(deferred_at=now, updated_at=now)
                )
            batch = session.get(CrossSeedBatch, batch_id)
            if batch is not None:
                since = dict(batch.skip_reasons or {})
                since[reason] = since.get(reason, 0) + len(rows)
                batch.skip_reasons = since
                batch.updated_at = now
            session.commit()

    def _pending_item_count(self, batch_id: str) -> int:
        with self._session_factory() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedBatchItem)
                    .where(
                        CrossSeedBatchItem.batch_id == batch_id,
                        CrossSeedBatchItem.state == CrossSeedBatchItemState.PENDING.value,
                    )
                )
                or 0
            )

    def _open_run_count(self, batch_id: str) -> int:
        with self._session_factory() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedRun)
                    .where(
                        CrossSeedRun.batch_id == batch_id,
                        CrossSeedRun.status == CrossSeedRunStatus.RUNNING.value,
                        CrossSeedRun.finished_at.is_(None),
                    )
                )
                or 0
            )

    def _budget_left(self, batch: dict[str, Any], task: dict[str, Any] | None) -> int:
        if task is None:
            return 0
        max_adds = max(1, int(task.get("max_adds_per_run") or 1))
        max_sources = int(task.get("max_sources_per_run") or 0)
        with self._session_factory() as session:
            added = int(
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedRun)
                    .where(
                        CrossSeedRun.batch_id == batch["id"],
                        CrossSeedRun.result == CrossSeedRunResult.SUCCESS.value,
                    )
                )
                or 0
            )
        if max_adds - added <= 0:
            return 0
        if max_sources <= 0:
            return 1
        return max_sources

    def _set_phase(self, batch_id: str, phase: str) -> None:
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if row is None or row.status != CrossSeedBatchStatus.RUNNING.value:
                return
            row.phase = phase
            row.updated_at = utc_now()
            session.commit()

    def _finalize_batch(self, batch_id: str) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if row is None:
                return
            run_rows = list(
                session.scalars(select(CrossSeedRun).where(CrossSeedRun.batch_id == batch_id)).all()
            )
            item_rows = list(
                session.scalars(
                    select(CrossSeedBatchItem).where(CrossSeedBatchItem.batch_id == batch_id)
                ).all()
            )
            added = sum(1 for item in run_rows if item.result == CrossSeedRunResult.SUCCESS.value)
            existed = sum(1 for item in run_rows if item.result == CrossSeedRunResult.EXISTS.value)
            failed = sum(1 for item in run_rows if item.result == CrossSeedRunResult.FAILED.value)
            dry = sum(1 for item in run_rows if item.result == CrossSeedRunResult.DRY_RUN.value)
            stats = dict(row.stats or {})
            stats.update(
                {
                    "runs": len(run_rows),
                    "added": added,
                    "existed": existed,
                    "failed": failed,
                    "dry_run": dry,
                    "dispatched": sum(
                        1
                        for item in item_rows
                        if item.state
                        in (
                            CrossSeedBatchItemState.DISPATCHED.value,
                            CrossSeedBatchItemState.DONE.value,
                        )
                    ),
                    "skipped": sum(
                        1
                        for item in item_rows
                        if item.state == CrossSeedBatchItemState.SKIPPED.value
                    ),
                }
            )
            if row.dry_run:
                result = CrossSeedRunResult.DRY_RUN.value
            elif added > 0:
                result = CrossSeedRunResult.SUCCESS.value
            elif existed > 0:
                result = CrossSeedRunResult.EXISTS.value
            elif failed > 0:
                result = CrossSeedRunResult.FAILED.value
            else:
                result = CrossSeedRunResult.SKIPPED.value
            # 跳过原因以明细为准重算：派发阶段逐条判掉的 ALREADY_SEEDED /
            # SOURCE_MISSING 没有走批量记账，靠增量累加会漏。
            reasons = dict(row.skip_reasons or {})
            for reason in (
                CrossSeedBatchItemReason.ALREADY_SEEDED.value,
                CrossSeedBatchItemReason.NOT_NEW.value,
                CrossSeedBatchItemReason.ADD_BUDGET.value,
                CrossSeedBatchItemReason.SOURCE_BUDGET.value,
                CrossSeedBatchItemReason.SOURCE_MISSING.value,
            ):
                count = sum(
                    1
                    for item in item_rows
                    if item.state == CrossSeedBatchItemState.SKIPPED.value
                    and item.skip_reason == reason
                )
                if count:
                    reasons[reason] = count
                else:
                    reasons.pop(reason, None)
            stats["skipped"] = sum(
                1 for item in item_rows if item.state == CrossSeedBatchItemState.SKIPPED.value
            )
            row.skip_reasons = reasons
            row.stats = stats
            row.result = result
            row.status = CrossSeedBatchStatus.COMPLETED.value
            row.phase = CrossSeedBatchPhase.DONE.value
            row.claimed_at = None
            row.finished_at = now
            row.updated_at = now
            session.commit()
        self._sync_task_result(batch_id)

    def _fail_batch(self, batch_id: str, code: str, detail: str) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(CrossSeedBatch, batch_id)
            if row is None:
                return
            row.status = CrossSeedBatchStatus.FAILED.value
            row.phase = CrossSeedBatchPhase.DONE.value
            row.result = CrossSeedRunResult.FAILED.value
            row.error_code = code
            row.error_detail = detail
            row.claimed_at = None
            row.finished_at = now
            row.updated_at = now
            session.commit()
        self._sync_task_result(batch_id)

    def _sync_task_result(self, batch_id: str) -> None:
        """把批次结果回写到任务的 ``last_result``。

        列表里的「最近结果」列与结果筛选都读这个字段；不回写的话列永远是
        「—」、筛选永远为空。只改结果字段，不动 ``version`` —— 否则一次后台
        执行就会让用户正在编辑的 `If-Match` 失效。
        """

        notify_name: str | None = None
        notify_result: str | None = None
        with self._session_factory() as session:
            begin_immediate_write(session)
            batch = session.get(CrossSeedBatch, batch_id)
            if batch is None or not batch.task_id:
                return
            task = session.get(CrossSeedTask, batch.task_id)
            if task is None:
                return
            task.last_result = batch.result
            # 成功/已存在/失败才通知；「跳过」「试运行」属于无实质动作，不打扰用户。
            if (
                task.notify
                and not batch.dry_run
                and batch.result
                in (
                    CrossSeedRunResult.SUCCESS.value,
                    CrossSeedRunResult.EXISTS.value,
                    CrossSeedRunResult.FAILED.value,
                )
            ):
                notify_name = task.name
                notify_result = batch.result
            session.commit()
        self._prune_batch_items(batch_id)
        if notify_name is not None and notify_result is not None:
            self._notify_batch_result(notify_name, notify_result)

    def _notify_batch_result(self, task_name: str, result: str) -> None:
        """把批次结果投进通知外发队列；通知失败不能影响批次收尾。"""

        if self._notifications is None:
            return
        try:
            self._notifications.record_product_event(
                NotificationEventType.CROSS_SEED_BATCH_RESULT,
                subject_id=task_name,
                detail=None,
            )
        except Exception:  # noqa: BLE001 - 通知是可选旁路
            logger.warning("辅种批次通知投递失败 task=%s result=%s", task_name, result)

    def _prune_batch_items(self, batch_id: str) -> None:
        """每个任务只保留最近 N 个批次的明细，避免跨站辅种自己的元数据先撑爆库。"""

        with self._session_factory() as session:
            begin_immediate_write(session)
            batch = session.get(CrossSeedBatch, batch_id)
            if batch is None:
                return
            stale_ids: set[str] = set()
            if batch.task_id:
                stale_ids.update(
                    session.scalars(
                        select(CrossSeedBatch.id)
                        .where(CrossSeedBatch.task_id == batch.task_id)
                        .order_by(CrossSeedBatch.started_at.desc())
                        .offset(_BATCH_ITEM_RETENTION)
                    ).all()
                )
            # 删除任务后批次 task_id 置空，仍要按全局最新 N 个清理它们的明细，
            # 否则这些「孤儿批次」的明细永远留着。
            stale_ids.update(
                session.scalars(
                    select(CrossSeedBatch.id)
                    .where(CrossSeedBatch.task_id.is_(None))
                    .order_by(CrossSeedBatch.started_at.desc())
                    .offset(_BATCH_ITEM_RETENTION)
                ).all()
            )
            if stale_ids:
                session.execute(
                    delete(CrossSeedBatchItem).where(
                        CrossSeedBatchItem.batch_id.in_(sorted(stale_ids))
                    )
                )
            session.commit()

    # ------------------------------------------------------------------
    # 批次查询
    # ------------------------------------------------------------------

    def list_batches(
        self,
        *,
        task_id: str | None = None,
        result: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 200))
        query = select(CrossSeedBatch)
        if task_id:
            query = query.where(CrossSeedBatch.task_id == task_id)
        if result:
            query = query.where(CrossSeedBatch.result == result)
        with self._session_factory() as session:
            total = int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)
            rows = list(
                session.scalars(
                    query.order_by(CrossSeedBatch.started_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                ).all()
            )
        return {
            "items": [_batch_view(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def get_batch(self, batch_id: str, *, item_limit: int = 200) -> dict[str, Any]:
        with self._session_factory() as session:
            row = session.get(CrossSeedBatch, batch_id)
            if row is None:
                raise _batch_not_found()
            items = list(
                session.scalars(
                    select(CrossSeedBatchItem)
                    .where(CrossSeedBatchItem.batch_id == batch_id)
                    .order_by(
                        CrossSeedBatchItem.state.asc(),
                        CrossSeedBatchItem.size_bytes.desc(),
                    )
                    .limit(max(1, item_limit))
                ).all()
            )
            runs = list(
                session.scalars(
                    select(CrossSeedRun)
                    .where(CrossSeedRun.batch_id == batch_id)
                    .order_by(CrossSeedRun.started_at.asc())
                    .limit(500)
                ).all()
            )
            item_total = int(
                session.scalar(
                    select(func.count())
                    .select_from(CrossSeedBatchItem)
                    .where(CrossSeedBatchItem.batch_id == batch_id)
                )
                or 0
            )
            detail = _batch_view(row)
        detail["items"] = [_batch_item_view(item) for item in items]
        detail["item_total"] = item_total
        detail["runs"] = [_run_view(run) for run in runs]
        return detail

    # ------------------------------------------------------------------
    # 试算
    # ------------------------------------------------------------------

    async def scope_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        """按任务的作用域试算：只统计与取样，不写库、不碰下载器。

        采样用的扫描显式把导出预算设为 0：过滤只依赖下载器列表字段，导出
        ``.torrent`` 对「哪些种子会被选中」没有影响，省掉就能在十秒内回答。
        """

        scanner = self._scanner
        if scanner is None:
            raise _invalid("未配置下载器服务，无法试算")
        downloader_ids = _downloader_ids(payload.get("source_downloader_ids"))
        self._validate_scope(downloader_ids=downloader_ids, target_sites=None)
        source_filter = _filter_from_payload(payload.get("source_filters") or {})
        outcome = await scanner.scan_with_stats(
            downloader_ids=downloader_ids,
            source_filter=source_filter,
            max_export=0,
        )
        samples = [
            {
                "source_key": item["source_key"],
                "name": item["name"],
                "site_key": item.get("site_key"),
                "downloader_name": item.get("downloader_name"),
                "save_path": item["save_path"],
                "size_bytes": int(item["size_bytes"]),
                "member_count": int(item["member_count"]),
            }
            for item in outcome.items[:20]
        ]
        return {
            "downloader_ids": list(outcome.downloader_ids),
            "considered": outcome.considered,
            "matched": outcome.matched,
            "sources": outcome.total,
            "filtered": dict(outcome.filtered),
            "samples": samples,
            "scanned_at": utc_now(),
        }

    # ------------------------------------------------------------------
    # 运行记录
    # ------------------------------------------------------------------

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
        batch_id: str | None = None,
        allow_name_search: bool = True,
    ) -> tuple[str, list[dict[str, Any]], bool]:
        now = utc_now()
        # 需要先生成计划的运行（批次派发的子运行）现在只有任务配置，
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
            batch_id=batch_id,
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
            allow_name_search=allow_name_search,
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
        batch_id: str | None = None,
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
        if batch_id:
            query = query.where(CrossSeedRun.batch_id == batch_id)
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
            trigger_kind=CrossSeedRunTrigger.RETRY.value,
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

    # ------------------------------------------------------------------
    # 手动单种子辅种
    # ------------------------------------------------------------------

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
    # 后台执行队列：CrossSeedDriver 认领并推进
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
            prepared = await self._prepare_plan(
                run_id,
                task,
                context["source_key"],
                allow_name_search=context["allow_name_search"],
            )
            if prepared != "READY":
                self._settle_batch_item(run_id)
                return None if prepared is None else {"run_id": run_id, "result": prepared}
            context = self._load_run_context(run_id)
            if context is None:
                return None
        source = self._source_by_key(context["source_key"])
        if source is None or not source.get("downloader_id") or not source.get("save_path"):
            self._settle_batch_item(run_id)
            return self._abort_run(run_id, "CROSS_SEED_SOURCE_MISSING", "源种子已不存在于下载器")
        try:
            result = await execution.execute_candidates(
                run_id=run_id, source=source, candidates=context["candidates"]
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # 执行链抛异常时必须把运行收敛成 FAILED：批次在等它收尾，留一条
            # 永远 RUNNING 的记录会让整个批次卡死（重试入口仍然保留）。
            logger.exception("跨站辅种执行失败 run_id=%s", run_id)
            self._settle_batch_item(run_id)
            return self._abort_run(
                run_id, "CROSS_SEED_EXECUTION_FAILED", f"{type(exc).__name__}: {exc}"
            )
        self._record_source_states(run_id, context["source_key"], source)
        self._mark_deferred_if_unresolved(
            run_id,
            context["source_key"],
            allow_name_search=bool(context["allow_name_search"]),
            task=task,
        )
        self._settle_batch_item(run_id)
        return result

    def _settle_batch_item(self, run_id: str) -> None:
        """子运行收尾后把批次明细标记为 DONE，否则批次永远等不到派发完成。"""

        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            run = session.get(CrossSeedRun, run_id)
            if run is None or not run.batch_id:
                return
            item = session.get(CrossSeedBatchItem, (run.batch_id, run.source_key))
            if item is not None and item.state == CrossSeedBatchItemState.DISPATCHED.value:
                item.state = CrossSeedBatchItemState.DONE.value
                item.updated_at = now
                session.commit()

    def _record_source_states(
        self,
        run_id: str,
        source_key: str,
        source: dict[str, Any],
    ) -> None:
        """把本次运行的候选终态写进「源 × 站点」账本。

        下一批派发时据此跳过已辅种成功的组合；用户新增站点后，该源在新站点
        上没有记录，会自动重新进入候选。
        """

        _ = source
        now = utc_now()
        with self._session_factory() as session:
            run = session.get(CrossSeedRun, run_id)
            if run is None or run.result == CrossSeedRunResult.DRY_RUN.value:
                return
            rows = list(
                session.scalars(
                    select(CrossSeedCandidate).where(CrossSeedCandidate.run_id == run_id)
                ).all()
            )
            begin_immediate_write(session)
            for candidate in rows:
                status: str | None = None
                if candidate.status == CrossSeedCandidateStatus.ADDED.value:
                    status = CrossSeedSourceStateStatus.ADDED.value
                elif candidate.status == CrossSeedCandidateStatus.SKIPPED.value:
                    status = CrossSeedSourceStateStatus.EXISTS.value
                elif candidate.status == CrossSeedCandidateStatus.FAILED.value:
                    status = CrossSeedSourceStateStatus.FAILED.value
                if status is None:
                    continue
                row = session.get(CrossSeedSourceState, (source_key, candidate.site_key))
                if row is None:
                    row = CrossSeedSourceState(
                        source_key=source_key,
                        target_site_key=candidate.site_key,
                        status=status,
                        attempts=1,
                        first_added_at=(
                            now if status == CrossSeedSourceStateStatus.ADDED.value else None
                        ),
                        last_attempt_at=now,
                        last_error_code=None,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(row)
                else:
                    row.status = status
                    row.attempts += 1
                    row.last_attempt_at = now
                    row.updated_at = now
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
                "allow_name_search": bool(row.allow_name_search),
                "task": _task_view(task_row) if task_row is not None else None,
                "candidates": candidates,
            }

    async def _prepare_plan(
        self,
        run_id: str,
        task: dict[str, Any] | None,
        source_key: str,
        *,
        allow_name_search: bool = True,
    ) -> str | None:
        if task is None:
            self._abort_run(run_id, "CROSS_SEED_TASK_NOT_FOUND", "计划任务已被删除")
            return None
        matching = self._matching
        if matching is None:
            self._abort_run(run_id, "CROSS_SEED_SITE_UNAVAILABLE", "站点服务不可用")
            return None
        source = self._source_by_key(source_key)
        if source is None:
            self._abort_run(run_id, "CROSS_SEED_SOURCE_MISSING", "源种子已不在扫描结果中")
            return None
        try:
            plan = await matching.build_preview(
                source,
                list(task["target_sites"]),
                strategy=str(task["recall_strategy"] or "AUTO"),
                dry_run=bool(task["dry_run"]),
                allow_name_search=allow_name_search,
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
        return {
            "run_id": run_id,
            "accepted": True,
            "status": CrossSeedRunStatus.COMPLETED.value,
            "result": CrossSeedRunResult.FAILED.value,
            "error_code": code,
            "detail": detail,
        }

    # ------------------------------------------------------------------
    # 设置与索引
    # ------------------------------------------------------------------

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


def _sorted_facets(counter: dict[str, int], *, limit: int = 100) -> list[dict[str, Any]]:
    ordered = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    return [{"value": value, "count": count} for value, count in ordered[:limit]]
