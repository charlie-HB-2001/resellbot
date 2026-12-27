"""Cuentas rápidas de una compra con un precio de venta supuesto. No guarda nada."""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy.orm import Session

from app.application.fees import KNOWN_REGION, list_fee_schedules, missing_known_fees
from app.domain.analysis_config import AnalysisConfig
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitEstimate,
    SellingCosts,
    estimate_profit,
    max_unit_price,
)

BY_HAND = "Comisión a mano"


@dataclass(frozen=True, slots=True)
class Quote:
    """El resultado con una comisión. Sin precio de compra no hay beneficio, pero sí topes."""

    name: str
    estimate: ProfitEstimate
    break_even_minor: int | None  # lo máximo que se puede pagar sin perder
    target_minor: int | None  # ...y logrando el ROI pedido


@dataclass(frozen=True, slots=True)
class Platform:
    """Una comisión con la que se puede hacer la cuenta."""

    marketplace: str
    region: str
    fee_basis_points: int
    fixed_fee_minor: int
    is_known: bool = False  # ``True`` si el usuario no la ha guardado: viene con la aplicación

    @property
    def name(self) -> str:
        return f"{self.marketplace} ({self.region})"


def platforms(session: Session, *, include_known: bool = False) -> list[Platform]:
    """Las tarifas vigentes en EUR y, con ``include_known``, las conocidas que no se guardaron."""
    found = [
        Platform(fee.marketplace, fee.region, fee.fee_basis_points, fee.fixed_fee_minor)
        for fee in list_fee_schedules(session)
        if fee.currency == BASE_CURRENCY
    ]
    if include_known:
        found += [
            Platform(
                fee.marketplace,
                KNOWN_REGION,
                fee.fee_basis_points,
                fee.fixed_fee_minor,
                is_known=True,
            )
            for fee in missing_known_fees(session)
        ]
    return found


def quote_sale(
    session: Session,
    *,
    sale_price_minor: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    roi_basis_points: int,
    config: AnalysisConfig,
    include_known: bool = False,
) -> list[Quote]:
    """Una fila por cada una de ``platforms`` y otra con la comisión a mano, si se indica.

    De más a menos ingreso neto. Aplica la misma reserva por devoluciones que las oportunidades.
    """
    options = [
        (
            platform.name,
            replace(
                selling,
                fee_basis_points=platform.fee_basis_points,
                fixed_fee_minor=platform.fixed_fee_minor,
            ),
        )
        for platform in platforms(session, include_known=include_known)
    ]
    if selling.fee_basis_points is not None:
        options.append((BY_HAND, selling))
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
