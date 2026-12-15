"""跨站辅种：召回策略、任务/执行状态与内容指纹规则。

本模块只放领域事实与纯函数，不访问数据库、站点或下载器。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256

from backend.app.domain.task_definition import next_cron_run


class CrossSeedRecallStrategy(StrEnum):
    AUTO = "AUTO"
    PIECES_FIRST = "PIECES_FIRST"
    NAME_ONLY = "NAME_ONLY"


class CrossSeedScheduleMode(StrEnum):
    MANUAL = "MANUAL"
    CRON = "CRON"
    INTERVAL = "INTERVAL"


class CrossSeedTaskStatus(StrEnum):
    ENABLED = "ENABLED"
    PAUSED = "PAUSED"


class CrossSeedRunStatus(StrEnum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class CrossSeedRunSource(StrEnum):
    MANUAL = "MANUAL"
    TASK = "TASK"


class CrossSeedRunTrigger(StrEnum):
    """一条运行是被什么触发的。

    和 ``CrossSeedRunSource`` 不同：后者区分「手动/计划」，这里再往下细分
    「计划」是准点触发还是停机后补跑，前端据此显示补跑徽标与窗口范围。
    """

    MANUAL = "MANUAL"
    SCHEDULE = "SCHEDULE"
    CATCH_UP = "CATCH_UP"
    RETRY = "RETRY"


class CrossSeedCatchUpMode(StrEnum):
    """停机跨过的调度窗口如何补跑。

    - ``NONE``：沿用历史行为，只补一条最近的运行；
    - ``SINGLE``：把漏掉的多个窗口合并成一条运行（默认，避免重复做全量召回）；
    - ``PER_WINDOW``：每个窗口各建一条运行，仅在「每个窗口都要有独立记录」时使用。
    """

    NONE = "NONE"
    SINGLE = "SINGLE"
    PER_WINDOW = "PER_WINDOW"


class CrossSeedRunResult(StrEnum):
    SUCCESS = "SUCCESS"
    EXISTS = "EXISTS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    DRY_RUN = "DRY_RUN"
    PENDING_RECONCILE = "PENDING_RECONCILE"


class CrossSeedCandidateStatus(StrEnum):
    PENDING = "PENDING"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    ADDED = "ADDED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class CrossSeedStrategyUsed(StrEnum):
    KNOWN_MAPPING = "KNOWN_MAPPING"
    PIECES_HASH = "PIECES_HASH"
    NAME = "NAME"


class CrossSeedBatchStatus(StrEnum):
    """一条作用域批次的生命周期。"""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class CrossSeedBatchPhase(StrEnum):
    """批次当前推进到哪一步，driver 每轮只推一步。

    ``SCAN`` 枚举范围内源种子 → ``DISPATCH`` 按预算逐片建子运行 →
    ``EXECUTE`` 等子运行收尾 → ``DONE`` 聚合结果。
    """

    SCAN = "SCAN"
    DISPATCH = "DISPATCH"
    EXECUTE = "EXECUTE"
    DONE = "DONE"


class CrossSeedBatchItemState(StrEnum):
    PENDING = "PENDING"
    DISPATCHED = "DISPATCHED"
    DONE = "DONE"
    SKIPPED = "SKIPPED"


class CrossSeedBatchItemReason(StrEnum):
    """一个源没有被派发时的原因，直接展示在批次详情里。"""

    NONE = "NONE"
    NO_FILTER_MATCH = "NO_FILTER_MATCH"
    ALREADY_SEEDED = "ALREADY_SEEDED"
    NOT_NEW = "NOT_NEW"
    NAME_BUDGET = "NAME_BUDGET"
    ADD_BUDGET = "ADD_BUDGET"
    SOURCE_BUDGET = "SOURCE_BUDGET"
    SOURCE_MISSING = "SOURCE_MISSING"


class CrossSeedSourceStateStatus(StrEnum):
    """某源在某站的辅种结果账本状态。"""

    ADDED = "ADDED"
    EXISTS = "EXISTS"
    FAILED = "FAILED"


# 首次批次必须全量：任务刚建时没有「新增」基线，若按增量跑会一个源都不处理。
# 之后每批只处理上次成功批次之后新出现的源（用户要求的「首次全量、后续增量」）。
DEFAULT_ONLY_NEW_SINCE_LAST_RUN = True
DEFAULT_MAX_ADDS_PER_RUN = 50
DEFAULT_MAX_NAME_SEARCH_PER_RUN = 20
# 单批最多处理多少个源（0 = 不限）。不设上限的任务在大库下会一次派发几千条
# 子运行，把 driver 的每轮预算全部吃掉；默认值取「一天一轮也能覆盖几千源」的量级。
DEFAULT_MAX_SOURCES_PER_RUN = 2000


_CRON_TOKEN = re.compile(r"^[0-9*,/?\-]+$")
_CRON_LIMITS: tuple[tuple[int, int], ...] = (
    (0, 59),
    (0, 23),
    (1, 31),
    (1, 12),
    (0, 7),
)


@dataclass(frozen=True, slots=True)
class ContentFingerprint:
    """从种子元信息得到的跨站内容指纹。

    ``pieces_hash`` 只用于快速预筛，最终仍须经过完整 Piece 验证。
    """

    torrent_hash: str
    pieces_hash: str | None
    v2_merkle_root: str | None
    piece_length: int
    total_size: int
    file_count: int
    file_signature: str

    @property
    def content_key(self) -> str:
        raw = "|".join(
            (
                self.pieces_hash or "",
                self.v2_merkle_root or "",
                str(self.total_size),
                self.file_signature,
            )
        )
        return sha256(raw.encode("utf-8")).hexdigest()


def normalize_hash(value: str | None) -> str:
    return str(value or "").strip().lower()


def normalize_site_key(value: str | None) -> str:
    return str(value or "").strip().lower()


def recall_order(strategy: CrossSeedRecallStrategy) -> tuple[CrossSeedStrategyUsed, ...]:
    """按策略返回召回层顺序；名称召回永远作为兜底。

    - ``AUTO``：先用人工确认过的映射，再比对内容指纹，最后按名称兜底；
    - ``PIECES_FIRST``：不复用历史映射，强制按内容指纹重新确认；
    - ``NAME_ONLY``：只做名称搜索，不取种、不算内容指纹。
    """

    if strategy is CrossSeedRecallStrategy.NAME_ONLY:
        return (CrossSeedStrategyUsed.NAME,)
    if strategy is CrossSeedRecallStrategy.PIECES_FIRST:
        return (
            CrossSeedStrategyUsed.PIECES_HASH,
            CrossSeedStrategyUsed.NAME,
        )
    return (
        CrossSeedStrategyUsed.KNOWN_MAPPING,
        CrossSeedStrategyUsed.PIECES_HASH,
        CrossSeedStrategyUsed.NAME,
    )


def normalize_cron(expression: str | None) -> str:
    return " ".join((expression or "").replace("?", "*").split())


def validate_cron(expression: str | None) -> tuple[bool, str]:
    text = normalize_cron(expression)
    if not text:
        return False, "执行周期为空"
    fields = text.split(" ")
    if len(fields) != 5:
        return False, "crontab 必须是 5 段：分 时 日 月 周"
    for field, (low, high) in zip(fields, _CRON_LIMITS, strict=True):
        if not _CRON_TOKEN.fullmatch(field):
            return False, f"非法字符：{field}"
        for number in re.findall(r"\d+", field):
            if not low <= int(number) <= high:
                return False, f"字段 {field} 超出范围 {low}-{high}"
    return True, text


def validate_schedule(
    mode: CrossSeedScheduleMode,
    *,
    cron_expression: str | None = None,
    interval_minutes: int | None = None,
) -> tuple[bool, str]:
    """校验计划任务的调度配置；MANUAL 不需要周期字段。"""

    if mode is CrossSeedScheduleMode.MANUAL:
        return True, ""
    if mode is CrossSeedScheduleMode.CRON:
        return validate_cron(cron_expression)
    if interval_minutes is None or interval_minutes < 5 or interval_minutes > 10080:
        return False, "固定间隔必须位于 5 到 10080 分钟之间"
    return True, ""


def next_schedule_at(
    mode: CrossSeedScheduleMode,
    *,
    after: datetime,
    timezone: str,
    cron_expression: str | None = None,
    interval_minutes: int | None = None,
) -> datetime | None:
    """返回下一次应触发的时间（UTC）；MANUAL 或配置无效时返回 ``None``。

    计划任务的 ``next_run_at`` 由这里计算：调度器只比较「现在 >= next_run_at」，
    因此触发时间点必须在写库时就固化下来，而不是每次 tick 重新推导 —— 否则
    一轮慢扫描就能把本该触发的窗口挤掉。
    """

    if after.tzinfo is None:
        raise ValueError("调度基准时间必须包含时区")
    if mode is CrossSeedScheduleMode.CRON:
        expression = normalize_cron(cron_expression)
        if not expression:
            return None
        try:
            return next_cron_run(expression, after, timezone=timezone)
        except ValueError:
            return None
    if mode is CrossSeedScheduleMode.INTERVAL and interval_minutes:
        return after + timedelta(minutes=max(1, int(interval_minutes)))
    return None


# 一次窗口扫描的硬上限：cron 写错（例如每分钟触发）时，停机一周会枚举出
# 上万个窗口。这里只负责「不要死循环」，真正的补跑上限由 max_windows 控制。
_MAX_WINDOW_SCAN = 512


@dataclass(frozen=True, slots=True)
class WindowScan:
    """一次「从锚点枚举到当前时刻」的窗口扫描结果。

    - ``windows``：需要补跑的窗口（已按回看时长过滤、且不超过补跑上限）；
    - ``dropped``：因为超出回看时长被跳过的窗口数，用于展示「漏了几天」；
    - ``truncated``：超出单次补跑上限、本次未入队的窗口数；
    - ``scanned_through``：已经枚举到的最晚窗口，调用方据此推进
      ``last_window_at``；``None`` 表示没有可推进的窗口（时钟回拨或枚举失败）。
    """

    windows: tuple[datetime, ...]
    dropped: int
    truncated: int
    scanned_through: datetime | None


def scan_schedule_windows(
    mode: CrossSeedScheduleMode,
    *,
    anchor: datetime,
    now: datetime,
    timezone: str,
    cron_expression: str | None = None,
    interval_minutes: int | None = None,
    max_windows: int = 6,
    lookback_minutes: int = 1440,
    include_anchor: bool = True,
) -> WindowScan:
    """枚举 ``anchor`` 到 ``now`` 之间所有应触发但没触发的窗口。

    锚点是「上一次已经消费到的窗口」，而不是「上一次运行的时间」：这样
    重启后重复计算会得到同一组窗口，配合窗口级唯一索引即可幂等。
    ``include_anchor=False`` 用于锚点本身已消费的场景，从它的下一个窗口
    开始枚举，避免已消费窗口占用 ``max_windows`` 名额。
    """

    if anchor.tzinfo is None or now.tzinfo is None:
        raise ValueError("窗口枚举时间必须包含时区")
    if anchor > now:
        # 时钟回拨或迁移脏数据：忽略未来锚点，交给排期重新起算
        return WindowScan(windows=(), dropped=0, truncated=0, scanned_through=None)

    horizon = now - timedelta(minutes=max(1, int(lookback_minutes)))
    limit = max(1, int(max_windows))
    windows: list[datetime] = []
    dropped = 0
    truncated = 0
    scanned_through: datetime | None = None
    cursor: datetime | None = anchor
    if not include_anchor:
        cursor = next_schedule_at(
            mode,
            after=anchor,
            timezone=timezone,
            cron_expression=cron_expression,
            interval_minutes=interval_minutes,
        )
        if cursor is None or cursor <= anchor:
            return WindowScan(windows=(), dropped=0, truncated=0, scanned_through=None)
    scanned = 0
    while cursor is not None and cursor <= now and scanned < _MAX_WINDOW_SCAN:
        scanned_through = cursor
        if cursor < horizon:
            dropped += 1
        elif len(windows) < limit:
            windows.append(cursor)
        else:
            # 达到单次补跑上限：`SINGLE` 会把它记成「已合并丢弃」，
            # `PER_WINDOW` 则保留在锚点之后，下个 tick 继续。
            truncated += 1
        scanned += 1
        following = next_schedule_at(
            mode,
            after=cursor,
            timezone=timezone,
            cron_expression=cron_expression,
            interval_minutes=interval_minutes,
        )
        if following is None or following <= cursor:
            break
        cursor = following
    return WindowScan(
        windows=tuple(windows),
        dropped=dropped,
        truncated=truncated,
        scanned_through=scanned_through,
    )
