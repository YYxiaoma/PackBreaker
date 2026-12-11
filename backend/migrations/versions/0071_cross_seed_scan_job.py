"""跨站辅种：源种子扫描任务队列。

扫描需要遍历下载器并逐条导出 ``.torrent``，大库下会超过前端 60 秒超时。
本迁移把扫描也变成可认领的后台任务：HTTP 只落一条 ``PENDING`` 记录并返回
202，driver 认领后执行并把数量、错误写回同一行。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0071_cross_seed_scan_job"
down_revision: str | None = "0070_cross_seed_source_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cross_seed_scan_job",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="PENDING"),
        sa.Column("trigger_label", sa.String(length=255), nullable=False),
        sa.Column("scanned_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("added_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("removed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_cross_seed_scan_status",
        ),
    )
    op.create_index("ix_cross_seed_scan_queue", "cross_seed_scan_job", ["status", "claimed_at"])
    op.create_index("ix_cross_seed_scan_created", "cross_seed_scan_job", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_cross_seed_scan_created", table_name="cross_seed_scan_job")
    op.drop_index("ix_cross_seed_scan_queue", table_name="cross_seed_scan_job")
    op.drop_table("cross_seed_scan_job")
