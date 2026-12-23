from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.domain.ai_agent import AIConnectionStatus, AIProviderKind
from backend.app.domain.cross_seeding import (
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
)
from backend.app.domain.cross_seeding_index import (
    HashHitState,
    IndexProviderStatus,
    PiecesHashProviderKind,
)
from backend.app.domain.movie_dedup import (
    MovieDedupCrossFilesystemPolicy,
    MovieDedupInventorySide,
    MovieDedupInventoryStatus,
    MovieDedupJobPhase,
    MovieDedupJobStatus,
    MovieDedupJournalStatus,
    MovieDedupMode,
    MovieDedupPairStatus,
    MovieDedupResolvedAction,
)
from backend.app.domain.notification import (
    NotificationChannelKind,
    NotificationDeliveryState,
    NotificationSeverity,
)
from backend.app.domain.operation import OperationStatus
from backend.app.domain.seeding_health import (
    ACTIVE_ISSUE_STATUSES,
    SeedingIdentitySource,
    SeedingIssueKind,
    SeedingIssueResolution,
    SeedingIssueSeverity,
    SeedingIssueStatus,
    SeedingRunStatus,
    SeedingRunTrigger,
    SeedingSuggestion,
    SeedingWatchPresence,
)
from backend.app.domain.site_config import (
    DATABASE_SITE_KINDS,
    PERSISTED_SITE_CREDENTIAL_KINDS,
)
from backend.app.domain.task_approval import TaskApprovalDecisionSource, TaskApprovalState
from backend.app.domain.task_definition import (
    TaskConflictPolicy,
    TaskDefinitionKind,
    TaskDefinitionStatus,
    TaskExecutionPhase,
    TaskExecutionStatus,
    TaskExecutionTrigger,
    TaskInitialScope,
    TaskOverlapPolicy,
    TaskSourceKind,
    TaskStorageMode,
)
from backend.app.domain.task_state import TaskStatus
from backend.app.domain.unpack import (
    UnpackCandidateVerificationStatus,
    UnpackContentVerificationLevel,
    UnpackDefinitionStatus,
    UnpackExecutionScopeKind,
    UnpackExecutionStatus,
    UnpackExecutionTrigger,
    UnpackItemStatus,
    UnpackReviewDecision,
    UnpackSourceKind,
    UnpackTaskKind,
    UnpackTriggerKind,
)
from backend.app.domain.verification import DownloaderKind
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.types import UTCDateTime


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_uuid() -> str:
    return str(uuid4())


_TASK_STATUS_SQL = ", ".join(f"'{status.value}'" for status in TaskStatus)
_OPERATION_STATUS_SQL = ", ".join(f"'{status.value}'" for status in OperationStatus)
_DOWNLOADER_KIND_SQL = ", ".join(f"'{kind.value}'" for kind in DownloaderKind)
_SITE_KIND_SQL = ", ".join(f"'{kind.value}'" for kind in sorted(DATABASE_SITE_KINDS))
_SITE_CREDENTIAL_KIND_SQL = ", ".join(
    f"'{kind.value}'" for kind in sorted(PERSISTED_SITE_CREDENTIAL_KINDS)
)
_NOTIFICATION_CHANNEL_KIND_SQL = ", ".join(f"'{kind.value}'" for kind in NotificationChannelKind)
_NOTIFICATION_DELIVERY_STATE_SQL = ", ".join(
    f"'{state.value}'" for state in NotificationDeliveryState
)
_NOTIFICATION_SEVERITY_SQL = ", ".join(f"'{severity.value}'" for severity in NotificationSeverity)
_AI_PROVIDER_KIND_SQL = ", ".join(f"'{kind.value}'" for kind in AIProviderKind)
_AI_CONNECTION_STATUS_SQL = ", ".join(f"'{status.value}'" for status in AIConnectionStatus)
_CROSS_SEED_STRATEGY_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedRecallStrategy)
_CROSS_SEED_SCHEDULE_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedScheduleMode)
_CROSS_SEED_TASK_STATUS_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedTaskStatus)
_CROSS_SEED_RUN_STATUS_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedRunStatus)
_CROSS_SEED_RUN_SOURCE_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedRunSource)
_CROSS_SEED_RUN_RESULT_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedRunResult)
_CROSS_SEED_CATCH_UP_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedCatchUpMode)
_CROSS_SEED_RUN_TRIGGER_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedRunTrigger)
_CROSS_SEED_INDEX_KIND_SQL = ", ".join(f"'{value.value}'" for value in PiecesHashProviderKind)
_CROSS_SEED_INDEX_STATUS_SQL = ", ".join(f"'{value.value}'" for value in IndexProviderStatus)
_CROSS_SEED_HASH_HIT_STATE_SQL = ", ".join(f"'{value.value}'" for value in HashHitState)
_CROSS_SEED_CANDIDATE_STATUS_SQL = ", ".join(
    f"'{value.value}'" for value in CrossSeedCandidateStatus
)
_CROSS_SEED_BATCH_STATUS_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedBatchStatus)
_CROSS_SEED_BATCH_PHASE_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedBatchPhase)
_CROSS_SEED_BATCH_ITEM_STATE_SQL = ", ".join(
    f"'{value.value}'" for value in CrossSeedBatchItemState
)
_CROSS_SEED_BATCH_ITEM_REASON_SQL = ", ".join(
    f"'{value.value}'" for value in CrossSeedBatchItemReason
)
_CROSS_SEED_SOURCE_STATE_SQL = ", ".join(f"'{value.value}'" for value in CrossSeedSourceStateStatus)
_TASK_DEFINITION_KIND_SQL = ", ".join(f"'{value.value}'" for value in TaskDefinitionKind)
_TASK_DEFINITION_STATUS_SQL = ", ".join(f"'{value.value}'" for value in TaskDefinitionStatus)
_TASK_SOURCE_KIND_SQL = ", ".join(f"'{value.value}'" for value in TaskSourceKind)
_TASK_STORAGE_MODE_SQL = ", ".join(f"'{value.value}'" for value in TaskStorageMode)
_TASK_CONFLICT_POLICY_SQL = ", ".join(f"'{value.value}'" for value in TaskConflictPolicy)
_TASK_INITIAL_SCOPE_SQL = ", ".join(f"'{value.value}'" for value in TaskInitialScope)
_TASK_OVERLAP_POLICY_SQL = ", ".join(f"'{value.value}'" for value in TaskOverlapPolicy)
_TASK_EXECUTION_TRIGGER_SQL = ", ".join(f"'{value.value}'" for value in TaskExecutionTrigger)
_TASK_EXECUTION_STATUS_SQL = ", ".join(f"'{value.value}'" for value in TaskExecutionStatus)
_TASK_EXECUTION_PHASE_SQL = ", ".join(f"'{value.value}'" for value in TaskExecutionPhase)
_TASK_APPROVAL_STATE_SQL = ", ".join(f"'{value.value}'" for value in TaskApprovalState)
_TASK_APPROVAL_SOURCE_SQL = ", ".join(f"'{value.value}'" for value in TaskApprovalDecisionSource)
_UNPACK_TRIGGER_KIND_SQL = ", ".join(f"'{value.value}'" for value in UnpackTriggerKind)
_UNPACK_TASK_KIND_SQL = ", ".join(f"'{value.value}'" for value in UnpackTaskKind)
_UNPACK_DEFINITION_STATUS_SQL = ", ".join(f"'{value.value}'" for value in UnpackDefinitionStatus)
_UNPACK_SOURCE_KIND_SQL = ", ".join(f"'{value.value}'" for value in UnpackSourceKind)
_UNPACK_SCOPE_KIND_SQL = ", ".join(f"'{value.value}'" for value in UnpackExecutionScopeKind)
_UNPACK_EXECUTION_TRIGGER_SQL = ", ".join(f"'{value.value}'" for value in UnpackExecutionTrigger)
_UNPACK_EXECUTION_STATUS_SQL = ", ".join(f"'{value.value}'" for value in UnpackExecutionStatus)
_UNPACK_ITEM_STATUS_SQL = ", ".join(f"'{value.value}'" for value in UnpackItemStatus)
_UNPACK_CANDIDATE_VERIFICATION_SQL = ", ".join(
    f"'{value.value}'" for value in UnpackCandidateVerificationStatus
)
_UNPACK_CONTENT_VERIFICATION_SQL = ", ".join(
    f"'{value.value}'" for value in UnpackContentVerificationLevel
)
_UNPACK_REVIEW_DECISION_SQL = ", ".join(f"'{value.value}'" for value in UnpackReviewDecision)
_MOVIE_DEDUP_MODE_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupMode)
_MOVIE_DEDUP_CROSS_FS_SQL = ", ".join(
    f"'{value.value}'" for value in MovieDedupCrossFilesystemPolicy
)
_MOVIE_DEDUP_JOB_STATUS_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupJobStatus)
_MOVIE_DEDUP_JOB_PHASE_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupJobPhase)
_MOVIE_DEDUP_INVENTORY_SIDE_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupInventorySide)
_MOVIE_DEDUP_INVENTORY_STATUS_SQL = ", ".join(
    f"'{value.value}'" for value in MovieDedupInventoryStatus
)
_MOVIE_DEDUP_PAIR_STATUS_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupPairStatus)
_MOVIE_DEDUP_ACTION_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupResolvedAction)
_MOVIE_DEDUP_JOURNAL_STATUS_SQL = ", ".join(f"'{value.value}'" for value in MovieDedupJournalStatus)


