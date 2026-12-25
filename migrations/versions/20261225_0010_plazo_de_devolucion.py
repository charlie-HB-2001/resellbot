"""plazo de devolución a la tienda

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-25 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Las compras guardadas quedan sin plazo: no se sabe cuál tenían."""
    op.add_column("purchases", sa.Column("return_by_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("purchases", "return_by_at")
