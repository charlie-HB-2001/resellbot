"""motor de análisis: tarifas, datos insuficientes y fecha de registro

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ESTIMATES = (
    ("estimated_sale_price_minor", sa.BigInteger()),
    ("estimated_fees_minor", sa.BigInteger()),
    ("estimated_shipping_minor", sa.BigInteger()),
    ("estimated_other_costs_minor", sa.BigInteger()),
    ("estimated_profit_minor", sa.BigInteger()),
    ("estimated_roi_basis_points", sa.Integer()),
)
NON_NEGATIVE = "estimated_sale_price_minor >= 0 AND estimated_fees_minor >= 0 AND estimated_shipping_minor >= 0 AND estimated_other_costs_minor >= 0"

ESTIMATES_CHECK = "ck_opportunities_estimates_non_negative"
RECOMMENDATION_CHECK = "ck_opportunities_recommendation_valid"


def upgrade() -> None:
    op.create_table(
        "fee_schedules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("marketplace", sa.String(length=100), nullable=False),
        sa.Column("region", sa.String(length=32), nullable=False),
        sa.Column("fee_basis_points", sa.Integer(), nullable=False),
        sa.Column("fixed_fee_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "length(trim(marketplace)) > 0", name=op.f("ck_fee_schedules_marketplace_not_empty")
        ),
        sa.CheckConstraint(
            "length(trim(region)) > 0", name=op.f("ck_fee_schedules_region_not_empty")
        ),
        sa.CheckConstraint(
            "fee_basis_points >= 0 AND fee_basis_points <= 10000 AND fixed_fee_minor >= 0",
            name=op.f("ck_fee_schedules_fees_range"),
        ),
        sa.CheckConstraint(
            "length(currency) = 3 AND currency = upper(currency)",
            name=op.f("ck_fee_schedules_currency_iso"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fee_schedules")),
    )
    op.create_index(
        "ix_fee_schedules_marketplace_region", "fee_schedules", ["marketplace", "region"]
    )
    op.add_column("market_observations", sa.Column("recorded_at", sa.DateTime(), nullable=True))

    # Ninguna tabla apunta a opportunities, así que recrearla no afecta a otras.
    # Alembic conserva las demás restricciones CHECK al recrearla.
    with op.batch_alter_table("opportunities", recreate="always") as batch_op:
        batch_op.drop_constraint(batch_op.f(ESTIMATES_CHECK), type_="check")
        for name, type_ in ESTIMATES:
            batch_op.alter_column(name, existing_type=type_, nullable=True)
        batch_op.add_column(
            sa.Column("estimated_return_reserve_minor", sa.BigInteger(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("estimated_acquisition_cost_minor", sa.BigInteger(), nullable=True)
        )
        batch_op.add_column(sa.Column("recommendation", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("calculation_result", sa.Text(), nullable=True))
        batch_op.create_check_constraint(
            batch_op.f(ESTIMATES_CHECK),
            f"{NON_NEGATIVE} AND estimated_return_reserve_minor >= 0 AND estimated_acquisition_cost_minor >= 0",
        )
        batch_op.create_check_constraint(
            batch_op.f(RECOMMENDATION_CHECK),
            "recommendation IS NULL OR recommendation IN ('review', 'watch', 'discard', 'insufficient_data')",
        )
    # Los cálculos anteriores llevaban el coste implícito en sus cifras.
    op.execute(
        "UPDATE opportunities SET estimated_acquisition_cost_minor = estimated_sale_price_minor "
        "- estimated_fees_minor - estimated_shipping_minor - estimated_other_costs_minor "
        "- estimated_profit_minor "
        "WHERE estimated_sale_price_minor - estimated_fees_minor - estimated_shipping_minor "
        "- estimated_other_costs_minor - estimated_profit_minor >= 0"
    )


def downgrade() -> None:
    """Se niega si hay cálculos sin cifras: el esquema anterior no puede guardarlos."""
    missing = " OR ".join(f"{name} IS NULL" for name, _ in ESTIMATES)
    count = op.get_bind().scalar(sa.text(f"SELECT count(*) FROM opportunities WHERE {missing}"))
    if count:
        raise RuntimeError(
            f"Hay {count} oportunidades con datos insuficientes que se perderían; "
            "restaura una copia de seguridad anterior a la migración 0003"
        )
    with op.batch_alter_table("opportunities", recreate="always") as batch_op:
        batch_op.drop_constraint(batch_op.f(RECOMMENDATION_CHECK), type_="check")
        batch_op.drop_constraint(batch_op.f(ESTIMATES_CHECK), type_="check")
        batch_op.drop_column("calculation_result")
        batch_op.drop_column("recommendation")
        batch_op.drop_column("estimated_acquisition_cost_minor")
        batch_op.drop_column("estimated_return_reserve_minor")
        for name, type_ in ESTIMATES:
            batch_op.alter_column(name, existing_type=type_, nullable=False)
        batch_op.create_check_constraint(batch_op.f(ESTIMATES_CHECK), NON_NEGATIVE)
    op.drop_column("market_observations", "recorded_at")
    op.drop_index("ix_fee_schedules_marketplace_region", table_name="fee_schedules")
    op.drop_table("fee_schedules")
