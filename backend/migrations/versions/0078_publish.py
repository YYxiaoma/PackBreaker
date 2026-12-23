"""发种（种子发布）：任务、来源、条目、草稿、资产、预检、AI 修正、审核、队列、journal 与站点开关。

Revision ID: 0078_publish
Revises: 0077_onboarding_preference
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0078_publish"
down_revision: str | None = "0077_onboarding_preference"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "publish_task",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ANALYZING"),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_publish_task_status", "publish_task", ["status"])
    op.create_index("ix_publish_task_created", "publish_task", ["created_at"])

    op.create_table(
        "publish_source",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            sa.String(length=36),
            sa.ForeignKey("publish_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("source_site_id", sa.String(length=36), nullable=True),
        sa.Column("source_torrent_id", sa.String(length=128), nullable=True),
        sa.Column("source_infohash", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("total_size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("file_manifest", sa.JSON(), nullable=False),
        sa.Column("local_root", sa.String(length=2048), nullable=True),
        sa.Column("local_evidence", sa.JSON(), nullable=False),
        sa.Column("data_state", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.String(length=1024), nullable=True),
        sa.Column("source_flags", sa.JSON(), nullable=False),
        sa.Column("site_params", sa.JSON(), nullable=False),
        sa.Column("torrent_artifact_path", sa.String(length=2048), nullable=True),
        sa.Column("working_infohash", sa.String(length=128), nullable=True),
        sa.Column(
            "torrent_build_state",
            sa.String(length=24),
            nullable=False,
            server_default="NOT_REQUIRED",
        ),
        sa.Column("torrent_build_progress", sa.JSON(), nullable=False),
        sa.Column("torrent_build_checkpoint_path", sa.String(length=2048), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_source_task", "publish_source", ["task_id", "ordinal"])
    op.create_index("ix_publish_source_infohash", "publish_source", ["source_infohash"])

    op.create_table(
        "publish_item",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            sa.String(length=36),
            sa.ForeignKey("publish_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            sa.String(length=36),
            sa.ForeignKey("publish_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_site_id", sa.String(length=36), nullable=False),
        sa.Column("target_site_code", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ANALYZING"),
        sa.Column("reason_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.String(length=1024), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("source_revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("override_fields", sa.JSON(), nullable=False),
        sa.Column("derived_snapshot", sa.JSON(), nullable=False),
        sa.Column("remote_torrent_id", sa.String(length=128), nullable=True),
        sa.Column("remote_url", sa.String(length=1024), nullable=True),
        sa.Column("downloader_id", sa.String(length=36), nullable=True),
        sa.Column("seed_path", sa.String(length=2048), nullable=True),
        sa.Column("seed_hash", sa.String(length=128), nullable=True),
        sa.Column("published_torrent_path", sa.String(length=2048), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("seeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "task_id", "source_id", "target_site_id", name="uq_publish_item_target"
        ),
    )
    op.create_index("ix_publish_item_task", "publish_item", ["task_id"])
    op.create_index("ix_publish_item_source", "publish_item", ["source_id"])
    op.create_index("ix_publish_item_status", "publish_item", ["status"])

    op.create_table(
        "publish_draft",
        sa.Column(
            "source_id",
            sa.String(length=36),
            sa.ForeignKey("publish_source.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("ai_changes", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "publish_draft_revision",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            sa.String(length=36),
            sa.ForeignKey("publish_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("ai_changes", sa.JSON(), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False, server_default="INIT"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_publish_draft_revision_source", "publish_draft_revision", ["source_id", "revision"]
    )

    op.create_table(
        "publish_asset",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            sa.String(length=36),
            sa.ForeignKey("publish_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item_id", sa.String(length=36), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("file_path", sa.String(length=2048), nullable=False, server_default=""),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("selected", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("origin", sa.String(length=32), nullable=False, server_default="EXTRACTED"),
        sa.Column("upload_url", sa.String(length=1024), nullable=True),
        sa.Column("upload_provider", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="READY"),
        sa.Column("warning", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_asset_source", "publish_asset", ["source_id", "kind"])

    op.create_table(
        "publish_precheck",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "item_id",
            sa.String(length=36),
            sa.ForeignKey("publish_item.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("message", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_precheck_item", "publish_precheck", ["item_id", "kind"])

    op.create_table(
        "publish_ai_review",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            sa.String(length=36),
            sa.ForeignKey("publish_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            sa.String(length=36),
            sa.ForeignKey("publish_source.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("model", sa.String(length=128), nullable=False, server_default=""),
        sa.Column(
            "prompt_version", sa.String(length=32), nullable=False, server_default="publish-ai-v1"
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_publish_ai_review_source", "publish_ai_review", ["source_id", "draft_revision"]
    )

    op.create_table(
        "publish_review_decision",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "item_id",
            sa.String(length=36),
            sa.ForeignKey("publish_item.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_revision", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=512), nullable=True),
        sa.Column("operator", sa.String(length=64), nullable=False, server_default="admin"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_review_decision_item", "publish_review_decision", ["item_id"])

    op.create_table(
        "publish_queue_entry",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            sa.String(length=36),
            sa.ForeignKey("publish_task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "item_id",
            sa.String(length=36),
            sa.ForeignKey("publish_item.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="WAITING"),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_queue_state", "publish_queue_entry", ["state", "scheduled_at"])
    op.create_index("ix_publish_queue_task", "publish_queue_entry", ["task_id"])

    op.create_table(
        "publish_journal",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "item_id",
            sa.String(length=36),
            sa.ForeignKey("publish_item.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("intent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False, server_default="PENDING"),
        sa.Column("request_summary", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("response_summary", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("remote_ref", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_journal_item", "publish_journal", ["item_id", "created_at"])

    op.create_table(
        "site_publish_setting",
        sa.Column("site_id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("site_code", sa.String(length=64), nullable=False),
        sa.Column("profile_name", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "publish_setting",
        sa.Column("id", sa.String(length=16), primary_key=True, nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 'default'", name="ck_publish_setting_singleton"),
    )


def downgrade() -> None:
    op.drop_table("publish_setting")
    op.drop_table("site_publish_setting")
    op.drop_index("ix_publish_journal_item", table_name="publish_journal")
    op.drop_table("publish_journal")
    op.drop_index("ix_publish_queue_task", table_name="publish_queue_entry")
    op.drop_index("ix_publish_queue_state", table_name="publish_queue_entry")
    op.drop_table("publish_queue_entry")
    op.drop_index("ix_publish_review_decision_item", table_name="publish_review_decision")
    op.drop_table("publish_review_decision")
    op.drop_index("ix_publish_ai_review_source", table_name="publish_ai_review")
    op.drop_table("publish_ai_review")
    op.drop_index("ix_publish_precheck_item", table_name="publish_precheck")
    op.drop_table("publish_precheck")
    op.drop_index("ix_publish_asset_source", table_name="publish_asset")
    op.drop_table("publish_asset")
    op.drop_index("ix_publish_draft_revision_source", table_name="publish_draft_revision")
    op.drop_table("publish_draft_revision")
    op.drop_table("publish_draft")
    op.drop_index("ix_publish_item_status", table_name="publish_item")
    op.drop_index("ix_publish_item_source", table_name="publish_item")
    op.drop_index("ix_publish_item_task", table_name="publish_item")
    op.drop_table("publish_item")
    op.drop_index("ix_publish_source_infohash", table_name="publish_source")
    op.drop_index("ix_publish_source_task", table_name="publish_source")
    op.drop_table("publish_source")
    op.drop_index("ix_publish_task_created", table_name="publish_task")
    op.drop_index("ix_publish_task_status", table_name="publish_task")
    op.drop_table("publish_task")