class BackupPolicy(Base):
    __tablename__ = "backup_policy"
    __table_args__ = (
        CheckConstraint("id = 'default'", name="singleton"),
        CheckConstraint("interval_hours BETWEEN 1 AND 168", name="interval_hours"),
        CheckConstraint("retention_days BETWEEN 1 AND 3650", name="retention_days"),
        CheckConstraint("keep_latest BETWEEN 1 AND 100", name="keep_latest"),
        CheckConstraint("version >= 1", name="version"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    interval_hours: Mapped[int] = mapped_column(nullable=False, default=24)
    retention_days: Mapped[int] = mapped_column(nullable=False, default=30)
    keep_latest: Mapped[int] = mapped_column(nullable=False, default=3)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CookieCloudSetting(Base):
    __tablename__ = "cookiecloud_setting"
    __table_args__ = (
        CheckConstraint("id = 'default'", name="singleton"),
        CheckConstraint("sync_interval_minutes BETWEEN 5 AND 10080", name="sync_interval"),
        CheckConstraint("request_timeout_seconds BETWEEN 1 AND 120", name="request_timeout"),
        CheckConstraint(
            "connection_status IN ('UNTESTED', 'OK', 'FAILED')", name="connection_status"
        ),
        CheckConstraint(
            "last_sync_status IN ('NEVER', 'SUCCESS', 'FAILED')", name="last_sync_status"
        ),
        CheckConstraint("matched_sites >= 0", name="matched_sites_nonnegative"),
        CheckConstraint("updated_sites >= 0", name="updated_sites_nonnegative"),
        CheckConstraint("unmatched_domains >= 0", name="unmatched_domains_nonnegative"),
        CheckConstraint("version >= 1", name="version"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    server_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    uuid: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    password_secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    auto_sync: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Kept for downgrade/read compatibility with v1.0.5-v1.0.9. v1.0.10
    # scheduling is driven by sync_cron_expression.
    sync_interval_minutes: Mapped[int] = mapped_column(nullable=False, default=30)
    sync_cron_expression: Mapped[str] = mapped_column(
        String(160), nullable=False, default="*/30 * * * *"
    )
    request_timeout_seconds: Mapped[int] = mapped_column(nullable=False, default=15)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_sync_status: Mapped[str] = mapped_column(String(16), nullable=False, default="NEVER")
    last_sync_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_domains: Mapped[int] = mapped_column(nullable=False, default=0)
    source_cookies: Mapped[int] = mapped_column(nullable=False, default=0)
    eligible_sites: Mapped[int] = mapped_column(nullable=False, default=0)
    matched_sites: Mapped[int] = mapped_column(nullable=False, default=0)
    updated_sites: Mapped[int] = mapped_column(nullable=False, default=0)
    unchanged_sites: Mapped[int] = mapped_column(nullable=False, default=0)
    unmatched_domains: Mapped[int] = mapped_column(nullable=False, default=0)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class Administrator(Base):
    __tablename__ = "administrator"
    __table_args__ = (
        CheckConstraint("id = 'admin'", name="singleton"),
        Index("ux_administrator_username", "username", unique=True),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="admin")
    username: Mapped[str] = mapped_column(String(80), nullable=False, default="admin")
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    password_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AdminSession(Base):
    __tablename__ = "admin_session"
    __table_args__ = (Index("ix_admin_session_expires_at", "expires_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    administrator_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("administrator.id", ondelete="CASCADE"),
        nullable=False,
        default="admin",
    )
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    csrf_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SecretRecord(Base):
    __tablename__ = "secret"
    __table_args__ = (Index("ix_secret_kind", "kind"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class NotificationChannel(Base):
    __tablename__ = "notification_channel"
    __table_args__ = (
        CheckConstraint(f"type IN ({_NOTIFICATION_CHANNEL_KIND_SQL})", name="type"),
        CheckConstraint(
            "connection_status IN ('UNTESTED', 'OK', 'FAILED')", name="connection_status"
        ),
        CheckConstraint(
            "aggregation_window_seconds BETWEEN 1 AND 86400",
            name="aggregation_window_seconds",
        ),
        Index("ix_notification_channel_type_enabled", "type", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    task_link_base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    aggregation_window_seconds: Mapped[int] = mapped_column(nullable=False, default=300)
    event_types: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    proxy_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    proxy_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proxy_port: Mapped[int | None] = mapped_column(nullable=True)
    proxy_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proxy_secret_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AdminNotification(Base):
    __tablename__ = "admin_notification"
    __table_args__ = (
        CheckConstraint(f"severity IN ({_NOTIFICATION_SEVERITY_SQL})", name="severity"),
        Index("ix_admin_notification_read_created", "read_at", "created_at"),
        UniqueConstraint("dedup_key", name="uq_admin_notification_dedup_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    dedup_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AIAgentSetting(Base):
    __tablename__ = "ai_agent_setting"
    __table_args__ = (
        CheckConstraint("id = 'default'", name="singleton"),
        CheckConstraint(f"provider_kind IN ({_AI_PROVIDER_KIND_SQL})", name="provider_kind"),
        CheckConstraint(
            f"connection_status IN ({_AI_CONNECTION_STATUS_SQL})", name="connection_status"
        ),
        CheckConstraint("request_timeout_seconds BETWEEN 1 AND 120", name="request_timeout"),
        CheckConstraint("max_context_messages BETWEEN 2 AND 100", name="max_context_messages"),
        CheckConstraint("version >= 1", name="version"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    provider_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="OPENAI")
    base_url: Mapped[str] = mapped_column(Text, nullable=False, default="https://api.openai.com/v1")
    api_key_secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    request_timeout_seconds: Mapped[int] = mapped_column(nullable=False, default=30)
    max_context_messages: Mapped[int] = mapped_column(nullable=False, default=20)
    data_scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AIChannelBinding(Base):
    __tablename__ = "ai_channel_binding"
    __table_args__ = (
        CheckConstraint("kind = 'TELEGRAM'", name="kind"),
        CheckConstraint("idle_timeout_minutes BETWEEN 5 AND 10080", name="idle_timeout"),
        CheckConstraint("max_context_messages BETWEEN 2 AND 100", name="max_context_messages"),
        CheckConstraint("last_update_id >= 0", name="last_update_id"),
        CheckConstraint("version >= 1", name="version"),
        UniqueConstraint(
            "notification_channel_id", name="uq_ai_channel_binding_notification_channel_id"
        ),
        Index("ix_ai_channel_binding_enabled", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="TELEGRAM")
    notification_channel_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("notification_channel.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allowed_chat_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    allowed_user_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    idle_timeout_minutes: Mapped[int] = mapped_column(nullable=False, default=60)
    max_context_messages: Mapped[int] = mapped_column(nullable=False, default=20)
    last_update_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AIConversation(Base):
    __tablename__ = "ai_conversation"
    __table_args__ = (
        Index("ix_ai_conversation_binding_last_message", "binding_id", "last_message_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    binding_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_channel_binding.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    last_message_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    context_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class AIMessage(Base):
    __tablename__ = "ai_message"
    __table_args__ = (
        CheckConstraint("role IN ('USER', 'ASSISTANT')", name="role"),
        Index("ix_ai_message_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ai_conversation.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    telegram_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_summary: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class Downloader(Base):
    __tablename__ = "downloader"
    __table_args__ = (
        CheckConstraint(f"type IN ({_DOWNLOADER_KIND_SQL})", name="type"),
        Index("ix_downloader_type_enabled", "type", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    monitor_rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    path_mappings: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    path_mapping_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_path_diagnostic_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class Site(Base):
    __tablename__ = "site"
    __table_args__ = (
        CheckConstraint(f"type IN ({_SITE_KIND_SQL})", name="type"),
        CheckConstraint(
            f"credential_kind IN ({_SITE_CREDENTIAL_KIND_SQL})", name="credential_kind"
        ),
        Index("ix_site_type_enabled", "type", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    credential_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    # Independent encrypted Cookie for sites that authenticate searches and
    # torrent downloads differently. As with proxy_secret_id, the secret
    # lifecycle is managed in SiteService without rebuilding SQLite's parent
    # site table to add a foreign-key constraint.
    download_secret_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    request_timeout_seconds: Mapped[int] = mapped_column(nullable=False, default=15)
    search_interval_seconds: Mapped[int] = mapped_column(nullable=False, default=0)
    risk_control_limit: Mapped[int] = mapped_column(nullable=False, default=3)
    risk_retry_interval_seconds: Mapped[int] = mapped_column(nullable=False, default=60)
    risk_disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    browser_emulation_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    proxy_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    proxy_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proxy_port: Mapped[int | None] = mapped_column(nullable=True)
    proxy_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proxy_secret_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SiteRiskEvent(Base):
    """Explicit anti-abuse/rate-limit responses observed during one unpack execution."""

    __tablename__ = "site_risk_event"
    __table_args__ = (
        Index(
            "ix_site_risk_event_execution_site_time",
            "execution_id",
            "site_id",
            "occurred_at",
        ),
        Index("ix_site_risk_event_occurred_at", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    site_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="CASCADE"), nullable=False
    )
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_execution.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_code: Mapped[str] = mapped_column(String(96), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    threshold_reached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class SiteUserProfileSnapshot(Base):
    __tablename__ = "site_user_profile"

    site_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="CASCADE"), primary_key=True
    )
    uid: Mapped[str | None] = mapped_column(String(128), nullable=True)
    username: Mapped[str | None] = mapped_column(String(256), nullable=True)
    user_level: Mapped[str | None] = mapped_column(String(256), nullable=True)
    join_time: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_access_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    real_uploaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    real_downloaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    uploaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    downloaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ratio: Mapped[float | None] = mapped_column(nullable=True)
    torrents_posted: Mapped[int | None] = mapped_column(nullable=True)
    seeding_count: Mapped[int | None] = mapped_column(nullable=True)
    seeding_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bonus: Mapped[float | None] = mapped_column(nullable=True)
    seeding_points: Mapped[float | None] = mapped_column(nullable=True)
    bonus_per_hour: Mapped[float | None] = mapped_column(nullable=True)
    hnr_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hnr_count: Mapped[int | None] = mapped_column(nullable=True)
    message_count: Mapped[int | None] = mapped_column(nullable=True)
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SiteUserProfileSync(Base):
    __tablename__ = "site_user_profile_sync"
    __table_args__ = (Index("ix_site_user_profile_sync_site_started", "site_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    site_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    duration_ms: Mapped[int] = mapped_column(nullable=False)
    field_count: Mapped[int] = mapped_column(nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)


class SiteStatisticsHistory(Base):
    """One row per site per application-timezone calendar day."""

    __tablename__ = "site_statistics_history"
    __table_args__ = (
        UniqueConstraint("site_id", "stat_date", name="uq_site_statistics_history_site_date"),
        Index("ix_site_statistics_history_stat_date", "stat_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    site_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="CASCADE"), nullable=False
    )
    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    bonus: Mapped[float | None] = mapped_column(Float, nullable=True)
    seeding_points: Mapped[float | None] = mapped_column(Float, nullable=True)
    bonus_per_hour: Mapped[float | None] = mapped_column(Float, nullable=True)
    seeding_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uploaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    downloaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seeding_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TorrentYieldDaily(Base):
    """Real per-torrent observations for one downloader torrent per calendar day."""

    __tablename__ = "torrent_yield_daily"
    __table_args__ = (
        UniqueConstraint(
            "downloader_id", "torrent_hash", "stat_date", name="uq_torrent_yield_daily_observation"
        ),
        Index("ix_torrent_yield_daily_stat_date", "stat_date"),
        Index("ix_torrent_yield_daily_site_key", "site_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    downloader_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("downloader.id", ondelete="CASCADE"), nullable=False
    )
    torrent_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    seeding_watch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("seeding_watch.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(1024), nullable=False)
    site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remote_torrent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_uploaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_uploaded_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    upload_delta_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    first_seeding_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_seeding_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    seeding_seconds_delta: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bonus_contribution: Mapped[float | None] = mapped_column(Float, nullable=True)
    bonus_per_hour_contribution: Mapped[float | None] = mapped_column(Float, nullable=True)
    contribution_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="NOT_AVAILABLE"
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="INCOMPLETE")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class MediaCoverageRun(Base):
    """One read-only coverage scan of an authorized local library root."""

    __tablename__ = "media_coverage_run"
    __table_args__ = (Index("ix_media_coverage_run_started", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    scope_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_label: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="RUNNING")
    phase: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    movie_count: Mapped[int] = mapped_column(nullable=False, default=0)
    site_count: Mapped[int] = mapped_column(nullable=False, default=0)
    watched_count: Mapped[int] = mapped_column(nullable=False, default=0)
    identity_resolved_count: Mapped[int] = mapped_column(nullable=False, default=0)
    degraded_sites: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)


class MediaCoverageScope(Base):
    """Persisted local-library scan scope chosen by the admin."""

    __tablename__ = "media_coverage_scope"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    selection_token: Mapped[str] = mapped_column(Text, nullable=False)
    scope_label: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class MediaCoverageMovie(Base):
    """Coverage result for one normalized movie in one run."""

    __tablename__ = "media_coverage_movie"
    __table_args__ = (
        UniqueConstraint("run_id", "movie_key", name="uq_media_coverage_movie_key"),
        Index("ix_media_coverage_movie_bucket", "run_id", "bucket"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("media_coverage_run.id", ondelete="CASCADE"), nullable=False
    )
    movie_key: Mapped[str] = mapped_column(String(128), nullable=False)
    display_title: Mapped[str] = mapped_column(String(512), nullable=False)
    year: Mapped[int | None] = mapped_column(nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    external_ids: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    relative_path_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    coverage_count: Mapped[int] = mapped_column(nullable=False, default=0)
    site_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    bucket: Mapped[str] = mapped_column(String(16), nullable=False)
    match_level: Mapped[str] = mapped_column(String(24), nullable=False)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    suggestion: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class MediaCoverageTorrent(Base):
    """Evidence row linking a torrent observation to a coverage movie."""

    __tablename__ = "media_coverage_torrent"
    __table_args__ = (
        UniqueConstraint("run_id", "movie_key", "torrent_hash", name="uq_media_coverage_torrent"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("media_coverage_run.id", ondelete="CASCADE"), nullable=False
    )
    movie_key: Mapped[str] = mapped_column(String(128), nullable=False)
    downloader_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    torrent_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remote_torrent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    match_level: Mapped[str] = mapped_column(String(24), nullable=False)
    confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class TaskDefinition(Base):
    __tablename__ = "task_definition"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_TASK_DEFINITION_KIND_SQL})", name="kind"),
        CheckConstraint(f"status IN ({_TASK_DEFINITION_STATUS_SQL})", name="status"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_task_definition_kind_status", "kind", "status"),
        Index("ix_task_definition_site_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    site_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="SET NULL"), nullable=True
    )
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskSchedule(Base):
    __tablename__ = "task_schedule"
    __table_args__ = (
        UniqueConstraint("task_definition_id", name="uq_task_schedule_definition"),
        Index("ix_task_schedule_next_run_at", "next_run_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="CASCADE"), nullable=False
    )
    cron_expression: Mapped[str] = mapped_column(String(160), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_scan_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_successful_scan_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    scan_checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskSource(Base):
    __tablename__ = "task_source"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_TASK_SOURCE_KIND_SQL})", name="kind"),
        CheckConstraint(
            "(kind = 'DOWNLOADER' AND directory_path IS NULL) OR "
            "(kind = 'DIRECTORY' AND downloader_id IS NULL AND directory_path IS NOT NULL)",
            name="binding",
        ),
        UniqueConstraint("task_definition_id", name="uq_task_source_definition"),
        Index("ix_task_source_downloader_id", "downloader_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    downloader_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("downloader.id", ondelete="SET NULL"), nullable=True
    )
    directory_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskFilter(Base):
    __tablename__ = "task_filter"
    __table_args__ = (
        CheckConstraint("min_size_bytes IS NULL OR min_size_bytes >= 0", name="min_size"),
        CheckConstraint("max_size_bytes IS NULL OR max_size_bytes >= 0", name="max_size"),
        CheckConstraint(
            "min_size_bytes IS NULL OR max_size_bytes IS NULL OR min_size_bytes <= max_size_bytes",
            name="size_range",
        ),
        CheckConstraint("max_scan_depth IS NULL OR max_scan_depth >= 0", name="max_scan_depth"),
        UniqueConstraint("task_definition_id", name="uq_task_filter_definition"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="CASCADE"), nullable=False
    )
    file_types: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    video_extensions: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    archive_extensions: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    min_size_bytes: Mapped[int | None] = mapped_column(nullable=True)
    max_size_bytes: Mapped[int | None] = mapped_column(nullable=True)
    include_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    exclude_names: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    ignore_temp_files: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    temp_patterns: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    include_subdirectories: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_scan_depth: Mapped[int | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskOutputPolicy(Base):
    __tablename__ = "task_output_policy"
    __table_args__ = (
        CheckConstraint(f"storage_mode IN ({_TASK_STORAGE_MODE_SQL})", name="storage_mode"),
        CheckConstraint(
            f"conflict_policy IN ({_TASK_CONFLICT_POLICY_SQL})", name="conflict_policy"
        ),
        UniqueConstraint("task_definition_id", name="uq_task_output_policy_definition"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="CASCADE"), nullable=False
    )
    output_directory: Mapped[str] = mapped_column(Text, nullable=False)
    storage_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    preserve_structure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    conflict_policy: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecutionPolicy(Base):
    __tablename__ = "task_execution_policy"
    __table_args__ = (
        CheckConstraint(f"initial_scope IN ({_TASK_INITIAL_SCOPE_SQL})", name="initial_scope"),
        CheckConstraint(f"overlap_policy IN ({_TASK_OVERLAP_POLICY_SQL})", name="overlap_policy"),
        CheckConstraint("stability_wait_seconds >= 0", name="stability_wait"),
        CheckConstraint("debounce_seconds >= 0", name="debounce"),
        CheckConstraint("max_auto_retries BETWEEN 0 AND 20", name="max_auto_retries"),
        UniqueConstraint("task_definition_id", name="uq_task_execution_policy_definition"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="CASCADE"), nullable=False
    )
    stability_detection_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    stability_wait_seconds: Mapped[int] = mapped_column(nullable=False, default=60)
    only_completed_downloads: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    initial_scope: Mapped[str] = mapped_column(String(24), nullable=False)
    debounce_seconds: Mapped[int] = mapped_column(nullable=False, default=30)
    overlap_policy: Mapped[str] = mapped_column(String(24), nullable=False)
    auto_retry_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_auto_retries: Mapped[int] = mapped_column(nullable=False, default=3)
    retry_intervals_seconds: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    high_risk_preauthorization_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    high_risk_allowed_action_kinds: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecution(Base):
    __tablename__ = "task_execution"
    __table_args__ = (
        CheckConstraint(f"trigger IN ({_TASK_EXECUTION_TRIGGER_SQL})", name="trigger"),
        CheckConstraint(f"status IN ({_TASK_EXECUTION_STATUS_SQL})", name="status"),
        CheckConstraint(f"phase IN ({_TASK_EXECUTION_PHASE_SQL})", name="phase"),
        CheckConstraint("discovered_count >= 0", name="discovered_count"),
        CheckConstraint("success_count >= 0", name="success_count"),
        CheckConstraint("failed_count >= 0", name="failed_count"),
        CheckConstraint("skipped_count >= 0", name="skipped_count"),
        Index("ix_task_execution_definition_started", "task_definition_id", "started_at"),
        Index("ix_task_execution_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_definition_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("task_definition.id", ondelete="SET NULL"), nullable=True
    )
    task_name: Mapped[str] = mapped_column(String(120), nullable=False)
    trigger: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    phase: Mapped[str] = mapped_column(String(24), nullable=False)
    source_execution_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("task_execution.id", ondelete="SET NULL"), nullable=True
    )
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    discovered_count: Mapped[int] = mapped_column(nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecutionItem(Base):
    __tablename__ = "task_execution_item"
    __table_args__ = (
        CheckConstraint(f"phase IN ({_TASK_EXECUTION_PHASE_SQL})", name="phase"),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size"),
        CheckConstraint("progress IS NULL OR (progress >= 0 AND progress <= 100)", name="progress"),
        UniqueConstraint("execution_id", "source_object_key", name="uq_task_execution_item_source"),
        Index("ix_task_execution_item_execution_phase", "execution_id", "phase"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_execution.id", ondelete="CASCADE"), nullable=False
    )
    unpack_task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="SET NULL"), nullable=True
    )
    source_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(nullable=True)
    phase: Mapped[str] = mapped_column(String(24), nullable=False)
    progress: Mapped[int | None] = mapped_column(nullable=True)
    result: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary_zh: Mapped[str | None] = mapped_column(Text, nullable=True)
    technical_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retry_count: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecutionEvent(Base):
    __tablename__ = "task_execution_event"
    __table_args__ = (
        Index("ix_task_execution_event_execution_created", "execution_id", "created_at"),
        Index("ix_task_execution_event_code_created", "event_code", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_execution.id", ondelete="CASCADE"), nullable=False
    )
    event_code: Mapped[str] = mapped_column(String(96), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTemplate(Base):
    __tablename__ = "unpack_template"
    __table_args__ = (
        UniqueConstraint("name", name="name"),
        Index("ix_unpack_template_updated", "updated_at"),
        Index(
            "uq_unpack_template_builtin_key",
            "builtin_key",
            unique=True,
            sqlite_where=text("builtin_key IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # USER=用户自建, EXPORTED=文件导入, BUILTIN=镜像内置（只读）
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="USER")
    builtin_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    builtin_version: Mapped[int | None] = mapped_column(nullable=True)
    current_version: Mapped[int] = mapped_column(nullable=False, default=1)
    source_provenance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTemplateVersion(Base):
    __tablename__ = "unpack_template_version"
    __table_args__ = (
        UniqueConstraint("template_id", "version", name="template_version"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("expected_seed_count >= 0", name="expected_seed_count"),
        CheckConstraint("seed_count >= 0", name="seed_count"),
        CheckConstraint("status IN ('IMPORTING', 'READY', 'INCOMPLETE')", name="status"),
        Index("ix_unpack_template_version_status", "template_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    template_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_template.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    schema_version: Mapped[int] = mapped_column(nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="IMPORTING")
    expected_seed_count: Mapped[int] = mapped_column(nullable=False, default=0)
    seed_count: Mapped[int] = mapped_column(nullable=False, default=0)
    site_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    content_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source_provenance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTorrentMetadata(Base):
    __tablename__ = "unpack_torrent_metadata"
    __table_args__ = (
        UniqueConstraint("site_key", "remote_torrent_id", name="site_remote_id"),
        CheckConstraint(
            "verification_status IN ('DETAILS_VERIFIED', 'STALE', 'INVALID')",
            name="verification_status",
        ),
        Index("ix_unpack_torrent_metadata_digest", "metadata_digest"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    remote_torrent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    descriptor: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    total_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    file_summary: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    external_ids: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False, default=list)
    info_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metadata_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="DETAILS_VERIFIED"
    )
    source_provenance: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTemplateSeed(Base):
    __tablename__ = "unpack_template_seed"
    __table_args__ = (
        UniqueConstraint("template_version_id", "metadata_id", name="template_metadata"),
        Index("ix_unpack_template_seed_version_order", "template_version_id", "sort_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    template_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_template_version.id", ondelete="CASCADE"), nullable=False
    )
    metadata_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_torrent_metadata.id", ondelete="RESTRICT"), nullable=False
    )
    mapping_rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    sort_order: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTemplateMatchAcceptance(Base):
    """Explicitly accepted prior template matches reusable for unchanged source files."""

    __tablename__ = "unpack_template_match_acceptance"
    __table_args__ = (
        UniqueConstraint(
            "template_id",
            "site_config_id",
            "collection_root_name",
            "source_relative_path",
            name="uq_unpack_template_match_acceptance_source",
        ),
        CheckConstraint("accepted_score_bps = 10000", name="accepted_score"),
        Index(
            "ix_unpack_template_match_acceptance_candidate",
            "template_id",
            "site_config_id",
            "candidate_remote_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    template_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_template.id", ondelete="CASCADE"), nullable=False
    )
    site_config_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="RESTRICT"), nullable=False
    )
    site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    collection_root_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_device: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_inode: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_mtime_ns: Mapped[str] = mapped_column(String(32), nullable=False)
    candidate_remote_id: Mapped[str] = mapped_column(String(128), nullable=False)
    candidate_title: Mapped[str] = mapped_column(Text, nullable=False)
    source_execution_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_candidate_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_template_version: Mapped[int] = mapped_column(nullable=False)
    accepted_score_bps: Mapped[int] = mapped_column(nullable=False, default=10_000)
    acceptance_kind: Mapped[str] = mapped_column(
        String(48), nullable=False, default="USER_CONFIRMED_PREVIOUS_100_PERCENT"
    )
    candidate_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    accepted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTemplateImportJob(Base):
    __tablename__ = "unpack_template_import_job"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'COMPLETED_WITH_ERRORS')",
            name="status",
        ),
        CheckConstraint("next_index >= 0", name="next_index"),
        CheckConstraint("success_count >= 0", name="success_count"),
        CheckConstraint("failure_count >= 0", name="failure_count"),
        Index("ix_unpack_template_import_job_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    template_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_template_version.id", ondelete="CASCADE"), nullable=False
    )
    site_config_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("site.id", ondelete="RESTRICT"), nullable=False
    )
    site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    torrent_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    seed_mappings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    next_index: Mapped[int] = mapped_column(nullable=False, default=0)
    success_count: Mapped[int] = mapped_column(nullable=False, default=0)
    failure_count: Mapped[int] = mapped_column(nullable=False, default=0)
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackDefinition(Base):
    __tablename__ = "unpack_definition"
    __table_args__ = (
        CheckConstraint(f"trigger_kind IN ({_UNPACK_TRIGGER_KIND_SQL})", name="trigger_kind"),
        CheckConstraint(f"task_kind IN ({_UNPACK_TASK_KIND_SQL})", name="task_kind"),
        CheckConstraint(
            "(task_kind = 'MONITOR' AND trigger_kind = 'MONITOR') OR "
            "(task_kind IN ('MANUAL', 'TEMPLATE') AND trigger_kind = 'MANUAL')",
            name="task_trigger_consistency",
        ),
        CheckConstraint(
            "(task_kind = 'TEMPLATE' AND template_id IS NOT NULL "
            "AND template_version IS NOT NULL) OR "
            "(task_kind != 'TEMPLATE' AND template_id IS NULL AND template_version IS NULL)",
            name="template_reference",
        ),
        CheckConstraint(f"status IN ({_UNPACK_DEFINITION_STATUS_SQL})", name="status"),
        CheckConstraint(f"source_kind IN ({_UNPACK_SOURCE_KIND_SQL})", name="source_kind"),
        CheckConstraint(
            f"execution_scope_kind IN ({_UNPACK_SCOPE_KIND_SQL})", name="execution_scope_kind"
        ),
        CheckConstraint("max_retries BETWEEN 0 AND 10", name="max_retries"),
        CheckConstraint(
            "auto_match_threshold_bps BETWEEN 0 AND 10000", name="auto_match_threshold_bps"
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "(task_kind = 'TEMPLATE') OR (trigger_kind = 'MONITOR') OR source_kind = 'DIRECTORY'",
            name="manual_directory_only",
        ),
        CheckConstraint(
            "(execution_scope_kind != 'SELECTED_MEDIA') OR "
            "(trigger_kind = 'MANUAL' AND source_kind = 'DIRECTORY')",
            name="selected_scope_manual_directory",
        ),
        Index("ix_unpack_definition_status_updated", "status", "updated_at"),
        Index("ix_unpack_definition_trigger_status", "trigger_kind", "status"),
        Index("ix_unpack_definition_status_next_run", "status", "next_run_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    trigger_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    task_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default=UnpackTaskKind.MANUAL.value, server_default="MANUAL"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    template_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("unpack_template.id", ondelete="RESTRICT"), nullable=True
    )
    template_version: Mapped[int | None] = mapped_column(nullable=True)
    execution_scope_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    file_filter: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    site_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    output_config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    retry_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_retries: Mapped[int] = mapped_column(nullable=False, default=3)
    auto_match_threshold_bps: Mapped[int] = mapped_column(nullable=False, default=10000)
    auto_match_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    cron_expression: Mapped[str | None] = mapped_column(String(160), nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_triggered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackSourceScan(Base):
    __tablename__ = "unpack_source_scan"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("discovered_count >= 0", name="discovered_count"),
        Index("ix_unpack_source_scan_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    directory_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_filter: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    discovered_count: Mapped[int] = mapped_column(nullable=False, default=0)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackSourceScanItem(Base):
    __tablename__ = "unpack_source_scan_item"
    __table_args__ = (
        CheckConstraint("size_bytes >= 0", name="size_bytes"),
        UniqueConstraint("scan_id", "source_object_key", name="uq_unpack_source_scan_item_key"),
        UniqueConstraint("scan_id", "relative_path", name="uq_unpack_source_scan_item_path"),
        Index("ix_unpack_source_scan_item_scan_selected", "scan_id", "selected", "id"),
        Index("ix_unpack_source_scan_item_scan_extension", "scan_id", "extension", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    scan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_source_scan.id", ondelete="CASCADE"), nullable=False
    )
    source_object_key: Mapped[str] = mapped_column(String(64), nullable=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_path_hint: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    extension: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    device: Mapped[int] = mapped_column(BigInteger, nullable=False)
    inode: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime_ns: Mapped[str] = mapped_column(String(32), nullable=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackDefinitionSelectedSource(Base):
    __tablename__ = "unpack_definition_selected_source"
    __table_args__ = (
        UniqueConstraint(
            "definition_id", "source_object_key", name="uq_unpack_definition_selected_source"
        ),
        Index("ix_unpack_selected_source_definition", "definition_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_definition.id", ondelete="CASCADE"), nullable=False
    )
    source_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    canonical_path_hint: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes_at_selection: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackExecution(Base):
    __tablename__ = "unpack_execution"
    __table_args__ = (
        CheckConstraint(f"trigger IN ({_UNPACK_EXECUTION_TRIGGER_SQL})", name="trigger"),
        CheckConstraint(f"status IN ({_UNPACK_EXECUTION_STATUS_SQL})", name="status"),
        CheckConstraint("total_count >= 0", name="total_count"),
        CheckConstraint("matched_auto_count >= 0", name="matched_auto_count"),
        CheckConstraint("review_count >= 0", name="review_count"),
        CheckConstraint("content_verified_count >= 0", name="content_verified_count"),
        CheckConstraint("content_mismatch_count >= 0", name="content_mismatch_count"),
        CheckConstraint("timeout_count >= 0", name="timeout_count"),
        CheckConstraint("error_count >= 0", name="error_count"),
        CheckConstraint("completed_count >= 0", name="completed_count"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_unpack_execution_definition_started", "definition_id", "started_at"),
        Index("ix_unpack_execution_status_updated", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    definition_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_definition.id", ondelete="CASCADE"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    discovery_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovery_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    total_count: Mapped[int] = mapped_column(nullable=False, default=0)
    matched_auto_count: Mapped[int] = mapped_column(nullable=False, default=0)
    review_count: Mapped[int] = mapped_column(nullable=False, default=0)
    content_verified_count: Mapped[int] = mapped_column(nullable=False, default=0)
    content_mismatch_count: Mapped[int] = mapped_column(nullable=False, default=0)
    timeout_count: Mapped[int] = mapped_column(nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(nullable=False, default=0)
    completed_count: Mapped[int] = mapped_column(nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackExecutionItem(Base):
    __tablename__ = "unpack_execution_item"
    __table_args__ = (
        CheckConstraint(f"status IN ({_UNPACK_ITEM_STATUS_SQL})", name="status"),
        CheckConstraint(
            "content_verification_level IS NULL OR "
            f"content_verification_level IN ({_UNPACK_CONTENT_VERIFICATION_SQL})",
            name="content_verification_level",
        ),
        CheckConstraint("candidate_generation >= 0", name="candidate_generation"),
        CheckConstraint("retry_count >= 0", name="retry_count"),
        CheckConstraint("version >= 1", name="version_positive"),
        UniqueConstraint(
            "execution_id", "source_object_key", name="uq_unpack_execution_item_source"
        ),
        Index("ix_unpack_item_execution_status", "execution_id", "status", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_execution.id", ondelete="CASCADE"), nullable=False
    )
    source_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    media_identity: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    selected_candidate_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    match_origin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    candidate_generation: Mapped[int] = mapped_column(nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(nullable=False, default=0)
    content_verification_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    torrent_metainfo_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auxiliary_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    execution_plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    execution_plan_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    execution_plan_created_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    execution_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(96), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    match_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    match_finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackMatchCandidate(Base):
    __tablename__ = "unpack_match_candidate"
    __table_args__ = (
        CheckConstraint("generation >= 0", name="generation"),
        CheckConstraint("score_bps BETWEEN 0 AND 10000", name="score_bps"),
        CheckConstraint(
            f"verification_status IN ({_UNPACK_CANDIDATE_VERIFICATION_SQL})",
            name="verification_status",
        ),
        CheckConstraint(
            "verification_level IS NULL OR "
            f"verification_level IN ({_UNPACK_CONTENT_VERIFICATION_SQL})",
            name="verification_level",
        ),
        UniqueConstraint(
            "item_id", "generation", "site_id", "candidate_key", name="uq_unpack_candidate_key"
        ),
        Index("ix_unpack_candidate_item_generation_score", "item_id", "generation", "score_bps"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_execution_item.id", ondelete="CASCADE"), nullable=False
    )
    generation: Mapped[int] = mapped_column(nullable=False, default=0)
    site_id: Mapped[str] = mapped_column(String(36), nullable=False)
    candidate_key: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    imdb_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    douban_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seeders: Mapped[int | None] = mapped_column(nullable=True)
    score_bps: Mapped[int] = mapped_column(nullable=False)
    is_exact_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    verification_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="NOT_CHECKED"
    )
    verification_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verification_error_code: Mapped[str | None] = mapped_column(String(96), nullable=True)
    metainfo_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    raw_ref: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackReviewDecisionModel(Base):
    __tablename__ = "unpack_review_decision"
    __table_args__ = (
        CheckConstraint(f"decision IN ({_UNPACK_REVIEW_DECISION_SQL})", name="decision"),
        CheckConstraint("generation >= 0", name="generation"),
        CheckConstraint("item_version_before >= 1", name="item_version_before"),
        CheckConstraint(
            "(decision = 'APPROVE' AND candidate_id IS NOT NULL) OR "
            "(decision = 'NO_MATCH' AND candidate_id IS NULL)",
            name="candidate_binding",
        ),
        Index("ix_unpack_review_item_decided", "item_id", "decided_at"),
        UniqueConstraint("idempotency_key", name="uq_unpack_review_idempotency_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_execution_item.id", ondelete="CASCADE"), nullable=False
    )
    generation: Mapped[int] = mapped_column(nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    candidate_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("unpack_match_candidate.id", ondelete="SET NULL"), nullable=True
    )
    item_version_before: Mapped[int] = mapped_column(nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackExternalOperationJournal(Base):
    __tablename__ = "unpack_external_operation_journal"
    __table_args__ = (
        CheckConstraint(f"status IN ({_OPERATION_STATUS_SQL})", name="status"),
        UniqueConstraint("idempotency_key", name="uq_unpack_external_operation_key"),
        Index(
            "ix_unpack_external_operation_item_status",
            "item_id",
            "status",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("unpack_execution_item.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    intent: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(96), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackDeletedItemAudit(Base):
    """Retained, immutable history of external effects for deleted unpack records.

    No foreign keys: task/item deletion must not cascade away this evidence.
    Records are written in the same transaction as the deletion.
    """

    __tablename__ = "unpack_deleted_item_audit"
    __table_args__ = (
        Index("ix_unpack_deleted_audit_definition_deleted", "definition_id", "deleted_at"),
        Index("ix_unpack_deleted_audit_item", "item_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    definition_id: Mapped[str] = mapped_column(String(36), nullable=False)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackReconciledOperationAudit(Base):
    """Retained evidence for an operation resolved as "never took effect".

    The journal row is removed only after its full payload is archived here, so
    a re-dispatched operation keeps a complete audit trail. No foreign keys:
    later item deletion must not cascade away this evidence.
    """

    __tablename__ = "unpack_reconciled_operation_audit"
    __table_args__ = (
        Index("ix_unpack_reconciled_audit_item", "item_id"),
        Index("ix_unpack_reconciled_audit_execution", "execution_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    definition_id: Mapped[str] = mapped_column(String(36), nullable=False)
    execution_id: Mapped[str] = mapped_column(String(36), nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    journal_id: Mapped[str] = mapped_column(String(36), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status_before: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class MovieDedupJob(Base):
    __tablename__ = "movie_dedup_job"
    __table_args__ = (
        CheckConstraint(f"mode IN ({_MOVIE_DEDUP_MODE_SQL})", name="mode"),
        CheckConstraint(
            f"cross_filesystem_policy IN ({_MOVIE_DEDUP_CROSS_FS_SQL})",
            name="cross_filesystem_policy",
        ),
        CheckConstraint(f"status IN ({_MOVIE_DEDUP_JOB_STATUS_SQL})", name="status"),
        CheckConstraint(f"phase IN ({_MOVIE_DEDUP_JOB_PHASE_SQL})", name="phase"),
        CheckConstraint("min_size_bytes >= 0", name="min_size_nonnegative"),
        CheckConstraint("source_file_count >= 0", name="source_file_count_nonnegative"),
        CheckConstraint("target_file_count >= 0", name="target_file_count_nonnegative"),
        CheckConstraint("candidate_count >= 0", name="candidate_count_nonnegative"),
        CheckConstraint("verified_count >= 0", name="verified_count_nonnegative"),
        CheckConstraint("deduplicated_count >= 0", name="deduplicated_count_nonnegative"),
        CheckConstraint("failed_count >= 0", name="failed_count_nonnegative"),
        CheckConstraint("logical_duplicate_bytes >= 0", name="logical_duplicate_bytes_nonnegative"),
        CheckConstraint(
            "estimated_reclaimable_bytes >= 0", name="estimated_reclaimable_bytes_nonnegative"
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_movie_dedup_job_status_updated", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_root: Mapped[str] = mapped_column(Text, nullable=False)
    target_root: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    cross_filesystem_policy: Mapped[str] = mapped_column(String(16), nullable=False)
    include_subdirectories: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    min_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    video_extensions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    source_scan_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_scan_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_file_count: Mapped[int] = mapped_column(nullable=False, default=0)
    target_file_count: Mapped[int] = mapped_column(nullable=False, default=0)
    candidate_count: Mapped[int] = mapped_column(nullable=False, default=0)
    verified_count: Mapped[int] = mapped_column(nullable=False, default=0)
    deduplicated_count: Mapped[int] = mapped_column(nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(nullable=False, default=0)
    logical_duplicate_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    estimated_reclaimable_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 重复内容中「已有多重硬链接」的部分：替换/删除单路径不释放空间（通常是与媒体库共享）
    shared_link_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class MovieDedupFileInventory(Base):
    __tablename__ = "movie_dedup_file_inventory"
    __table_args__ = (
        CheckConstraint(f"side IN ({_MOVIE_DEDUP_INVENTORY_SIDE_SQL})", name="side"),
        CheckConstraint(
            f"scan_status IN ({_MOVIE_DEDUP_INVENTORY_STATUS_SQL})", name="scan_status"
        ),
        CheckConstraint("size_bytes >= 0", name="size_nonnegative"),
        CheckConstraint("allocated_bytes >= 0", name="allocated_nonnegative"),
        CheckConstraint("link_count >= 1", name="link_count_positive"),
        UniqueConstraint("job_id", "side", "relative_path", name="uq_movie_dedup_inventory_path"),
        Index("ix_movie_dedup_inventory_job_side_size", "job_id", "side", "size_bytes"),
        Index("ix_movie_dedup_inventory_full_sha256", "job_id", "full_sha256"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_job.id", ondelete="CASCADE"), nullable=False
    )
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    basename: Mapped[str] = mapped_column(Text, nullable=False)
    extension: Mapped[str] = mapped_column(String(32), nullable=False)
    device: Mapped[int] = mapped_column(BigInteger, nullable=False)
    inode: Mapped[int] = mapped_column(BigInteger, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allocated_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    link_count: Mapped[int] = mapped_column(nullable=False)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False)
    ctime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mode: Mapped[int] = mapped_column(nullable=False)
    uid: Mapped[int] = mapped_column(nullable=False)
    gid: Mapped[int] = mapped_column(nullable=False)
    media_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    quick_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scan_status: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class MovieDedupPair(Base):
    __tablename__ = "movie_dedup_pair"
    __table_args__ = (
        CheckConstraint(f"status IN ({_MOVIE_DEDUP_PAIR_STATUS_SQL})", name="status"),
        CheckConstraint(f"resolved_action IN ({_MOVIE_DEDUP_ACTION_SQL})", name="resolved_action"),
        CheckConstraint(
            "estimated_reclaimable_bytes >= 0", name="estimated_reclaimable_bytes_nonnegative"
        ),
        UniqueConstraint(
            "job_id", "source_file_id", "target_file_id", name="uq_movie_dedup_pair_files"
        ),
        Index("ix_movie_dedup_pair_job_status", "job_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_job.id", ondelete="CASCADE"), nullable=False
    )
    source_file_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_file_inventory.id", ondelete="CASCADE"), nullable=False
    )
    target_file_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_file_inventory.id", ondelete="CASCADE"), nullable=False
    )
    match_level: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    size_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quick_hash_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    full_hash_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    resolved_action: Mapped[str] = mapped_column(String(16), nullable=False)
    estimated_reclaimable_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class MovieDedupOperationJournal(Base):
    __tablename__ = "movie_dedup_operation_journal"
    __table_args__ = (
        CheckConstraint(f"status IN ({_MOVIE_DEDUP_JOURNAL_STATUS_SQL})", name="status"),
        UniqueConstraint("idempotency_key", name="uq_movie_dedup_journal_idempotency_key"),
        Index("ix_movie_dedup_journal_job_status", "job_id", "status"),
        Index("ix_movie_dedup_journal_pair_created", "pair_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_job.id", ondelete="CASCADE"), nullable=False
    )
    pair_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("movie_dedup_pair.id", ondelete="CASCADE"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_token: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    target_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    temporary_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    temporary_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class UnpackTask(Base):
    __tablename__ = "unpack_task"
    __table_args__ = (
        CheckConstraint(f"status IN ({_TASK_STATUS_SQL})", name="status"),
        Index(
            "uq_unpack_task_logical_run",
            "type",
            "source_downloader_id",
            "source_hash",
            "normalized_unit_key",
            "run_number",
            unique=True,
        ),
        Index("ix_unpack_task_status_updated_at", "status", "updated_at"),
        Index("ix_unpack_task_parent_task_id", "parent_task_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    source_downloader_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    normalized_unit_key: Mapped[str] = mapped_column(String(512), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    parent_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    run_number: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(36), nullable=False)
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskEvent(Base):
    __tablename__ = "task_event"
    __table_args__ = (Index("ix_task_event_task_created_at", "task_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("unpack_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"
    __table_args__ = (
        CheckConstraint(f"state IN ({_NOTIFICATION_DELIVERY_STATE_SQL})", name="state"),
        CheckConstraint(f"severity IN ({_NOTIFICATION_SEVERITY_SQL})", name="severity"),
        CheckConstraint("pending_count >= 0", name="pending_count"),
        CheckConstraint("attempt_count >= 0", name="attempt_count"),
        CheckConstraint(
            "subject_kind IN ('TASK', 'SITE', 'UNPACK', 'PRODUCT')", name="subject_kind"
        ),
        UniqueConstraint(
            "channel_id",
            "subject_kind",
            "subject_id",
            "event_key",
            name="uq_notification_outbox_channel_subject_event_key",
        ),
        Index("ix_notification_outbox_due", "state", "next_attempt_at"),
        Index("ix_notification_outbox_subject_updated", "subject_kind", "subject_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    channel_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("notification_channel.id", ondelete="CASCADE"),
        nullable=False,
    )
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(128), nullable=False)
    channel_version: Mapped[int] = mapped_column(nullable=False)
    event_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    link: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    pending_count: Mapped[int] = mapped_column(nullable=False, default=1)
    attempt_count: Mapped[int] = mapped_column(nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PreflightSnapshotRecord(Base):
    __tablename__ = "preflight_snapshot"
    __table_args__ = (Index("ix_preflight_snapshot_task_created_at", "task_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("unpack_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    task_version: Mapped[int] = mapped_column(nullable=False)
    normalized_unit_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_inventory_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskUnitRecord(Base):
    __tablename__ = "task_unit"
    __table_args__ = (
        UniqueConstraint(
            "task_id",
            "source_inventory_digest",
            "normalized_unit_key",
            name="uq_task_unit_task_inventory_key",
        ),
        Index("ix_task_unit_task_inventory", "task_id", "source_inventory_digest"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    normalized_unit_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_root: Mapped[str] = mapped_column(Text, nullable=False)
    source_inventory_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    length: Mapped[int] = mapped_column(nullable=False)
    descriptor: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskCandidateRecord(Base):
    __tablename__ = "task_candidate"
    __table_args__ = (
        UniqueConstraint(
            "preflight_snapshot_id",
            "site_id",
            "torrent_id",
            name="uq_task_candidate_snapshot_site_torrent",
        ),
        Index("ix_task_candidate_task_created_at", "task_id", "created_at"),
        Index("ix_task_candidate_snapshot_score", "preflight_snapshot_id", "score"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    preflight_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("preflight_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    normalized_unit_key: Mapped[str] = mapped_column(String(64), nullable=False)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False)
    torrent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float] = mapped_column(nullable=False)
    rejected: Mapped[bool] = mapped_column(Boolean, nullable=False)
    selected_for_verification: Mapped[bool] = mapped_column(Boolean, nullable=False)
    verification_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    metainfo_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskReviewRevisionRecord(Base):
    __tablename__ = "task_review_revision"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        UniqueConstraint(
            "task_unit_id",
            "preflight_snapshot_id",
            "version",
            name="uq_task_review_unit_snapshot_version",
        ),
        Index("ix_task_review_task_created_at", "task_id", "created_at"),
        Index(
            "ix_task_review_unit_snapshot_version",
            "task_unit_id",
            "preflight_snapshot_id",
            "version",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    preflight_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("preflight_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    approved_candidate_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("task_candidate.id", ondelete="SET NULL"), nullable=True
    )
    rejected_candidate_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    manual_mappings: Mapped[list[dict[str, str]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_reverification: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    actor_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskReviewVerificationRecord(Base):
    __tablename__ = "task_review_verification"
    __table_args__ = (
        UniqueConstraint("review_revision_id", name="uq_task_review_verification_revision"),
        Index("ix_task_review_verification_task_created_at", "task_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    review_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_review_revision.id", ondelete="CASCADE"), nullable=False
    )
    review_version: Mapped[int] = mapped_column(nullable=False)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    preflight_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("preflight_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_candidate.id", ondelete="CASCADE"), nullable=False
    )
    source_inventory_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    metainfo_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_level: Mapped[str] = mapped_column(String(32), nullable=False)
    mappings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    verification_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecutionGateRecord(Base):
    __tablename__ = "task_execution_gate"
    __table_args__ = (
        UniqueConstraint("gate_digest", name="uq_task_execution_gate_gate_digest"),
        Index("ix_task_execution_gate_unit_created_at", "task_unit_id", "created_at"),
        Index("ix_task_execution_gate_task_eligible", "task_id", "eligible"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    preflight_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("preflight_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    review_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_review_revision.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("task_candidate.id", ondelete="SET NULL"), nullable=True
    )
    review_verification_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("task_review_verification.id", ondelete="SET NULL"), nullable=True
    )
    task_version: Mapped[int] = mapped_column(nullable=False)
    eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    client_check_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    verification_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    metainfo_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blocked_reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    gate_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskExecutionPlanRecord(Base):
    __tablename__ = "task_execution_plan"
    __table_args__ = (
        UniqueConstraint("plan_digest", name="uq_task_execution_plan_plan_digest"),
        Index("ix_task_execution_plan_unit_created_at", "task_unit_id", "created_at"),
        Index("ix_task_execution_plan_task_ready", "task_id", "ready"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    execution_gate_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_execution_gate.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_candidate.id", ondelete="CASCADE"), nullable=False
    )
    task_version: Mapped[int] = mapped_column(nullable=False)
    target_root: Mapped[str] = mapped_column(Text, nullable=False)
    target_device: Mapped[int] = mapped_column(nullable=False)
    verification_level: Mapped[str] = mapped_column(String(32), nullable=False)
    client_check_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ready: Mapped[bool] = mapped_column(Boolean, nullable=False)
    blocked_reasons: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    estimated_download_bytes_upper_bound: Mapped[int] = mapped_column(nullable=False)
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskRiskSummaryRecord(Base):
    __tablename__ = "task_risk_summary"
    __table_args__ = (
        UniqueConstraint("execution_plan_id", name="uq_task_risk_summary_execution_plan"),
        UniqueConstraint("risk_digest", name="uq_task_risk_summary_risk_digest"),
        Index("ix_task_risk_summary_task_created", "task_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    execution_plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_execution_plan.id", ondelete="CASCADE"), nullable=False
    )
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_codes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    action_kinds: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    hardlink_count: Mapped[int] = mapped_column(nullable=False)
    client_fetch_count: Mapped[int] = mapped_column(nullable=False)
    create_directory_count: Mapped[int] = mapped_column(nullable=False)
    estimated_download_bytes_upper_bound: Mapped[int] = mapped_column(BigInteger, nullable=False)
    risk_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskApprovalRecord(Base):
    __tablename__ = "task_approval"
    __table_args__ = (
        CheckConstraint(f"state IN ({_TASK_APPROVAL_STATE_SQL})", name="state"),
        CheckConstraint(
            f"decision_source IS NULL OR decision_source IN ({_TASK_APPROVAL_SOURCE_SQL})",
            name="decision_source",
        ),
        UniqueConstraint("execution_plan_id", name="uq_task_approval_execution_plan"),
        Index("ix_task_approval_task_state", "task_id", "state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    task_unit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_unit.id", ondelete="CASCADE"), nullable=False
    )
    execution_plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_execution_plan.id", ondelete="CASCADE"), nullable=False
    )
    risk_summary_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("task_risk_summary.id", ondelete="CASCADE"), nullable=False
    )
    plan_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    decision_source: Mapped[str | None] = mapped_column(String(24), nullable=True)
    actor_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    telegram_notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    telegram_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class OperationJournal(Base):
    __tablename__ = "operation_journal"
    __table_args__ = (
        CheckConstraint(f"status IN ({_OPERATION_STATUS_SQL})", name="status"),
        Index("ix_operation_journal_task_status", "task_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("unpack_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    intent: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class OperationJournalTombstone(Base):
    __tablename__ = "operation_journal_tombstone"
    __table_args__ = (
        CheckConstraint("final_status IN ('NOOP', 'ROLLED_BACK')", name="final_status"),
        UniqueConstraint(
            "idempotency_key_digest",
            name="uq_operation_journal_tombstone_idempotency_key_digest",
        ),
        Index("ix_operation_journal_tombstone_task_purged", "task_id", "purged_at"),
    )

    journal_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("unpack_task.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    final_status: Mapped[str] = mapped_column(String(32), nullable=False)
    journal_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    original_created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    original_updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    purged_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class TaskActionReceipt(Base):
    __tablename__ = "task_action_receipt"
    __table_args__ = (
        CheckConstraint("state IN ('PENDING', 'SUCCEEDED', 'FAILED')", name="state"),
        UniqueConstraint(
            "actor_kind",
            "actor_id",
            "idempotency_key_digest",
            name="uq_task_action_receipt_actor_key",
        ),
        Index("ix_task_action_receipt_task_created_at", "task_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("unpack_task.id", ondelete="CASCADE"), nullable=False
    )
    actor_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


_SEEDING_ISSUE_KIND_SQL = ", ".join(f"'{item.value}'" for item in SeedingIssueKind)
_SEEDING_ISSUE_SEVERITY_SQL = ", ".join(f"'{item.value}'" for item in SeedingIssueSeverity)
_SEEDING_ISSUE_STATUS_SQL = ", ".join(f"'{item.value}'" for item in SeedingIssueStatus)
_SEEDING_ISSUE_RESOLUTION_SQL = ", ".join(f"'{item.value}'" for item in SeedingIssueResolution)
_SEEDING_SUGGESTION_SQL = ", ".join(f"'{item.value}'" for item in SeedingSuggestion)
_SEEDING_RUN_STATUS_SQL = ", ".join(f"'{item.value}'" for item in SeedingRunStatus)
_SEEDING_RUN_TRIGGER_SQL = ", ".join(f"'{item.value}'" for item in SeedingRunTrigger)
_SEEDING_IDENTITY_SOURCE_SQL = ", ".join(f"'{item.value}'" for item in SeedingIdentitySource)
_SEEDING_PRESENCE_SQL = ", ".join(f"'{item.value}'" for item in SeedingWatchPresence)
# 活跃异常的唯一性靠部分索引约束，这里维护同一份状态集合。
_SEEDING_ACTIVE_STATUS_SQL = ", ".join(f"'{item.value}'" for item in ACTIVE_ISSUE_STATUSES)


class SeedingWatch(Base):
    """一个下载器里的一个种子，是巡查的最小对象。"""

    __tablename__ = "seeding_watch"
    __table_args__ = (
        CheckConstraint(
            f"identity_source IS NULL OR identity_source IN ({_SEEDING_IDENTITY_SOURCE_SQL})",
            name="identity_source",
        ),
        CheckConstraint(f"presence IN ({_SEEDING_PRESENCE_SQL})", name="presence"),
        CheckConstraint("size_bytes >= 0", name="size_bytes"),
        CheckConstraint(
            "seeding_time_seconds IS NULL OR seeding_time_seconds >= 0",
            name="seeding_time_seconds",
        ),
        CheckConstraint(
            "site_outcome IS NULL OR site_outcome IN ('FOUND', 'MISSING', 'UNKNOWN')",
            name="site_outcome",
        ),
        CheckConstraint("consecutive_misses >= 0", name="consecutive_misses"),
        UniqueConstraint("downloader_id", "torrent_hash", name="uq_seeding_watch_hash"),
        Index("ix_seeding_watch_site", "site_key", "remote_torrent_id"),
        Index("ix_seeding_watch_presence", "presence", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    # SITE_ONLY 的虚拟 watch 不属于任何下载器。
    downloader_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("downloader.id", ondelete="CASCADE"), nullable=True
    )
    torrent_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    torrent_name: Mapped[str] = mapped_column(String(1024), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    save_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    content_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remote_torrent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    identity_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    identity_locked: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    seeding_time_seconds: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    tracker_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tracker_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    tracker_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # 站点侧探测的缓存与连续命中计数，避免每轮都重复请求同一批种子。
    site_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    site_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    consecutive_misses: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    presence: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SeedingHealthIssue(Base):
    """一条异常实例，带完整生命周期；同一对象同类异常只允许一个活跃实例。"""

    __tablename__ = "seeding_health_issue"
    __table_args__ = (
        CheckConstraint(f"kind IN ({_SEEDING_ISSUE_KIND_SQL})", name="kind"),
        CheckConstraint(f"severity IN ({_SEEDING_ISSUE_SEVERITY_SQL})", name="severity"),
        CheckConstraint(f"status IN ({_SEEDING_ISSUE_STATUS_SQL})", name="status"),
        CheckConstraint(
            f"resolved_reason IS NULL OR resolved_reason IN ({_SEEDING_ISSUE_RESOLUTION_SQL})",
            name="resolved_reason",
        ),
        CheckConstraint(f"suggestion IN ({_SEEDING_SUGGESTION_SQL})", name="suggestion"),
        CheckConstraint("risk_score BETWEEN 0 AND 100", name="risk_score"),
        CheckConstraint(
            "hnr_remaining_hours IS NULL OR hnr_remaining_hours >= 0",
            name="hnr_remaining_hours",
        ),
        CheckConstraint("detect_count >= 1", name="detect_count"),
        Index(
            "uq_seeding_health_issue_active",
            "watch_id",
            "kind",
            unique=True,
            sqlite_where=text(f"status IN ({_SEEDING_ACTIVE_STATUS_SQL})"),
        ),
        Index("ix_seeding_health_issue_list", "status", "kind", "severity", "last_detected_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    watch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("seeding_watch.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    risk_score: Mapped[int] = mapped_column(Integer(), nullable=False)
    # 站点要求且尚未完成的最小做种时长；None 表示站点规则未知，不参与 H&R 统计。
    hnr_remaining_hours: Mapped[float | None] = mapped_column(Float(), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    evidence: Mapped[str] = mapped_column(Text(), nullable=False)
    suggestion: Mapped[str] = mapped_column(String(32), nullable=False)
    detect_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    first_detected_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_detected_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    resolved_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SeedingHealthRun(Base):
    """一次巡查批次，用于「最近巡查 / 下次巡查 / 历史」与降级追溯。"""

    __tablename__ = "seeding_health_run"
    __table_args__ = (
        CheckConstraint(f"status IN ({_SEEDING_RUN_STATUS_SQL})", name="status"),
        CheckConstraint(f"trigger IN ({_SEEDING_RUN_TRIGGER_SQL})", name="trigger"),
        Index("ix_seeding_health_run_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    trigger: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="RUNNING")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    scanned_watches: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    created_issues: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    resolved_issues: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    degraded_sites: Mapped[str | None] = mapped_column(Text(), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text(), nullable=True)


class SeedingPolicy(Base):
    """站点侧 H&R 规则。source=DEFAULT 表示内置假设，UI 必须如实标注。"""

    __tablename__ = "seeding_policy"
    __table_args__ = (
        CheckConstraint("source IN ('DEFAULT', 'MANUAL')", name="source"),
        CheckConstraint(
            "min_seeding_hours IS NULL OR min_seeding_hours BETWEEN 0 AND 8760",
            name="min_seeding_hours",
        ),
    )

    site_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    min_seeding_hours: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    requires_hr: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(12), nullable=False, default="DEFAULT")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SeedingHealthConfig(Base):
    """巡查的运行时开关。无记录时沿用环境变量默认值。"""

    __tablename__ = "seeding_health_config"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    site_probe_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SeedingRepairJournal(Base):
    """做种健康修复动作的外部写 journal：意图先行、结果回写、未定对账。"""

    __tablename__ = "seeding_repair_journal"
    __table_args__ = (
        CheckConstraint(
            "operation_type IN ('RETRIEVE_TORRENT', 'RESEED')",
            name="ck_seeding_repair_operation_type",
        ),
        CheckConstraint(
            "status IN ('INTENT_RECORDED', 'APPLIED', 'NOOP', 'ROLLBACK_PENDING', "
            "'ROLLED_BACK', 'RECONCILE_REQUIRED', 'ROLLBACK_BLOCKED')",
            name="ck_seeding_repair_status",
        ),
        UniqueConstraint("idempotency_key", name="uq_seeding_repair_idempotency_key"),
        Index("ix_seeding_repair_issue", "issue_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    issue_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("seeding_health_issue.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(24), nullable=False)
    target: Mapped[str] = mapped_column(Text(), nullable=False)
    intent: Mapped[str] = mapped_column(Text(), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=OperationStatus.INTENT_RECORDED.value
    )
    before_snapshot: Mapped[str | None] = mapped_column(Text(), nullable=True)
    after_snapshot: Mapped[str | None] = mapped_column(Text(), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedSource(Base):
    """一次扫描得到的可辅种源种子（按内容键归并后的代表项）。

    扫描结果落库，进程重启后源列表、候选预览与「重试」都不再依赖内存。
    以 ``source_key`` 为主键，每次扫描**只覆盖本次扫描范围内的下载器**；
    人工标注的 ``IGNORED`` / ``SELECTED`` 状态在重扫后保留。

    同一份内容可能同时存在于多台下载器：``downloader_id`` 只是代表成员，
    ``member_downloaders`` / ``torrent_hashes`` 记录整组的分布，供过滤器
    （作用在成员上）与批量索引查询使用。
    """

    __tablename__ = "cross_seed_source"
    __table_args__ = (
        Index("ix_cross_seed_source_size", "size_bytes"),
        Index("ix_cross_seed_source_scanned", "scanned_at"),
        Index("ix_cross_seed_source_first_seen", "first_seen_at"),
    )

    source_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    downloader_id: Mapped[str] = mapped_column(String(36), nullable=False)
    downloader_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    torrent_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(Text(), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=0)
    save_path: Mapped[str] = mapped_column(Text(), nullable=False)
    strategies: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    seeded_sites: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="SCANNED")
    member_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    member_downloaders: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    torrent_hashes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # 首次入库时间：增量任务的基线。「上次成功批次之后新出现的源」靠它判断，
    # 重扫必须保留原值，否则每轮都会把全库当成「新增」。
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    # 非空表示上次派发没拿到名称召回预算（allow_name_search=False）且无候选：
    # 这类源在「只跑新增」模式下也要在下一批被重新捡起，否则永远错过辅种。
    deferred_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    fingerprint: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    scanned_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedScanJob(Base):
    """一次源种子扫描任务。

    扫描要遍历下载器并逐条导出 ``.torrent``，大库下远超前端 60 秒超时，
    因此与执行一样改成「入队 + 后台推进」：HTTP 只落一条 ``PENDING`` 记录，
    driver 认领后跑扫描并写回数量与结果，前端轮询拿进度。
    """

    __tablename__ = "cross_seed_scan_job"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_cross_seed_scan_status",
        ),
        Index("ix_cross_seed_scan_queue", "status", "claimed_at"),
        Index("ix_cross_seed_scan_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="PENDING")
    trigger_label: Mapped[str] = mapped_column(String(255), nullable=False)
    # 扫描范围：空表示全部启用下载器。范围化的扫描只覆盖这些下载器的源，
    # 不会把其它下载器已扫描的源当成「消失」删掉。
    downloader_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    scanned_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    added_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    removed_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    message: Mapped[str | None] = mapped_column(Text(), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedTask(Base):
    """一条跨站辅种计划任务；手动辅种不落本表。"""

    __tablename__ = "cross_seed_task"
    __table_args__ = (
        CheckConstraint(
            f"recall_strategy IN ({_CROSS_SEED_STRATEGY_SQL})",
            name="ck_cross_seed_task_recall_strategy",
        ),
        CheckConstraint(
            f"schedule_mode IN ({_CROSS_SEED_SCHEDULE_SQL})",
            name="ck_cross_seed_task_schedule_mode",
        ),
        CheckConstraint(
            f"status IN ({_CROSS_SEED_TASK_STATUS_SQL})",
            name="ck_cross_seed_task_status",
        ),
        CheckConstraint(
            "interval_minutes IS NULL OR interval_minutes BETWEEN 5 AND 10080",
            name="ck_cross_seed_task_interval",
        ),
        CheckConstraint(
            f"catch_up_mode IN ({_CROSS_SEED_CATCH_UP_SQL})",
            name="ck_cross_seed_task_catch_up_mode",
        ),
        CheckConstraint(
            "catch_up_max_windows BETWEEN 1 AND 72",
            name="ck_cross_seed_task_catch_up_windows",
        ),
        CheckConstraint(
            "catch_up_lookback_minutes BETWEEN 60 AND 10080",
            name="ck_cross_seed_task_catch_up_lookback",
        ),
        CheckConstraint("version >= 1", name="ck_cross_seed_task_version"),
        CheckConstraint(
            "max_sources_per_run BETWEEN 0 AND 20000",
            name="ck_cross_seed_task_max_sources",
        ),
        CheckConstraint(
            "max_adds_per_run BETWEEN 1 AND 500",
            name="ck_cross_seed_task_max_adds",
        ),
        CheckConstraint(
            "max_name_search_per_run BETWEEN 0 AND 500",
            name="ck_cross_seed_task_max_name_search",
        ),
        Index("ix_cross_seed_task_status", "status", "next_run_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # ---- 作用域：任务绑定「扫描哪些下载器 + 过滤条件」，不再绑定单个种子 ----
    source_downloader_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # 结构见 backend.app.domain.cross_seed_filter.SourceFilter.to_payload()
    source_filters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # 单批派发上限（0=不限）、单批 ADD 上限、单批名称召回预算
    max_sources_per_run: Mapped[int] = mapped_column(Integer(), nullable=False, default=2000)
    max_adds_per_run: Mapped[int] = mapped_column(Integer(), nullable=False, default=50)
    max_name_search_per_run: Mapped[int] = mapped_column(Integer(), nullable=False, default=20)
    # 该源已在目标站辅种成功则跳过；首次批次强制全量，之后只跑新增
    skip_seeded_sites: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    only_new_since_last_run: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    recall_strategy: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CrossSeedRecallStrategy.AUTO.value
    )
    target_sites: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    schedule_mode: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedScheduleMode.MANUAL.value
    )
    cron_expression: Mapped[str | None] = mapped_column(String(64), nullable=True)
    interval_minutes: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    notify: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedTaskStatus.ENABLED.value
    )
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # 已消费到的调度窗口。与 next_run_at 分开存：停机后 next_run_at 只是一个
    # 过期时间点，而 last_window_at 记录「补跑到哪了」，重启重复计算仍幂等。
    last_window_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    catch_up_mode: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedCatchUpMode.SINGLE.value
    )
    catch_up_max_windows: Mapped[int] = mapped_column(Integer(), nullable=False, default=6)
    catch_up_lookback_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, default=1440)
    last_catch_up: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_result: Mapped[str | None] = mapped_column(String(24), nullable=True)
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedBatch(Base):
    """一条作用域任务的单次执行批次。

    计划任务不再「一次运行 = 一个源种子」：一个调度窗口产生一条批次，批次
    负责扫描范围内源、按预算逐片派发子运行，最后聚合结果。窗口唯一索引建在
    这里，重启后重复枚举同一窗口会撞键并复用同一条批次。
    """

    __tablename__ = "cross_seed_batch"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_CROSS_SEED_BATCH_STATUS_SQL})", name="ck_cross_seed_batch_status"
        ),
        CheckConstraint(
            f"phase IN ({_CROSS_SEED_BATCH_PHASE_SQL})", name="ck_cross_seed_batch_phase"
        ),
        CheckConstraint(
            f"trigger_kind IN ({_CROSS_SEED_RUN_TRIGGER_SQL})", name="ck_cross_seed_batch_trigger"
        ),
        UniqueConstraint("idempotency_key", name="uq_cross_seed_batch_idempotency"),
        Index(
            "uq_cross_seed_batch_window",
            "task_id",
            "schedule_window_start",
            unique=True,
            sqlite_where=text("schedule_window_start IS NOT NULL"),
        ),
        Index("ix_cross_seed_batch_queue", "status", "finished_at", "claimed_at"),
        Index("ix_cross_seed_batch_task", "task_id", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("cross_seed_task.id", ondelete="SET NULL"), nullable=True
    )
    trigger_label: Mapped[str] = mapped_column(String(255), nullable=False)
    trigger_kind: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedRunTrigger.SCHEDULE.value
    )
    schedule_window_start: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    schedule_window_end: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    catch_up_windows: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedBatchStatus.RUNNING.value
    )
    phase: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedBatchPhase.SCAN.value
    )
    dry_run: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    # 作用域快照：任务被删除后批次详情仍然能说清「扫了哪些下载器、去哪些站」。
    downloader_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    target_sites: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    # 聚合统计：scanned/matched/filtered/dispatched/added/existed/failed/pending
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # skip_reasons：{"NO_FILTER_MATCH": 6800, "ALREADY_SEEDED": 120, ...}
    skip_reasons: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False, default=dict)
    # 断点续派：已派发到的最后一个 source_key（按 source_key 升序推进）。
    cursor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedBatchItem(Base):
    """批次内单个源种子的处置留痕。

    批次详情要能回答「扫到 7169 个，为什么只派发了 320 个」——每条源在扫描
    阶段就落一行（PENDING 或 SKIPPED + 原因），派发与收尾只改状态。按任务只
    保留最近若干批，其余批次只留 ``stats`` / ``skip_reasons``。
    """

    __tablename__ = "cross_seed_batch_item"
    __table_args__ = (
        CheckConstraint(
            f"state IN ({_CROSS_SEED_BATCH_ITEM_STATE_SQL})", name="ck_cross_seed_batch_item_state"
        ),
        CheckConstraint(
            f"skip_reason IN ({_CROSS_SEED_BATCH_ITEM_REASON_SQL})",
            name="ck_cross_seed_batch_item_reason",
        ),
        Index("ix_cross_seed_batch_item_state", "batch_id", "state"),
    )

    batch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("cross_seed_batch.id", ondelete="CASCADE"), primary_key=True
    )
    source_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_name: Mapped[str] = mapped_column(Text(), nullable=False, default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=0)
    state: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedBatchItemState.PENDING.value
    )
    skip_reason: Mapped[str] = mapped_column(
        String(24), nullable=False, default=CrossSeedBatchItemReason.NONE.value
    )
    skip_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedSourceState(Base):
    """「某源已在某站辅种成功」的账本。

    没有它，每轮增量都会被同一批源反复召回：一个源在 A 站已经 ADD 成功，
    下一轮只要过滤器还命中就又会去搜一次 A 站，白烧站点预算。执行收尾时
    upsert，派发时据此跳过；用户新增站点后，该源在新站点上没有记录，会
    自动重新进入候选。
    """

    __tablename__ = "cross_seed_source_state"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_CROSS_SEED_SOURCE_STATE_SQL})",
            name="ck_cross_seed_source_state_status",
        ),
        Index("ix_cross_seed_source_state_status", "status", "last_attempt_at"),
    )

    source_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    target_site_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedSourceStateStatus.ADDED.value
    )
    attempts: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    first_added_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_attempt_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedRun(Base):
    """一次辅种执行记录；手动与计划任务共用同一账本。"""

    __tablename__ = "cross_seed_run"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_CROSS_SEED_RUN_STATUS_SQL})",
            name="ck_cross_seed_run_status",
        ),
        CheckConstraint(
            f"source IN ({_CROSS_SEED_RUN_SOURCE_SQL})",
            name="ck_cross_seed_run_source",
        ),
        CheckConstraint(
            f"result IS NULL OR result IN ({_CROSS_SEED_RUN_RESULT_SQL})",
            name="ck_cross_seed_run_result",
        ),
        CheckConstraint(
            f"trigger_kind IN ({_CROSS_SEED_RUN_TRIGGER_SQL})",
            name="ck_cross_seed_run_trigger",
        ),
        UniqueConstraint("idempotency_key", name="uq_cross_seed_run_idempotency"),
        # 窗口去重已上移到 cross_seed_batch：一条批次代表一个窗口，批次下挂
        # N 条逐源运行，运行级窗口字段只做记录，不再参与唯一约束。
        Index("ix_cross_seed_run_started", "started_at"),
        Index("ix_cross_seed_run_task", "task_id", "started_at"),
        Index("ix_cross_seed_run_batch", "batch_id"),
        Index("ix_cross_seed_run_result", "result", "error_code"),
        # 后台执行的取件队列：status=RUNNING 且未完成、未被认领的记录。
        Index("ix_cross_seed_run_queue", "status", "finished_at", "claimed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("cross_seed_task.id", ondelete="SET NULL"), nullable=True
    )
    # 所属批次；手动单种子辅种没有批次，保持为空。批次只随任务删除保留、
    # 不单独删除，因此这里只建普通索引不建外键（SQLite 加外键要重建整表，
    # 会丢掉既有 CHECK 约束）。
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source: Mapped[str] = mapped_column(String(12), nullable=False)
    trigger_label: Mapped[str] = mapped_column(String(255), nullable=False)
    source_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_torrent_name: Mapped[str] = mapped_column(Text(), nullable=False)
    source_site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedRunStatus.RUNNING.value
    )
    result: Mapped[str | None] = mapped_column(String(24), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # 触发来源与代表的调度窗口：SCHEDULE 是准点，CATCH_UP 是停机补跑，
    # 前端据此把「补跑 02:00–03:30，共 3 个窗口」显示出来。
    trigger_kind: Mapped[str] = mapped_column(
        String(12), nullable=False, default=CrossSeedRunTrigger.SCHEDULE.value
    )
    schedule_window_start: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    schedule_window_end: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    catch_up_windows: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    operation_journal_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    torrent_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 后台 driver 的认领时间：为空表示排队中，超时未收尾可被重新认领
    # （候选级 journal 与 infohash 查重保证重跑不会重复 ADD）。
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # True 表示候选还没生成，driver 需要先按任务配置跑一次三层召回。
    needs_plan: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    # 批次派发时扣减名称召回预算的结果：False 表示本轮只走已知映射 + pieces-hash，
    # 不再为这个源发起站点关键词搜索。
    allow_name_search: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedCandidate(Base):
    """一条候选种子及其证据，供执行记录详情下钻。"""

    __tablename__ = "cross_seed_candidate"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_CROSS_SEED_CANDIDATE_STATUS_SQL})",
            name="ck_cross_seed_candidate_status",
        ),
        CheckConstraint(
            "strategy IS NULL OR strategy IN ('KNOWN_MAPPING', 'PIECES_HASH', 'NAME')",
            name="ck_cross_seed_candidate_strategy",
        ),
        UniqueConstraint("run_id", "site_key", "remote_torrent_id", name="uq_cross_seed_candidate"),
        Index("ix_cross_seed_candidate_run", "run_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("cross_seed_run.id", ondelete="CASCADE"), nullable=False
    )
    site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    remote_torrent_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(Text(), nullable=False)
    info_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    pieces_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    strategy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CrossSeedCandidateStatus.PENDING.value
    )
    confidence: Mapped[str | None] = mapped_column(String(16), nullable=True)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    size_delta_bytes: Mapped[int | None] = mapped_column(BigInteger(), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SitePiecesHashCapability(Base):
    """站点 pieces-hash 接口探测结果缓存。"""

    __tablename__ = "site_pieces_hash_capability"

    site_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    supported: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    api_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text(), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedOperationJournal(Base):
    """跨站辅种的外部写 journal：意图先行、结果回写、未定对账。

    与拆包的 ``operation_journal`` 分开存放：拆包 journal 的 ``task_id`` 有
    ``unpack_task`` 外键，辅种没有拆包任务，不能复用同一张表。
    """

    __tablename__ = "cross_seed_operation_journal"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_OPERATION_STATUS_SQL})", name="ck_cross_seed_journal_status"
        ),
        UniqueConstraint("idempotency_key", name="uq_cross_seed_journal_idempotency"),
        Index("ix_cross_seed_journal_run", "run_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("cross_seed_run.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("cross_seed_candidate.id", ondelete="SET NULL"), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    downloader_id: Mapped[str] = mapped_column(String(36), nullable=False)
    torrent_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    remote_save_path: Mapped[str] = mapped_column(Text(), nullable=False)
    verification_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    intent: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=OperationStatus.INTENT_RECORDED.value
    )
    before_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    after_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(96), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedIndexProvider(Base):
    """pieces-hash 索引供给方：IYUU 聚合接口或单个站点的开放接口。

    凭证只存 ``secret_id``（``SecretStore`` 加密），接口永远不返回明文；
    ``cooldown_until`` 与日配额都落库，进程重启后限流状态不会重置。
    """

    __tablename__ = "cross_seed_index_provider"
    __table_args__ = (
        CheckConstraint(
            f"kind IN ({_CROSS_SEED_INDEX_KIND_SQL})",
            name="ck_cross_seed_index_kind",
        ),
        CheckConstraint(
            f"status IN ({_CROSS_SEED_INDEX_STATUS_SQL})",
            name="ck_cross_seed_index_status",
        ),
        UniqueConstraint("kind", "site_key", name="uq_cross_seed_index_provider"),
        Index("ix_cross_seed_index_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # SITE_API 必填；IYUU 是聚合接口，为空表示覆盖全部站点
    site_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    secret_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=IndexProviderStatus.DISABLED.value
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    requests_today: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    quota_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedIndexSetting(Base):
    """索引配置单例：IYUU 凭证与分批全量刷新的进度。

    Token 走 ``SecretStore``（只存 ``token_secret_id``），接口只回
    ``token_configured``，不回明文也不回密文。刷新进度同样落库，进程重启
    后从 ``refresh_cursor`` 接着跑，不会每次重头扫一遍源种子。
    """

    __tablename__ = "cross_seed_index_setting"
    __table_args__ = (
        CheckConstraint("id = 'default'", name="ck_cross_seed_index_setting_singleton"),
        CheckConstraint(
            "batch_size BETWEEN 1 AND 200", name="ck_cross_seed_index_setting_batch_size"
        ),
        CheckConstraint(
            "refresh_batch_size BETWEEN 1 AND 2000",
            name="ck_cross_seed_index_setting_refresh_batch_size",
        ),
        CheckConstraint(
            "refresh_interval_minutes BETWEEN 5 AND 1440",
            name="ck_cross_seed_index_setting_refresh_interval",
        ),
        CheckConstraint(
            "connection_status IN ('UNTESTED', 'OK', 'FAILED')",
            name="ck_cross_seed_index_setting_connection_status",
        ),
        CheckConstraint(
            "refresh_processed >= 0 AND refresh_total >= 0",
            name="ck_cross_seed_index_setting_refresh_counts",
        ),
        CheckConstraint("version >= 1", name="ck_cross_seed_index_setting_version"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    token_secret_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("secret.id", ondelete="SET NULL"), nullable=True
    )
    base_url: Mapped[str] = mapped_column(Text(), nullable=False, default="https://2025.iyuu.cn")
    batch_size: Mapped[int] = mapped_column(Integer(), nullable=False, default=200)
    sid_map: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    auto_refresh_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    refresh_interval_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, default=30)
    refresh_batch_size: Mapped[int] = mapped_column(Integer(), nullable=False, default=200)
    # 上一轮扫到的 source 主键；为空表示下一片从头开始（新一轮）
    refresh_cursor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    refresh_processed: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    refresh_total: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    refresh_round_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    refresh_last_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    refresh_last_result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    connection_status: Mapped[str] = mapped_column(String(16), nullable=False, default="UNTESTED")
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedHashHit(Base):
    """索引命中的落库结果：(源种子 info hash, 站点) → 站点种子 id。

    ``source_hash`` 是源种子的 info hash：IYUU 的批量接口以 info hash 为查询键。
    这张表既是缓存也是证据链的一环：``MISS`` 做负缓存，``INVALID`` /
    ``SITE_DELETED`` 表示校验失败或站点已删除，在 TTL 内不再重试。
    """

    __tablename__ = "cross_seed_hash_hit"
    __table_args__ = (
        CheckConstraint(
            f"state IN ({_CROSS_SEED_HASH_HIT_STATE_SQL})",
            name="ck_cross_seed_hash_hit_state",
        ),
        UniqueConstraint(
            "source_hash",
            "provider_id",
            "site_key",
            "remote_torrent_id",
            name="uq_cross_seed_hash_hit",
        ),
        Index("ix_cross_seed_hash_hit_lookup", "source_hash", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("cross_seed_index_provider.id", ondelete="CASCADE"), nullable=False
    )
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False)
    site_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # 同一源种子在同一站点可能有多个对应种子（不同压制/不同 infohash），
    # 逐条保留让执行层的 Piece 门去裁决；负缓存用空串占位。
    remote_torrent_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    info_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default=HashHitState.VALID.value)
    discovered_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class CrossSeedHashQuery(Base):
    """一次批量索引查询的审计记录：配额、限流与命中率都从这里看。"""

    __tablename__ = "cross_seed_hash_query"
    __table_args__ = (
        Index("ix_cross_seed_hash_query_provider", "provider_id", "started_at"),
        Index("ix_cross_seed_hash_query_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    provider_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("cross_seed_index_provider.id", ondelete="SET NULL"), nullable=True
    )
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False)
    hash_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    hit_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    http_status: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class OnboardingPreference(Base):
    """新手引导偏好单例：漫游已读版本与上手清单的收起/隐藏状态。

    只记录界面偏好，不参与业务判定；清单完成度始终由真实业务数据实时派生。
    """

    __tablename__ = "onboarding_preference"
    __table_args__ = (
        CheckConstraint("id = 'default'", name="ck_onboarding_preference_singleton"),
        CheckConstraint(
            "tour_seen_version >= 0",
            name="ck_onboarding_preference_tour_seen_version",
        ),
        CheckConstraint("version >= 1", name="ck_onboarding_preference_version"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    tour_seen_version: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    checklist_collapsed: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    checklist_hidden: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


# ---------------------------------------------------------------------------
# 发种（种子发布）
# ---------------------------------------------------------------------------


class PublishTask(Base):
    __tablename__ = "publish_task"
    __table_args__ = (
        Index("ix_publish_task_status", "status"),
        Index("ix_publish_task_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ANALYZING")
    options: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class PublishSource(Base):
    __tablename__ = "publish_source"
    __table_args__ = (
        Index("ix_publish_source_task", "task_id", "ordinal"),
        Index("ix_publish_source_infohash", "source_infohash"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_task.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_site_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_torrent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_infohash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    total_size: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=0)
    file_manifest: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    local_root: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    local_evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    data_state: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source_flags: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    site_params: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    torrent_artifact_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    working_infohash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    torrent_build_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="NOT_REQUIRED"
    )
    torrent_build_progress: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    torrent_build_checkpoint_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishItem(Base):
    __tablename__ = "publish_item"
    __table_args__ = (
        Index("ix_publish_item_task", "task_id"),
        Index("ix_publish_item_source", "source_id"),
        Index("ix_publish_item_status", "status"),
        UniqueConstraint("task_id", "source_id", "target_site_id", name="uq_publish_item_target"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_task.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_source.id", ondelete="CASCADE"), nullable=False
    )
    target_site_id: Mapped[str] = mapped_column(String(36), nullable=False)
    target_site_code: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ANALYZING")
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    source_revision: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    override_fields: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    derived_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    approved_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    remote_torrent_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    remote_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    downloader_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    seed_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    seed_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    published_torrent_path: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    seeded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishDraft(Base):
    __tablename__ = "publish_draft"

    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_source.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    ai_changes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishDraftRevision(Base):
    __tablename__ = "publish_draft_revision"
    __table_args__ = (Index("ix_publish_draft_revision_source", "source_id", "revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_source.id", ondelete="CASCADE"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer(), nullable=False)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    ai_changes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="INIT")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishAsset(Base):
    __tablename__ = "publish_asset"
    __table_args__ = (Index("ix_publish_asset_source", "source_id", "kind"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_source.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    file_path: Mapped[str] = mapped_column(String(2048), nullable=False, default="")
    width: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    height: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    selected: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    origin: Mapped[str] = mapped_column(String(32), nullable=False, default="EXTRACTED")
    upload_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    upload_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="READY")
    warning: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishPrecheck(Base):
    __tablename__ = "publish_precheck"
    __table_args__ = (Index("ix_publish_precheck_item", "item_id", "kind"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_item.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    message: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishAiReview(Base):
    __tablename__ = "publish_ai_review"
    __table_args__ = (Index("ix_publish_ai_review_source", "source_id", "draft_revision"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_task.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_source.id", ondelete="CASCADE"), nullable=False
    )
    base_revision: Mapped[int] = mapped_column(Integer(), nullable=False)
    draft_revision: Mapped[int] = mapped_column(Integer(), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False, default="publish-ai-v1")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    changes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishReviewDecisionRecord(Base):
    __tablename__ = "publish_review_decision"
    __table_args__ = (Index("ix_publish_review_decision_item", "item_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_item.id", ondelete="CASCADE"), nullable=False
    )
    source_revision: Mapped[int] = mapped_column(Integer(), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    operator: Mapped[str] = mapped_column(String(64), nullable=False, default="admin")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishQueueEntry(Base):
    __tablename__ = "publish_queue_entry"
    __table_args__ = (
        Index("ix_publish_queue_state", "state", "scheduled_at"),
        Index("ix_publish_queue_task", "task_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_task.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_item.id", ondelete="CASCADE"), nullable=False
    )
    priority: Mapped[int] = mapped_column(Integer(), nullable=False, default=10)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="WAITING")
    scheduled_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishJournal(Base):
    __tablename__ = "publish_journal"
    __table_args__ = (Index("ix_publish_journal_item", "item_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    item_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_item.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    intent_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
    result: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    request_summary: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    response_summary: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    remote_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class SitePublishSetting(Base):
    __tablename__ = "site_publish_setting"

    site_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    site_code: Mapped[str] = mapped_column(String(64), nullable=False)
    profile_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)


class PublishSetting(Base):
    __tablename__ = "publish_setting"

    id: Mapped[str] = mapped_column(String(16), primary_key=True, default="default")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utc_now)
