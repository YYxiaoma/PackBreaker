"""跨站辅种：停机多窗口补跑。

原来的调度只有一个 ``next_run_at`` 时间点，进程停机跨过的窗口会被折叠成
一次运行。本迁移把「已消费到哪个窗口」与「下次什么时候跑」拆开，并给运行
记录加上触发来源与窗口范围，便于幂等补跑与前端展示。

``last_window_at`` 回填为升级前的 ``next_run_at``：升级前的停机不应该在升级
瞬间被当成漏跑，否则一次重启就可能触发一串历史窗口。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0072_cross_seed_catch_up"
down_revision: str | None = "0071_cross_seed_scan_job"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cross_seed_task",
        sa.Column("last_window_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("catch_up_mode", sa.String(length=12), nullable=False, server_default="SINGLE"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("catch_up_max_windows", sa.Integer(), nullable=False, server_default="6"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("catch_up_lookback_minutes", sa.Integer(), nullable=False, server_default="1440"),
    )
    op.add_column("cross_seed_task", sa.Column("last_catch_up", sa.JSON(), nullable=True))

    op.add_column(
        "cross_seed_run",
        sa.Column("trigger_kind", sa.String(length=12), nullable=False, server_default="SCHEDULE"),
    )
    op.add_column(
        "cross_seed_run",
        sa.Column("schedule_window_start", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "cross_seed_run",
        sa.Column("schedule_window_end", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "cross_seed_run",
        sa.Column("catch_up_windows", sa.Integer(), nullable=False, server_default="1"),
    )

    op.execute("UPDATE cross_seed_task SET last_window_at = next_run_at")

    op.create_index(
        "uq_cross_seed_run_window",
        "cross_seed_run",
        ["task_id", "schedule_window_start"],
        unique=True,
        sqlite_where=sa.text("schedule_window_start IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_cross_seed_run_window", table_name="cross_seed_run")
    with op.batch_alter_table("cross_seed_run") as batch:
        batch.drop_column("catch_up_windows")
        batch.drop_column("schedule_window_end")
        batch.drop_column("schedule_window_start")
        batch.drop_column("trigger_kind")
    with op.batch_alter_table("cross_seed_task") as batch:
        batch.drop_column("last_catch_up")
        batch.drop_column("catch_up_lookback_minutes")
        batch.drop_column("catch_up_max_windows")
        batch.drop_column("catch_up_mode")
        batch.drop_column("last_window_at")
