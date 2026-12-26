"""fichas propias

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-26 22:44:22.168880

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "own_sheets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("sku", sa.String(length=60), nullable=True),
        sa.Column("sizes", sa.String(length=120), nullable=False),
        sa.Column("shop", sa.String(length=80), nullable=False),
        sa.Column("shop_url", sa.String(length=1000), nullable=False),
        sa.Column("is_affiliate", sa.Boolean(), nullable=False),
        sa.Column("shop_minor", sa.BigInteger(), nullable=False),
        sa.Column("inbound_minor", sa.BigInteger(), nullable=False),
        sa.Column("usual_sale_minor", sa.BigInteger(), nullable=False),
        sa.Column("low_sale_minor", sa.BigInteger(), nullable=False),
        sa.Column("marketplace", sa.String(length=60), nullable=False),
        sa.Column("fee_basis_points", sa.Integer(), nullable=False),
        sa.Column("outbound_minor", sa.BigInteger(), nullable=False),
        sa.Column("reserve_basis_points", sa.Integer(), nullable=False),
        sa.Column("risk", sa.String(length=300), nullable=False),
        sa.Column("exit_plan", sa.String(length=300), nullable=False),
        sa.Column("return_by_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "fee_basis_points BETWEEN 0 AND 10000", name=op.f("ck_own_sheets_fee_valid")
        ),
        sa.CheckConstraint("inbound_minor >= 0", name=op.f("ck_own_sheets_inbound_non_negative")),
        sa.CheckConstraint("low_sale_minor > 0", name=op.f("ck_own_sheets_low_sale_positive")),
        sa.CheckConstraint("outbound_minor >= 0", name=op.f("ck_own_sheets_outbound_non_negative")),
        sa.CheckConstraint(
            "reserve_basis_points BETWEEN 0 AND 10000", name=op.f("ck_own_sheets_reserve_valid")
        ),
        sa.CheckConstraint("shop_minor > 0", name=op.f("ck_own_sheets_shop_positive")),
        sa.CheckConstraint(
            "usual_sale_minor >= low_sale_minor", name=op.f("ck_own_sheets_sales_in_order")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_own_sheets")),
    )
    with op.batch_alter_table("own_sheets", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_own_sheets_created_at"), ["created_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("own_sheets", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_own_sheets_created_at"))

    op.drop_table("own_sheets")
