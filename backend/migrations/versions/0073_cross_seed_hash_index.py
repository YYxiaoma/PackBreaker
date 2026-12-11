"""跨站辅种：批量 hash 索引（IYUU）。

关键词搜索在 1000+ 源、单站几十秒的量级下不可行，索引层把「hash → 站点
种子 id」的查询合并成批量请求。命中只是线索，仍需取种做 Piece/文件校验，
因此三张表分别是：供给方与凭证引用、命中缓存（含负缓存与失效标记）、
批量查询审计。``site_pieces_hash_capability`` 已在 0068 建过，这里不再重复。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0073_cross_seed_hash_index"
down_revision: str | None = "0072_cross_seed_catch_up"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cross_seed_index_provider",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("site_key", sa.String(length=64), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("secret_id", sa.String(length=36), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="DISABLED"),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requests_today", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("quota_day", sa.String(length=10), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_detail", sa.Text(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('IYUU', 'SITE_API')", name="ck_cross_seed_index_kind"),
        sa.CheckConstraint(
            "status IN ('ENABLED', 'DISABLED', 'COOLDOWN', 'ERROR')",
            name="ck_cross_seed_index_status",
        ),
        sa.UniqueConstraint("kind", "site_key", name="uq_cross_seed_index_provider"),
    )
    op.create_index("ix_cross_seed_index_status", "cross_seed_index_provider", ["status"])

    op.create_table(
        "cross_seed_hash_hit",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("provider_id", sa.String(length=36), nullable=False),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("site_key", sa.String(length=64), nullable=False),
        sa.Column("remote_torrent_id", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("info_hash", sa.String(length=128), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="VALID"),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('VALID', 'MISS', 'INVALID', 'SITE_DELETED')",
            name="ck_cross_seed_hash_hit_state",
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["cross_seed_index_provider.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "source_hash",
            "provider_id",
            "site_key",
            "remote_torrent_id",
            name="uq_cross_seed_hash_hit",
        ),
    )
    op.create_index(
        "ix_cross_seed_hash_hit_lookup",
        "cross_seed_hash_hit",
        ["source_hash", "expires_at"],
    )

    op.create_table(
        "cross_seed_hash_query",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("provider_id", sa.String(length=36), nullable=True),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("hash_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["cross_seed_index_provider.id"],
            ondelete="SET NULL",
        ),
    )
    op.create_index(
        "ix_cross_seed_hash_query_provider",
        "cross_seed_hash_query",
        ["provider_id", "started_at"],
    )
    op.create_index("ix_cross_seed_hash_query_started", "cross_seed_hash_query", ["started_at"])


def downgrade() -> None:
    op.drop_index("ix_cross_seed_hash_query_started", table_name="cross_seed_hash_query")
    op.drop_index("ix_cross_seed_hash_query_provider", table_name="cross_seed_hash_query")
    op.drop_table("cross_seed_hash_query")
    op.drop_index("ix_cross_seed_hash_hit_lookup", table_name="cross_seed_hash_hit")
    op.drop_table("cross_seed_hash_hit")
    op.drop_index("ix_cross_seed_index_status", table_name="cross_seed_index_provider")
    op.drop_table("cross_seed_index_provider")
