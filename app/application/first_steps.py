"""Por dónde va quien empieza: qué pasos del recorrido ya ha hecho."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.domain.models import ObservationType, PurchaseStatus, SaleStatus
from app.infrastructure.database.models import (
    InventoryLot,
    MarketObservation,
    Opportunity,
    Purchase,
    Sale,
    Variant,
)


class FirstStep(StrEnum):
    """En el orden en que se hacen."""

    PRODUCT = "product"
    PRICES = "prices"
    OPPORTUNITY = "opportunity"
    PURCHASE = "purchase"
    RECEIVE = "receive"
    SALE = "sale"
    COLLECT = "collect"


def next_step(session: Session, settings: Settings) -> FirstStep | None:
    """El que sigue al último hecho, o ``None`` si ya se completó el recorrido.

    Un paso posterior hecho da por hechos los anteriores: quien ya compró no vuelve a empezar.
    """
    simulation = settings.simulation_mode
    enough_sales = (
        select(MarketObservation.variant_id)
        .where(
            MarketObservation.observation_type == ObservationType.COMPLETED_SALE.value,
            MarketObservation.discard_reason.is_(None),
        )
        .group_by(MarketObservation.variant_id)
        .having(func.count() >= settings.analysis.min_comparable_sales)
    )
    sales = (
        select(Sale.id)
        .join(Sale.inventory_lot)
        .join(InventoryLot.purchase)
        .where(Purchase.is_simulated == simulation)
    )
    closed = (SaleStatus.CANCELLED.value, SaleStatus.REFUNDED.value)
    done = {
        FirstStep.PRODUCT: select(Variant.id),
        FirstStep.PRICES: enough_sales,
        FirstStep.OPPORTUNITY: select(Opportunity.id),
        FirstStep.PURCHASE: select(Purchase.id).where(
            Purchase.is_simulated == simulation, Purchase.status != PurchaseStatus.CANCELLED.value
        ),
        FirstStep.RECEIVE: select(InventoryLot.id)
        .join(InventoryLot.purchase)
        .where(Purchase.is_simulated == simulation),
        FirstStep.SALE: sales.where(Sale.status.not_in(closed)),
        FirstStep.COLLECT: sales.where(Sale.settled_at.is_not(None)),
    }
    steps = list(FirstStep)
    for position in reversed(range(len(steps))):
        if session.scalar(select(exists(done[steps[position]]))):
            return steps[position + 1] if position + 1 < len(steps) else None
    return steps[0]
