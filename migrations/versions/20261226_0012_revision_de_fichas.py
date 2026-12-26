"""revision de fichas

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26 22:47:48.743492

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("own_sheets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("reviewed_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("review_sale_minor", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("review_note", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("own_sheets", schema=None) as batch_op:
        batch_op.drop_column("review_note")
        batch_op.drop_column("review_sale_minor")
        batch_op.drop_column("reviewed_at")
