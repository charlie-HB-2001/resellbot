"""errores clasificados, suspensión de fuentes y estimación de cada compra

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21 23:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Añade columnas sin recrear tablas: los datos existentes no se tocan."""
    op.add_column("task_runs", sa.Column("error_kind", sa.String(length=20), nullable=True))
    op.add_column(
        "purchases",
        sa.Column("opportunity_id", sa.Integer(), sa.ForeignKey("opportunities.id"), nullable=True),
        inline_references=True,
    )
    op.add_column("sources", sa.Column("last_error_kind", sa.String(length=20), nullable=True))
    op.add_column(
        "sources",
        sa.Column(
            "consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
    )
    op.add_column("sources", sa.Column("suspended_at", sa.DateTime(), nullable=True))
    op.add_column("sources", sa.Column("suspended_until", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Solo se pierde con qué oportunidad se hizo cada compra; las compras se conservan."""
    for name in ("suspended_until", "suspended_at", "consecutive_failures", "last_error_kind"):
        op.drop_column("sources", name)
    op.drop_column("purchases", "opportunity_id")
    op.drop_column("task_runs", "error_kind")
