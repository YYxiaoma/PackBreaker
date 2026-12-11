"""跨站辅种：外部写 journal 表。

拆包 ``operation_journal`` 的 ``task_id`` 有 ``unpack_task`` 外键，辅种没有
拆包任务，因此单独建表承载 intent / 结果 / 对账证据。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069_cross_seed_journal"
down_revision: str | None = "0068_cross_seeding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPERATION_STATUSES = (
    "'INTENT_RECORDED', 'APPLIED', 'NOOP', 'ROLLBACK_PENDING', "
    "'ROLLED_BACK', 'RECONCILE_REQUIRED', 'ROLLBACK_BLOCKED'"
)


def upgrade() -> None:
    op.create_table(
        "cross_seed_operation_journal",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            sa.String(length=36),
            sa.ForeignKey("cross_seed_run.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "candidate_id",
            sa.String(length=36),
            sa.ForeignKey("cross_seed_candidate.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("operation_type", sa.String(length=64), nullable=False),
        sa.Column("downloader_id", sa.String(length=36), nullable=False),
        sa.Column("torrent_hash", sa.String(length=128), nullable=True),
        sa.Column("remote_save_path", sa.Text(), nullable=False),
        sa.Column("verification_level", sa.String(length=32), nullable=True),
        sa.Column("target", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("intent", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="INTENT_RECORDED"),
        sa.Column("before_snapshot", sa.JSON(), nullable=True),
        sa.Column("after_snapshot", sa.JSON(), nullable=True),
        sa.Column("last_error_code", sa.String(length=96), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            f"status IN ({_OPERATION_STATUSES})", name="ck_cross_seed_journal_status"
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_cross_seed_journal_idempotency"),
    )
    op.create_index(
        "ix_cross_seed_journal_run",
        "cross_seed_operation_journal",
        ["run_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_cross_seed_journal_run", table_name="cross_seed_operation_journal")
    op.drop_table("cross_seed_operation_journal")
