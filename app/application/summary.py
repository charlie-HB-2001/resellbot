"""Resumen de resultados del modo activo.

Lo realizado (ventas cobradas) y lo estimado nunca se suman: son cifras distintas y
se muestran en bloques separados.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.application.inventory import (
    SOLD_STATUSES,
    list_lots,
    list_sales,
    sale_net_revenue,
)
from app.domain.models import Recommendation, ReleaseStatus, SaleStatus, SourceType
from app.domain.money import BASE_CURRENCY
from app.infrastructure.database.models import Drop, InventoryLot, Opportunity, Source


@dataclass(frozen=True, slots=True)
class EstimatedProfit:
    """Beneficio estimado de lo que aún no se ha vendido. Solo en EUR."""

    profit_minor: int
    units: int
    units_without_estimate: int
    oldest_calculation: datetime | None
    uses_demo_data: bool


def estimated_stock_profit(session: Session, *, simulation: bool) -> EstimatedProfit:
    """Ingreso neto estimado menos el coste real de cada unidad en stock.

    Usa el último cálculo con cifras de cada variante y la misma condición. Una
    unidad sin cálculo se cuenta aparte: no se supone ningún beneficio.
    """
    profit = units = missing = 0
    oldest: datetime | None = None
    demo = False
    for lot in list_lots(session, simulation=simulation):
        estimate = latest_estimate(session, lot, simulation=simulation)
        if estimate is None:
            missing += lot.quantity_available
            continue
        net_revenue = estimate.estimated_profit_minor + estimate.estimated_acquisition_cost_minor
        profit += (net_revenue - lot.unit_cost_basis_minor) * lot.quantity_available
        units += lot.quantity_available
        oldest = min(filter(None, (oldest, estimate.calculated_at)))
        demo = demo or estimate.uses_demo_data
    return EstimatedProfit(profit, units, missing, oldest, demo)


def latest_estimate(session: Session, lot: InventoryLot, *, simulation: bool) -> Opportunity | None:
    """Último cálculo con cifras que sirve para valorar un lote en EUR."""
    if lot.currency != BASE_CURRENCY:
        return None
    return _latest_estimate(session, lot.variant_id, lot.condition, simulation)


def _latest_estimate(
    session: Session, variant_id: int, condition: str, simulation: bool
) -> Opportunity | None:
    query = select(Opportunity).where(
        Opportunity.variant_id == variant_id,
        Opportunity.estimated_profit_minor.is_not(None),
        Opportunity.estimated_acquisition_cost_minor.is_not(None),
        Opportunity.calculation_inputs.is_not(None),
        # Sin ventas suficientes, el precio es solo una referencia.
        Opportunity.recommendation != Recommendation.INSUFFICIENT_DATA.value,
    )
    if not simulation:  # los datos ficticios nunca valoran existencias reales
        query = query.where(Opportunity.uses_demo_data.is_(False))
    for opportunity in session.scalars(query.order_by(Opportunity.id.desc())):
        if json.loads(opportunity.calculation_inputs).get("condition") == condition:
            return opportunity
    return None


def pending_sales_profit(session: Session, *, simulation: bool) -> dict[str, int]:
    """Resultado por moneda de lo vendido y aún no cobrado: todavía no es realizado."""
    totals: dict[str, int] = {}
    for sale in list_sales(session, simulation=simulation):
        if SaleStatus(sale.status) in SOLD_STATUSES and sale.settled_at is None:
            result = sale_net_revenue(sale) - (
                sale.inventory_lot.unit_cost_basis_minor * sale.quantity
            )
            totals[sale.currency] = totals.get(sale.currency, 0) + result
    return totals


def upcoming_drops(
    session: Session,
    *,
    within: timedelta | None = None,
    now: datetime | None = None,
    include_rumors: bool = True,
) -> list[Drop]:
    """Lanzamientos futuros con fecha conocida, del más próximo al más lejano."""
    now = now or datetime.now(UTC)
    excluded = [ReleaseStatus.CANCELLED.value, ReleaseStatus.RELEASED.value]
    if not include_rumors:
        excluded.append(ReleaseStatus.RUMOR.value)
    query = (
        select(Drop)
        .join(Source)
        .where(
            # Sin hora conocida cuenta como próximo hasta que acaba el día.
            or_(
                Drop.release_at >= now,
                and_(Drop.release_time_known.is_(False), Drop.release_at > now - timedelta(days=1)),
            ),
            Drop.release_status.not_in(excluded),
            Source.source_type != SourceType.DEMO.value,
        )
    )
    if within is not None:
        query = query.where(Drop.release_at <= now + within)
    return list(session.scalars(query.order_by(Drop.release_at, Drop.id)))
