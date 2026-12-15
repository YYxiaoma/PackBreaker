"""跨站辅种：计划任务作用域化（扫描下载器 + 过滤条件）。

一条计划任务从「绑定一个源种子」改成「绑定下载器集合 + 过滤条件」：

- ``cross_seed_task`` 换成 ``source_downloader_ids`` / ``source_filters`` 与
  三个预算字段，旧的单源列（``source_key`` 等）直接删除；
- 新增 ``cross_seed_batch``（一个调度窗口一条批次）、``cross_seed_batch_item``
  （批次内每个源的处置）、``cross_seed_source_state``（源 × 站点辅种账本）；
- ``cross_seed_run`` 加 ``batch_id`` / ``allow_name_search``，窗口唯一索引
  从 run 上移到 batch —— 一个窗口现在挂着 N 条逐源运行。

该功能此前未发布上线，旧任务数据没有保留价值，因此不做回填：升级时直接
清空 ``cross_seed_task``（历史 run 的 ``task_id`` 由外键置空后继续保留）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0075_cross_seed_scope"
down_revision: str | None = "0074_cross_seed_index_setting"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ---- 1. 任务：单源列 -> 作用域列 ----
    op.add_column(
        "cross_seed_task",
        sa.Column("source_downloader_ids", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("source_filters", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("max_sources_per_run", sa.Integer(), nullable=False, server_default="2000"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("max_adds_per_run", sa.Integer(), nullable=False, server_default="50"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("max_name_search_per_run", sa.Integer(), nullable=False, server_default="20"),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column("skip_seeded_sites", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "cross_seed_task",
        sa.Column(
            "only_new_since_last_run", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )

    # 旧任务没有作用域可言，直接清掉（功能未发布，无历史包袱）。
    op.execute("DELETE FROM cross_seed_task")
    op.drop_index("ix_cross_seed_task_source", table_name="cross_seed_task")
    with op.batch_alter_table("cross_seed_task") as batch:
        batch.drop_column("content_fingerprint")
        batch.drop_column("source_group")
        batch.drop_column("source_save_path")
        batch.drop_column("source_torrent_name")
        batch.drop_column("source_torrent_hash")
        batch.drop_column("source_downloader_id")
        batch.drop_column("source_key")

    # ---- 2. 源种子：成员分布 + 首次入库时间 ----
    op.add_column(
        "cross_seed_source",
        sa.Column("member_downloaders", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "cross_seed_source",
        sa.Column("torrent_hashes", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "cross_seed_source",
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE cross_seed_source SET first_seen_at = created_at WHERE first_seen_at IS NULL"
    )
    with op.batch_alter_table("cross_seed_source") as batch:
        batch.alter_column("first_seen_at", nullable=False)
    op.create_index(
        "ix_cross_seed_source_first_seen", "cross_seed_source", ["first_seen_at"], unique=False
    )

    # ---- 3. 扫描任务：记录扫描范围 ----
    op.add_column(
        "cross_seed_scan_job",
        sa.Column("downloader_ids", sa.JSON(), nullable=False, server_default="[]"),
    )

    # ---- 4. 运行记录：归批 + 名称召回预算标记 ----
    op.add_column("cross_seed_run", sa.Column("batch_id", sa.String(length=36), nullable=True))
    op.add_column(
        "cross_seed_run",
        sa.Column("allow_name_search", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_cross_seed_run_batch", "cross_seed_run", ["batch_id"], unique=False)
    op.drop_index("uq_cross_seed_run_window", table_name="cross_seed_run")

    # ---- 5. 批次 / 批次明细 / 辅种账本 ----
    op.create_table(
        "cross_seed_batch",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("trigger_label", sa.String(length=255), nullable=False),
        sa.Column("trigger_kind", sa.String(length=12), nullable=False, server_default="SCHEDULE"),
        sa.Column("schedule_window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("schedule_window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("catch_up_windows", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="RUNNING"),
        sa.Column("phase", sa.String(length=12), nullable=False, server_default="SCAN"),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("downloader_ids", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("target_sites", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("stats", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("skip_reasons", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("cursor", sa.String(length=64), nullable=True),
        sa.Column("result", sa.String(length=24), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_cross_seed_batch_status",
        ),
        sa.CheckConstraint(
            "phase IN ('SCAN', 'DISPATCH', 'EXECUTE', 'DONE')",
            name="ck_cross_seed_batch_phase",
        ),
        sa.CheckConstraint(
            "trigger_kind IN ('MANUAL', 'SCHEDULE', 'CATCH_UP', 'RETRY')",
            name="ck_cross_seed_batch_trigger",
        ),
        sa.ForeignKeyConstraint(["task_id"], ["cross_seed_task.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_cross_seed_batch_idempotency"),
    )
    op.create_index(
        "uq_cross_seed_batch_window",
        "cross_seed_batch",
        ["task_id", "schedule_window_start"],
        unique=True,
        sqlite_where=sa.text("schedule_window_start IS NOT NULL"),
    )
    op.create_index(
        "ix_cross_seed_batch_queue",
        "cross_seed_batch",
        ["status", "finished_at", "claimed_at"],
        unique=False,
    )
    op.create_index(
        "ix_cross_seed_batch_task", "cross_seed_batch", ["task_id", "started_at"], unique=False
    )

    op.create_table(
        "cross_seed_batch_item",
        sa.Column("batch_id", sa.String(length=36), nullable=False),
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False, server_default=""),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(length=12), nullable=False, server_default="PENDING"),
        sa.Column("skip_reason", sa.String(length=24), nullable=False, server_default="NONE"),
        sa.Column("skip_detail", sa.Text(), nullable=True),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('PENDING', 'DISPATCHED', 'DONE', 'SKIPPED')",
            name="ck_cross_seed_batch_item_state",
        ),
        sa.CheckConstraint(
            "skip_reason IN ('NONE', 'NO_FILTER_MATCH', 'ALREADY_SEEDED', 'NOT_NEW', "
            "'NAME_BUDGET', 'ADD_BUDGET', 'SOURCE_BUDGET', 'SOURCE_MISSING')",
            name="ck_cross_seed_batch_item_reason",
        ),
        sa.ForeignKeyConstraint(["batch_id"], ["cross_seed_batch.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("batch_id", "source_key"),
    )
    op.create_index(
        "ix_cross_seed_batch_item_state",
        "cross_seed_batch_item",
        ["batch_id", "state"],
        unique=False,
    )

    op.create_table(
        "cross_seed_source_state",
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("target_site_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="ADDED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_added_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('ADDED', 'EXISTS', 'FAILED')",
            name="ck_cross_seed_source_state_status",
        ),
        sa.PrimaryKeyConstraint("source_key", "target_site_key"),
    )
    op.create_index(
        "ix_cross_seed_source_state_status",
        "cross_seed_source_state",
        ["status", "last_attempt_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_cross_seed_source_state_status", table_name="cross_seed_source_state")
    op.drop_table("cross_seed_source_state")
    op.drop_index("ix_cross_seed_batch_item_state", table_name="cross_seed_batch_item")
    op.drop_table("cross_seed_batch_item")
    op.drop_index("ix_cross_seed_batch_task", table_name="cross_seed_batch")
    op.drop_index("ix_cross_seed_batch_queue", table_name="cross_seed_batch")
    op.drop_index("uq_cross_seed_batch_window", table_name="cross_seed_batch")
    op.drop_table("cross_seed_batch")

    op.create_index(
        "uq_cross_seed_run_window",
        "cross_seed_run",
        ["task_id", "schedule_window_start"],
        unique=True,
        sqlite_where=sa.text("schedule_window_start IS NOT NULL"),
    )
    op.drop_index("ix_cross_seed_run_batch", table_name="cross_seed_run")
    with op.batch_alter_table("cross_seed_run") as batch:
        batch.drop_column("allow_name_search")
        batch.drop_column("batch_id")

    with op.batch_alter_table("cross_seed_scan_job") as batch:
        batch.drop_column("downloader_ids")

    op.drop_index("ix_cross_seed_source_first_seen", table_name="cross_seed_source")
    with op.batch_alter_table("cross_seed_source") as batch:
        batch.drop_column("first_seen_at")
        batch.drop_column("torrent_hashes")
        batch.drop_column("member_downloaders")

    with op.batch_alter_table("cross_seed_task") as batch:
        batch.add_column(
            sa.Column("source_key", sa.String(length=64), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column(
                "source_downloader_id", sa.String(length=36), nullable=False, server_default=""
            )
        )
        batch.add_column(
            sa.Column(
                "source_torrent_hash", sa.String(length=128), nullable=False, server_default=""
            )
        )
        batch.add_column(
            sa.Column("source_torrent_name", sa.Text(), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("source_save_path", sa.Text(), nullable=False, server_default="")
        )
        batch.add_column(sa.Column("source_group", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(
            sa.Column("content_fingerprint", sa.JSON(), nullable=False, server_default="{}")
        )
        batch.drop_column("only_new_since_last_run")
        batch.drop_column("skip_seeded_sites")
        batch.drop_column("max_name_search_per_run")
        batch.drop_column("max_adds_per_run")
        batch.drop_column("max_sources_per_run")
        batch.drop_column("source_filters")
        batch.drop_column("source_downloader_ids")
    op.create_index("ix_cross_seed_task_source", "cross_seed_task", ["source_key"], unique=False)
