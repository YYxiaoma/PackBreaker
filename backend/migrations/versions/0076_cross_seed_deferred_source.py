"""跨站辅种：因名称召回预算被拒的源需要补跑。

试算/批次为了控站台请求，给名称召回设了批次级预算；预算用尽时源仍会派发，
但只走索引/已知映射（allow_name_search=False）。这类源如果没有候选，会被标成
SKIPPED；在「只跑新增」模式下它们不会再进入后续批次，等于永远错过辅种。
本迁移给 ``cross_seed_source`` 加 ``deferred_at`` 标记，派发时据此把它们重新捡起。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0076_cross_seed_deferred_source"
down_revision: str | None = "0075_cross_seed_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cross_seed_source",
        sa.Column("deferred_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("cross_seed_source") as batch:
        batch.drop_column("deferred_at")
