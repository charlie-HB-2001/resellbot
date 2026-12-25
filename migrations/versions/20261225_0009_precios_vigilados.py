"""precios vigilados

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-25 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_watches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Integer(), nullable=False),
        sa.Column("direction", sa.String(length=5), nullable=False),
        sa.Column("target_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("notified_minor", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "direction IN ('below', 'above')", name=op.f("ck_price_watches_direction_valid")
        ),
        sa.CheckConstraint("target_minor > 0", name=op.f("ck_price_watches_target_positive")),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["variants.id"],
            name=op.f("fk_price_watches_variant_id_variants"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_watches")),
    )
    op.create_index(
        "uq_price_watches_variant_direction",
        "price_watches",
        ["variant_id", "direction"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("price_watches")
