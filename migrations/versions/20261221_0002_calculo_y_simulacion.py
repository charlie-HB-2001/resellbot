"""entradas de cálculo, alertas y modo simulación

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21 20:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Añade columnas sin recrear tablas; las compras previas cuentan como reales."""
    op.add_column("opportunities", sa.Column("calculation_inputs", sa.Text(), nullable=True))
    op.add_column(
        "opportunities",
        sa.Column("uses_demo_data", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("opportunities", sa.Column("alerted_at", sa.DateTime(), nullable=True))
    op.add_column(
        "purchases",
        sa.Column("is_simulated", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """Quita las columnas con DROP COLUMN nativo para no recrear tablas con claves foráneas."""
    op.drop_column("purchases", "is_simulated")
    op.drop_column("opportunities", "alerted_at")
    op.drop_column("opportunities", "uses_demo_data")
    op.drop_column("opportunities", "calculation_inputs")
