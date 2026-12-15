"""跨站辅种：源种子落库 + 后台执行队列字段。

源种子此前只存在进程内存里，重启后列表与「重试」全部失效；执行又是同步
阻塞 HTTP 的，前端 60 秒必超时而后端已真实 ADD。本迁移补上两张拼图：

1. ``cross_seed_source``：扫描结果持久化，重启后可继续预览与重试。
2. ``cross_seed_run.claimed_at`` / ``needs_plan``：把执行记录变成可认领的
   队列，由后台 driver 推进；``needs_plan`` 标记「候选尚未生成」的计划任务
   执行，driver 需要先按任务配置跑一次三层召回。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0070_cross_seed_source_queue"
down_revision: str | None = "0069_cross_seed_journal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cross_seed_source",
        sa.Column("source_key", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("downloader_id", sa.String(length=36), nullable=False),
        sa.Column("downloader_name", sa.String(length=255), nullable=True),
        sa.Column("torrent_hash", sa.String(length=128), nullable=False),
        sa.Column("site_key", sa.String(length=64), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("save_path", sa.Text(), nullable=False),
        sa.Column("strategies", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("seeded_sites", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="SCANNED"),
        sa.Column("member_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("fingerprint", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_cross_seed_source_size", "cross_seed_source", ["size_bytes"])
    op.create_index("ix_cross_seed_source_scanned", "cross_seed_source", ["scanned_at"])

    # 触发器函数不可用，只能逐列追加；SQLite 的 ADD COLUMN 带常量默认值即可，
    # 不需要重建表，也不会打断 cross_seed_candidate 的外键。
    op.add_column(
        "cross_seed_run",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "cross_seed_run",
        sa.Column("needs_plan", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "ix_cross_seed_run_queue",
        "cross_seed_run",
        ["status", "finished_at", "claimed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_cross_seed_run_queue", table_name="cross_seed_run")
    with op.batch_alter_table("cross_seed_run") as batch:
        batch.drop_column("needs_plan")
        batch.drop_column("claimed_at")
    op.drop_index("ix_cross_seed_source_scanned", table_name="cross_seed_source")
    op.drop_index("ix_cross_seed_source_size", table_name="cross_seed_source")
    op.drop_table("cross_seed_source")
