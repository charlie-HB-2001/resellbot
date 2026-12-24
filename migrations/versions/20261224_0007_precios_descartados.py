"""precios descartados

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-24 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("market_observations", sa.Column("discard_reason", sa.String(200)))


def downgrade() -> None:
    op.drop_column("market_observations", "discard_reason")
