"""A qué precio hay que vender lo que está en stock, según el marketplace."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.application.fees import list_fee_schedules
from app.domain.analysis_config import AnalysisConfig
from app.domain.profitability import SellingCosts, min_sale_price
from app.infrastructure.database.models import FeeSchedule, InventoryLot


@dataclass(frozen=True, slots=True)
class SellingOption:
    """Precio mínimo por unidad con una tarifa. ``None`` si la comisión no deja cubrir el coste."""

    fee: FeeSchedule
    break_even_minor: int | None
    target_minor: int | None


def selling_options(
    session: Session,
    lot: InventoryLot,
    *,
    outbound_shipping_minor: int,
    roi_basis_points: int,
    config: AnalysisConfig,
) -> list[SellingOption]:
    """Una opción por tarifa vigente en la moneda del lote, primero la de menor precio mínimo.

    Aplica la misma reserva por devoluciones que las oportunidades.
    """
    options = []
    for fee in list_fee_schedules(session):
        if fee.currency != lot.currency:
            continue
        selling = SellingCosts(
            fee.fee_basis_points, outbound_shipping_minor, fixed_fee_minor=fee.fixed_fee_minor
        )
        break_even, target = (
            min_sale_price(
                lot.unit_cost_basis_minor, selling, roi, config.return_reserve_basis_points
            )
            for roi in (0, roi_basis_points)
        )
        options.append(SellingOption(fee, break_even, target))
    return sorted(options, key=lambda o: (o.break_even_minor is None, o.break_even_minor or 0))


def cheapest_break_even(
    session: Session, lot: InventoryLot, *, config: AnalysisConfig
) -> SellingOption | None:
    """La tarifa que permite vender más barato sin perder, sin contar el envío de salida."""
    options = selling_options(
        session, lot, outbound_shipping_minor=0, roi_basis_points=0, config=config
    )
    return next((o for o in options if o.break_even_minor is not None), None)
