"""新手引导偏好单例（漫游已读版本 + 上手清单收起/隐藏）。

只存界面偏好与引导版本号；上手清单的完成度始终由真实业务数据实时派生，
不落库。无记录时接口返回默认值，首次写入时创建单例行。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0077_onboarding_preference"
down_revision: str | None = "0076_cross_seed_deferred_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "onboarding_preference",
        sa.Column("id", sa.String(length=16), primary_key=True, nullable=False),
        sa.Column("tour_seen_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("checklist_collapsed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("checklist_hidden", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 'default'", name="ck_onboarding_preference_singleton"),
        sa.CheckConstraint(
            "tour_seen_version >= 0",
            name="ck_onboarding_preference_tour_seen_version",
        ),
        sa.CheckConstraint("version >= 1", name="ck_onboarding_preference_version"),
    )


def downgrade() -> None:
    op.drop_table("onboarding_preference")
