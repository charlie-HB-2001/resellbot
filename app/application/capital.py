"""Capital comprometido y límites de compra del modo activo.

Comprometido = pedidos sin recibir + coste de las unidades en stock + coste de las
unidades vendidas y aún no cobradas. Solo se suman importes en EUR: no hay tipos de
cambio, así que otras monedas se señalan aparte.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.application.errors import ConflictError
from app.domain.capital import CapitalLimits, CapitalStatus, LimitCheck, check_purchase
from app.domain.models import Confidence, PurchaseStatus, SaleStatus
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import AcquisitionCosts
from app.infrastructure.database.models import InventoryLot, Opportunity, Purchase, Variant

# Una compra planeada no compromete dinero; una cancelada o devuelta, tampoco.
IN_TRANSIT = (PurchaseStatus.ORDERED.value, PurchaseStatus.SHIPPED.value)
COMMITTING_STATUSES = frozenset(
    {PurchaseStatus.ORDERED, PurchaseStatus.SHIPPED, PurchaseStatus.RECEIVED}
)


class LimitExceededError(ConflictError):
    """La compra supera un límite de capital y no se ha confirmado."""


def purchase_total_cost(purchase: Purchase) -> int:
    return AcquisitionCosts(
        unit_price_minor=purchase.unit_purchase_price_minor,
        inbound_shipping_minor=purchase.inbound_shipping_minor,
        taxes_minor=purchase.taxes_minor,
        other_costs_minor=purchase.other_costs_minor,
        quantity=purchase.quantity,
    ).total_minor


def uncollected_units(lot: InventoryLot) -> int:
    """Unidades cuyo dinero sigue inmovilizado: en stock o vendidas sin cobrar."""
    pending = sum(
        sale.quantity
        for sale in lot.sales
        if sale.status == SaleStatus.SOLD_PENDING.value
        or (sale.status == SaleStatus.COMPLETED.value and sale.settled_at is None)
    )
    return lot.quantity_available + pending


def capital_status(session: Session, limits: CapitalLimits, *, simulation: bool) -> CapitalStatus:
    purchases = session.scalars(
        select(Purchase)
        .options(selectinload(Purchase.lots).selectinload(InventoryLot.sales))
        .where(
            Purchase.is_simulated == simulation,
            Purchase.status.in_([s.value for s in COMMITTING_STATUSES]),
        )
    ).all()
    committed: dict[str, int] = {}
    for purchase in purchases:
        if purchase.status in IN_TRANSIT:
            cost = purchase_total_cost(purchase)
        else:
            cost = sum(lot.unit_cost_basis_minor * uncollected_units(lot) for lot in purchase.lots)
        committed[purchase.currency] = committed.get(purchase.currency, 0) + cost
    others = tuple(sorted(c for c, cost in committed.items() if c != BASE_CURRENCY and cost))
    return CapitalStatus(committed.get(BASE_CURRENCY, 0), limits, others)


def _units_of_product(session: Session, product_id: int, *, simulation: bool) -> int:
    """Unidades en stock y en camino, sumando todas las tallas."""
    in_transit = session.scalars(
        select(Purchase.quantity)
        .join(Variant)
        .where(
            Variant.product_id == product_id,
            Purchase.is_simulated == simulation,
            Purchase.status.in_(IN_TRANSIT),
        )
    )
    in_stock = session.scalars(
        select(InventoryLot.quantity_available)
        .join(Purchase, InventoryLot.purchase_id == Purchase.id)
        .join(Variant, InventoryLot.variant_id == Variant.id)
        .where(Variant.product_id == product_id, Purchase.is_simulated == simulation)
    )
    return sum(in_transit) + sum(in_stock)


def check_limits(
    session: Session,
    limits: CapitalLimits,
    *,
    variant: Variant,
    quantity: int,
    cost_minor: int,
    currency: str,
    simulation: bool,
    opportunity_id: int | None = None,
) -> LimitCheck:
    """Compara una compra aún no comprometida con los límites configurados."""
    query = select(Opportunity).where(Opportunity.variant_id == variant.id)
    if opportunity_id is not None:
        query = query.where(Opportunity.id == opportunity_id)
    estimate = session.scalar(query.order_by(Opportunity.id.desc()).limit(1))
    units = _units_of_product(session, variant.product_id, simulation=simulation)
    return check_purchase(
        capital_status(session, limits, simulation=simulation),
        cost_minor=cost_minor,
        currency=currency,
        units_after=units + quantity,
        estimated_profit_minor=estimate.estimated_profit_minor if estimate else None,
        confidence=Confidence(estimate.confidence) if estimate and estimate.confidence else None,
    )
