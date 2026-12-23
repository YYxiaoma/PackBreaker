"""发种审核通过快照：固定条目通过时的字段与截图，允许部分通过后继续编辑草稿。

Revision ID: 0080_publish_approved_snapshot
Revises: 0079_ptnexus_site_capacity
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0080_publish_approved_snapshot"
down_revision: str | None = "0079_ptnexus_site_capacity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "publish_item",
        sa.Column(
            "approved_snapshot",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("publish_item") as batch:
        batch.drop_column("approved_snapshot")
