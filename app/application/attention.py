"""Lo que espera a que el usuario haga algo: pedidos, cobros y stock parados."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.application.capital import IN_TRANSIT
from app.application.inventory import SOLD_STATUSES, list_lots, list_sales
from app.application.price_watches import watch_states
from app.application.products import variant_label
from app.config import Settings
from app.domain.models import RecordType, SaleStatus
from app.domain.money import Money
from app.infrastructure.database.models import OperationChange, Purchase, Variant

UNPAID_AFTER = timedelta(days=14)
OLD_STOCK_AFTER = timedelta(days=90)


@dataclass(frozen=True, slots=True)
class AttentionItem:
    text: str
    page: str  # página del panel donde se resuelve


def stale_orders(
    session: Session, *, older_than: timedelta, simulation: bool, now: datetime
) -> list[tuple[Purchase, datetime]]:
    """Pedidos sin recibir y sin cambios recientes, con la fecha de su último cambio."""
    last_change = dict(
        session.execute(
            select(OperationChange.record_id, func.max(OperationChange.changed_at))
            .where(OperationChange.record_type == RecordType.PURCHASE.value)
            .group_by(OperationChange.record_id)
        ).all()
    )
    purchases = session.scalars(
        select(Purchase)
        .options(joinedload(Purchase.variant).joinedload(Variant.product))
        .where(Purchase.is_simulated == simulation, Purchase.status.in_(IN_TRANSIT))
        .order_by(Purchase.id)
    )
    found = []
    for purchase in purchases:
        updated = max(filter(None, (purchase.purchase_at, last_change.get(purchase.id))))
        if updated <= now - older_than:
            found.append((purchase, updated))
    return found


def attention_items(session: Session, settings: Settings, now: datetime) -> list[AttentionItem]:
    """Avisos del modo activo. Vacío si no hay nada parado. Lo que no tiene fecha no se cuenta."""
    simulation = settings.simulation_mode
    orders = stale_orders(session, older_than=settings.stale_order, simulation=simulation, now=now)
    unpaid = [
        sale
        for sale in list_sales(session, simulation=simulation)
        if SaleStatus(sale.status) in SOLD_STATUSES
        and sale.settled_at is None
        and sale.sold_at is not None
        and sale.sold_at <= now - UNPAID_AFTER
    ]
    old_units = sum(
        lot.quantity_available
        for lot in list_lots(session, simulation=simulation)
        if lot.purchase.purchase_at and lot.purchase.purchase_at < now - OLD_STOCK_AFTER
    )
    found = (
        (len(orders), f"Pedidos sin novedades desde hace {settings.stale_order_days} días o más"),
        (len(unpaid), f"Ventas sin cobrar desde hace {UNPAID_AFTER.days} días o más"),
        (old_units, f"Unidades sin vender compradas hace más de {OLD_STOCK_AFTER.days} días"),
    )
    pages = ("Operaciones", "Operaciones", "Inventario")
    reached = [
        AttentionItem(
            f"Ha llegado al precio que esperabas: {variant_label(state.watch.variant)}, "
            f"{Money(state.best.price_minor, state.best.currency)} en {state.best.source.name}",
            "Producto",
        )
        for state in watch_states(session, now)
        if state.reached
    ]
    return reached + [
        AttentionItem(f"{text}: {count}", page)
        for (count, text), page in zip(found, pages, strict=True)
        if count
    ]
