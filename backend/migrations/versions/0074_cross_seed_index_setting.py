"""跨站辅种：索引配置单例（IYUU 凭证 + 分批刷新进度）。

Token 由 ``SecretStore`` 加密后只存引用，接口只暴露「是否已配置」。刷新进度
（cursor / processed / total / round 起点）落库，分批全量刷新才能跨重启续跑。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0074_cross_seed_index_setting"
down_revision: str | None = "0073_cross_seed_hash_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cross_seed_index_setting",
        sa.Column("id", sa.String(length=16), primary_key=True, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("token_secret_id", sa.String(length=36), nullable=True),
        sa.Column(
            "base_url",
            sa.Text(),
            nullable=False,
            server_default="https://2025.iyuu.cn",
        ),
        sa.Column("batch_size", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("sid_map", sa.JSON(), nullable=False),
        sa.Column(
            "auto_refresh_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("refresh_interval_minutes", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("refresh_batch_size", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("refresh_cursor", sa.String(length=64), nullable=True),
        sa.Column("refresh_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("refresh_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("refresh_round_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_last_result", sa.JSON(), nullable=False),
        sa.Column(
            "connection_status", sa.String(length=16), nullable=False, server_default="UNTESTED"
        ),
        sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 'default'", name="ck_cross_seed_index_setting_singleton"),
        sa.CheckConstraint(
            "batch_size BETWEEN 1 AND 200", name="ck_cross_seed_index_setting_batch_size"
        ),
        sa.CheckConstraint(
            "refresh_batch_size BETWEEN 1 AND 2000",
            name="ck_cross_seed_index_setting_refresh_batch_size",
        ),
        sa.CheckConstraint(
            "refresh_interval_minutes BETWEEN 5 AND 1440",
            name="ck_cross_seed_index_setting_refresh_interval",
        ),
        sa.CheckConstraint(
            "connection_status IN ('UNTESTED', 'OK', 'FAILED')",
            name="ck_cross_seed_index_setting_connection_status",
        ),
        sa.CheckConstraint(
            "refresh_processed >= 0 AND refresh_total >= 0",
            name="ck_cross_seed_index_setting_refresh_counts",
        ),
        sa.CheckConstraint("version >= 1", name="ck_cross_seed_index_setting_version"),
        sa.ForeignKeyConstraint(
            ["token_secret_id"],
            ["secret.id"],
            name="fk_cross_seed_index_setting_token_secret",
            ondelete="SET NULL",
        ),
    )


def downgrade() -> None:
    op.drop_table("cross_seed_index_setting")
