"""Cuentas rápidas de una compra con un precio de venta supuesto. No guarda nada."""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy.orm import Session

from app.application.fees import list_fee_schedules
from app.domain.analysis_config import AnalysisConfig
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitEstimate,
    SellingCosts,
    estimate_profit,
    max_unit_price,
)


@dataclass(frozen=True, slots=True)
class Quote:
    """El resultado con una comisión. Sin precio de compra no hay beneficio, pero sí topes."""

    name: str
    estimate: ProfitEstimate
    break_even_minor: int | None  # lo máximo que se puede pagar sin perder
    target_minor: int | None  # ...y logrando el ROI pedido


def quote_sale(
    session: Session,
    *,
    sale_price_minor: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    roi_basis_points: int,
    config: AnalysisConfig,
) -> list[Quote]:
    """Una fila por tarifa vigente en EUR y otra con la comisión a mano, si se indica.

    De más a menos ingreso neto. Aplica la misma reserva por devoluciones que las oportunidades.
    """
    options = [
        (
            f"{fee.marketplace} ({fee.region})",
            replace(
                selling,
                fee_basis_points=fee.fee_basis_points,
                fixed_fee_minor=fee.fixed_fee_minor,
            ),
        )
        for fee in list_fee_schedules(session)
        if fee.currency == BASE_CURRENCY
    ]
    if selling.fee_basis_points is not None:
        options.append(("Comisión a mano", selling))
    quotes = []
    for name, costs in options:
        estimate = estimate_profit(
            sale_price_minor, acquisition, costs, config.return_reserve_basis_points
        )
        quotes.append(
            Quote(
                name,
                estimate,
                max_unit_price(estimate, acquisition),
                max_unit_price(estimate, acquisition, roi_basis_points),
            )
        )
    return sorted(quotes, key=lambda q: -(q.estimate.net_revenue_minor or 0))
