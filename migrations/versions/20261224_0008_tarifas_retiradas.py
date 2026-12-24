"""tarifas retiradas

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-24 22:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("fee_schedules", sa.Column("retired_at", sa.DateTime()))


def downgrade() -> None:
    op.drop_column("fee_schedules", "retired_at")
