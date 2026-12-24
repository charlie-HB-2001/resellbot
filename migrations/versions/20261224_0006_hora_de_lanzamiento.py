"""lanzamientos con fecha conocida y hora por confirmar

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-24 20:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Los lanzamientos guardados conservan su hora: no se sabe cuáles no la tenían."""
    op.add_column(
        "drops",
        sa.Column("release_time_known", sa.Boolean(), server_default=sa.text("1"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("drops", "release_time_known")
