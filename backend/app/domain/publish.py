"""发种（种子发布）领域模型：任务类型、状态机与稳定错误码。"""

from __future__ import annotations

from enum import StrEnum


class PublishTaskType(StrEnum):
    ONE_SEED_MULTI_SITE = "ONE_SEED_MULTI_SITE"
    LOCAL_MEDIA_MULTI_SITE = "LOCAL_MEDIA_MULTI_SITE"
    MULTI_SEED_ONE_SITE = "MULTI_SEED_ONE_SITE"


class PublishSourceKind(StrEnum):
    SEEDING_TORRENT = "SEEDING_TORRENT"
    PUBLISHED_SEED = "PUBLISHED_SEED"
    SITE_TORRENT = "SITE_TORRENT"
    LOCAL_MEDIA = "LOCAL_MEDIA"


class PublishSourceDataState(StrEnum):
    PENDING = "PENDING"
    ANALYZING = "ANALYZING"
    READY = "READY"
    LOCAL_MISSING = "LOCAL_MISSING"
    NEEDS_FIX = "NEEDS_FIX"
    FAILED = "FAILED"


class PublishTorrentBuildState(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    QUEUED = "QUEUED"
    BUILDING = "BUILDING"
    READY = "READY"
    PAUSED = "PAUSED"
    CANCELED = "CANCELED"
    FAILED = "FAILED"


class PublishItemStatus(StrEnum):
    ANALYZING = "ANALYZING"
    AI_REVISING = "AI_REVISING"
    PENDING_REVIEW = "PENDING_REVIEW"
    NEEDS_FIX = "NEEDS_FIX"
    APPROVED = "APPROVED"
    PUBLISHING = "PUBLISHING"
    SUBMITTED = "SUBMITTED"
    SEEDING = "SEEDING"
    NEEDS_MANUAL = "NEEDS_MANUAL"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class PublishTaskStatus(StrEnum):
    ANALYZING = "ANALYZING"
    PENDING_REVIEW = "PENDING_REVIEW"
    PUBLISHING = "PUBLISHING"
    NEEDS_MANUAL = "NEEDS_MANUAL"
    COMPLETED = "COMPLETED"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class PublishPrecheckKind(StrEnum):
    NO_TRANSFER = "NO_TRANSFER"
    DUPE = "DUPE"
    ORIGIN_RETURN = "ORIGIN_RETURN"
    ADMISSION = "ADMISSION"
    RULE = "RULE"


class PublishPrecheckStatus(StrEnum):
    PASS = "PASS"
    WARN = "WARN"
    BLOCK = "BLOCK"


class PublishQueueState(StrEnum):
    WAITING = "WAITING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class PublishAssetKind(StrEnum):
    SCREENSHOT = "SCREENSHOT"
    POSTER = "POSTER"
    MEDIAINFO = "MEDIAINFO"
    SOURCE_DESC = "SOURCE_DESC"


class PublishReviewDecision(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    CANCEL = "CANCEL"


class PublishAiStatus(StrEnum):
    APPLIED = "APPLIED"
    NO_CHANGES = "NO_CHANGES"
    FAILED = "FAILED"
    STALE = "STALE"
    DISABLED = "DISABLED"


# 已进入外部写阶段（或已发布成功）的条目 -> 任务锁定，不可再审核/改草稿。
LOCKED_ITEM_STATUSES = frozenset(
    {
        PublishItemStatus.APPROVED,
        PublishItemStatus.PUBLISHING,
        PublishItemStatus.SUBMITTED,
        PublishItemStatus.SEEDING,
        PublishItemStatus.NEEDS_MANUAL,
    }
)

SUCCESS_ITEM_STATUSES = frozenset({PublishItemStatus.SUBMITTED, PublishItemStatus.SEEDING})

TERMINAL_ITEM_STATUSES = frozenset(
    {
        PublishItemStatus.SEEDING,
        PublishItemStatus.SUBMITTED,
        PublishItemStatus.REJECTED,
        PublishItemStatus.FAILED,
        PublishItemStatus.CANCELED,
    }
)

# 允许的 item 状态迁移（API 层只暴露 review / retry / cancel / resolve 等受控动作）。
ALLOWED_ITEM_TRANSITIONS: dict[PublishItemStatus, frozenset[PublishItemStatus]] = {
    PublishItemStatus.ANALYZING: frozenset(
        {
            PublishItemStatus.AI_REVISING,
            PublishItemStatus.PENDING_REVIEW,
            PublishItemStatus.NEEDS_FIX,
            PublishItemStatus.FAILED,
            PublishItemStatus.CANCELED,
        }
    ),
    PublishItemStatus.AI_REVISING: frozenset(
        {PublishItemStatus.PENDING_REVIEW, PublishItemStatus.NEEDS_FIX, PublishItemStatus.FAILED}
    ),
    PublishItemStatus.PENDING_REVIEW: frozenset(
        {
            PublishItemStatus.APPROVED,
            PublishItemStatus.REJECTED,
            PublishItemStatus.NEEDS_FIX,
            PublishItemStatus.FAILED,
            PublishItemStatus.CANCELED,
        }
    ),
    PublishItemStatus.NEEDS_FIX: frozenset(
        {PublishItemStatus.PENDING_REVIEW, PublishItemStatus.FAILED, PublishItemStatus.CANCELED}
    ),
    PublishItemStatus.APPROVED: frozenset(
        {
            PublishItemStatus.PUBLISHING,
            PublishItemStatus.NEEDS_MANUAL,
            PublishItemStatus.FAILED,
            PublishItemStatus.CANCELED,
        }
    ),
    PublishItemStatus.PUBLISHING: frozenset(
        {
            PublishItemStatus.SUBMITTED,
            PublishItemStatus.FAILED,
            PublishItemStatus.NEEDS_MANUAL,
        }
    ),
    PublishItemStatus.SUBMITTED: frozenset(
        {
            PublishItemStatus.SEEDING,
            PublishItemStatus.NEEDS_MANUAL,
            PublishItemStatus.FAILED,
        }
    ),
    PublishItemStatus.SEEDING: frozenset(),
    PublishItemStatus.NEEDS_MANUAL: frozenset(
        {
            PublishItemStatus.PENDING_REVIEW,
            PublishItemStatus.APPROVED,
            PublishItemStatus.SEEDING,
            PublishItemStatus.FAILED,
        }
    ),
    PublishItemStatus.REJECTED: frozenset({PublishItemStatus.PENDING_REVIEW}),
    PublishItemStatus.FAILED: frozenset({PublishItemStatus.APPROVED, PublishItemStatus.CANCELED}),
    PublishItemStatus.CANCELED: frozenset(),
}


class PublishTransitionError(ValueError):
    def __init__(self, current: PublishItemStatus, target: PublishItemStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"条目不支持从 {current.value} 迁移到 {target.value}")


def ensure_item_transition(current: str, target: str) -> None:
    """按状态机校验迁移；未知状态直接拒绝。"""
    try:
        source = PublishItemStatus(current)
        destination = PublishItemStatus(target)
    except ValueError as exc:
        raise PublishTransitionError(PublishItemStatus.FAILED, PublishItemStatus.FAILED) from exc
    allowed = ALLOWED_ITEM_TRANSITIONS.get(source, frozenset())
    if destination not in allowed:
        raise PublishTransitionError(source, destination)


def is_task_locked(statuses: list[str]) -> bool:
    return any(status in {s.value for s in LOCKED_ITEM_STATUSES} for status in statuses)


def aggregate_task_status(item_statuses: list[str]) -> PublishTaskStatus:
    """把 item 状态聚合为列表展示用的任务状态。"""
    if not item_statuses:
        return PublishTaskStatus.ANALYZING
    statuses = {PublishItemStatus(value) for value in item_statuses}
    if statuses <= {PublishItemStatus.CANCELED}:
        return PublishTaskStatus.CANCELED
    if statuses & {
        PublishItemStatus.ANALYZING,
        PublishItemStatus.AI_REVISING,
    }:
        return PublishTaskStatus.ANALYZING
    if PublishItemStatus.PUBLISHING in statuses or PublishItemStatus.APPROVED in statuses:
        return PublishTaskStatus.PUBLISHING
    if PublishItemStatus.NEEDS_MANUAL in statuses:
        return PublishTaskStatus.NEEDS_MANUAL
    if statuses <= {PublishItemStatus.PENDING_REVIEW, PublishItemStatus.NEEDS_FIX}:
        return PublishTaskStatus.PENDING_REVIEW
    success = bool(statuses & SUCCESS_ITEM_STATUSES)
    failed = bool(
        statuses
        & {
            PublishItemStatus.FAILED,
            PublishItemStatus.REJECTED,
            PublishItemStatus.NEEDS_FIX,
        }
    )
    if success and failed:
        return PublishTaskStatus.PARTIAL_SUCCESS
    if success:
        return PublishTaskStatus.COMPLETED
    return PublishTaskStatus.FAILED
