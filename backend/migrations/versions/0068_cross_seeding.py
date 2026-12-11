"""跨站辅种：计划任务、执行记录、候选证据与站点能力缓存。"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0068_cross_seeding"
down_revision: str | None = "0067_seeding_watch_constraint_names"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STRATEGIES = "'AUTO', 'PIECES_FIRST', 'NAME_ONLY'"
_SCHEDULES = "'MANUAL', 'CRON', 'INTERVAL'"
_TASK_STATUSES = "'ENABLED', 'PAUSED'"
_RUN_STATUSES = "'RUNNING', 'COMPLETED', 'CANCELLED'"
_RUN_SOURCES = "'MANUAL', 'TASK'"
_RUN_RESULTS = "'SUCCESS', 'EXISTS', 'FAILED', 'SKIPPED', 'DRY_RUN', 'PENDING_RECONCILE'"
_CANDIDATE_STATUSES = "'PENDING', 'VERIFIED', 'REJECTED', 'ADDED', 'SKIPPED', 'FAILED'"
_CANDIDATE_STRATEGIES = "'KNOWN_MAPPING', 'PIECES_HASH', 'NAME'"


def upgrade() -> None:
    op.create_table(
        "cross_seed_task",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("source_downloader_id", sa.String(length=36), nullable=False),
        sa.Column("source_torrent_hash", sa.String(length=128), nullable=False),
        sa.Column("source_torrent_name", sa.Text(), nullable=False),
        sa.Column("source_save_path", sa.Text(), nullable=False),
        sa.Column("source_group", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("content_fingerprint", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("recall_strategy", sa.String(length=16), nullable=False, server_default="AUTO"),
        sa.Column("target_sites", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("schedule_mode", sa.String(length=12), nullable=False, server_default="MANUAL"),
        sa.Column("cron_expression", sa.String(length=64), nullable=True),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notify", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="ENABLED"),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_result", sa.String(length=24), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"recall_strategy IN ({_STRATEGIES})", name="ck_cross_seed_task_recall_strategy"
        ),
        sa.CheckConstraint(
            f"schedule_mode IN ({_SCHEDULES})", name="ck_cross_seed_task_schedule_mode"
        ),
        sa.CheckConstraint(f"status IN ({_TASK_STATUSES})", name="ck_cross_seed_task_status"),
        sa.CheckConstraint(
            "interval_minutes IS NULL OR interval_minutes BETWEEN 5 AND 10080",
            name="ck_cross_seed_task_interval",
        ),
        sa.CheckConstraint("version >= 1", name="ck_cross_seed_task_version"),
    )
    op.create_index(
        "ix_cross_seed_task_status", "cross_seed_task", ["status", "next_run_at"], unique=False
    )
    op.create_index("ix_cross_seed_task_source", "cross_seed_task", ["source_key"], unique=False)

    op.create_table(
        "cross_seed_run",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            sa.String(length=36),
            sa.ForeignKey("cross_seed_task.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source", sa.String(length=12), nullable=False),
        sa.Column("trigger_label", sa.String(length=255), nullable=False),
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("source_torrent_name", sa.Text(), nullable=False),
        sa.Column("source_site_key", sa.String(length=64), nullable=True),
        sa.Column("target_site_key", sa.String(length=64), nullable=False),
        sa.Column("strategy", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="RUNNING"),
        sa.Column("result", sa.String(length=24), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("operation_journal_id", sa.String(length=36), nullable=True),
        sa.Column("torrent_hash", sa.String(length=128), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"status IN ({_RUN_STATUSES})", name="ck_cross_seed_run_status"),
        sa.CheckConstraint(f"source IN ({_RUN_SOURCES})", name="ck_cross_seed_run_source"),
        sa.CheckConstraint(
            f"result IS NULL OR result IN ({_RUN_RESULTS})", name="ck_cross_seed_run_result"
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_cross_seed_run_idempotency"),
    )
    op.create_index("ix_cross_seed_run_started", "cross_seed_run", ["started_at"], unique=False)
    op.create_index(
        "ix_cross_seed_run_task", "cross_seed_run", ["task_id", "started_at"], unique=False
    )
    op.create_index(
        "ix_cross_seed_run_result", "cross_seed_run", ["result", "error_code"], unique=False
    )

    op.create_table(
        "cross_seed_candidate",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("cross_seed_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("site_key", sa.String(length=64), nullable=False),
        sa.Column("remote_torrent_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("info_hash", sa.String(length=128), nullable=True),
        sa.Column("pieces_hash", sa.String(length=64), nullable=True),
        sa.Column("strategy", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="PENDING"),
        sa.Column("confidence", sa.String(length=16), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("size_delta_bytes", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"status IN ({_CANDIDATE_STATUSES})", name="ck_cross_seed_candidate_status"
        ),
        sa.CheckConstraint(
            f"strategy IS NULL OR strategy IN ({_CANDIDATE_STRATEGIES})",
            name="ck_cross_seed_candidate_strategy",
        ),
        sa.UniqueConstraint(
            "run_id", "site_key", "remote_torrent_id", name="uq_cross_seed_candidate"
        ),
    )
    op.create_index(
        "ix_cross_seed_candidate_run", "cross_seed_candidate", ["run_id", "status"], unique=False
    )

    op.create_table(
        "site_pieces_hash_capability",
        sa.Column("site_key", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("supported", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("api_path", sa.String(length=512), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("site_pieces_hash_capability")
    op.drop_index("ix_cross_seed_candidate_run", table_name="cross_seed_candidate")
    op.drop_table("cross_seed_candidate")
    op.drop_index("ix_cross_seed_run_result", table_name="cross_seed_run")
    op.drop_index("ix_cross_seed_run_task", table_name="cross_seed_run")
    op.drop_index("ix_cross_seed_run_started", table_name="cross_seed_run")
    op.drop_table("cross_seed_run")
    op.drop_index("ix_cross_seed_task_source", table_name="cross_seed_task")
    op.drop_index("ix_cross_seed_task_status", table_name="cross_seed_task")
    op.drop_table("cross_seed_task")
