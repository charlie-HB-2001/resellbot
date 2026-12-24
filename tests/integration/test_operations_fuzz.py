"""Operaciones al azar, con semillas fijas: el stock y el dinero siempre deben cuadrar."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from app.application import inventory
from app.application.capital import capital_status
from app.application.errors import ApplicationError
from app.application.results import monthly_results
from app.domain.capital import CapitalLimits
from app.domain.models import PurchaseStatus, SaleStatus
from app.infrastructure.database.models import Product, Variant

SOLD = {SaleStatus.SOLD_PENDING.value, SaleStatus.COMPLETED.value}
# Se vende más de lo que se avanza: si no, casi todo acaba devuelto sin venderse.
ACTIONS = ("buy", "buy", "advance", "fix_buy", "sell", "sell", "sell", "sale", "sale", "fix_sale")
TRANSIT = {PurchaseStatus.ORDERED.value, PurchaseStatus.SHIPPED.value}


def _next_status(rng: random.Random, current: str, transitions: dict):
    """Casi siempre un cambio permitido; a veces uno cualquiera, que debe rechazarse."""
    statuses = list(transitions)
    allowed = [s for s in statuses if s in transitions[type(statuses[0])(current)]]
    return rng.choice(allowed if allowed and rng.random() < 0.9 else statuses)


def _random_step(session: Session, rng: random.Random, variant_id: int, now: datetime) -> str:
    """Una operación cualquiera, permitida o no. Devuelve cuál fue."""
    past = now - timedelta(days=rng.randint(0, 200))
    purchases = inventory.list_purchases(session, simulation=True)
    lots = [lot for purchase in purchases for lot in purchase.lots]
    sales = inventory.list_sales(session, simulation=True)
    action = rng.choice(
        ("buy", "advance", "advance", "fix_buy", "sell", "sale", "sale", "fix_sale")
    )
    if action == "buy":
        inventory.create_purchase(
            session,
            variant_id=variant_id,
            quantity=rng.randint(1, 5),
            unit_purchase_price_minor=rng.randint(0, 20000),
            inbound_shipping_minor=rng.randint(0, 999),
            status=rng.choice((PurchaseStatus.PLANNED, PurchaseStatus.RECEIVED)),
            simulation=True,
        )
    elif action == "advance" and purchases:
        purchase = rng.choice(purchases)
        status = _next_status(rng, purchase.status, inventory.PURCHASE_TRANSITIONS)
        inventory.change_purchase_status(session, purchase.id, status, simulation=True)
    elif action == "fix_buy" and purchases:
        changes = rng.choice(({"quantity": rng.randint(1, 5)}, {"taxes_minor": rng.randint(0, 99)}))
        inventory.correct_purchase(
            session, rng.choice(purchases).id, changes, reason="errata", simulation=True
        )
    elif action == "sell" and lots:
        inventory.create_sale(
            session,
            inventory_lot_id=rng.choice(lots).id,
            quantity=rng.randint(1, 3),
            gross_sale_minor=rng.randint(0, 30000),
            platform_fee_minor=rng.randint(0, 900),
            status=rng.choice((SaleStatus.LISTED, SaleStatus.SOLD_PENDING, SaleStatus.COMPLETED)),
            sold_at=past,
            simulation=True,
        )
    elif action == "sale" and sales:
        sale = rng.choice(sales)
        changes = {"status": _next_status(rng, sale.status, inventory.SALE_TRANSITIONS)}
        if changes["status"] is SaleStatus.REFUNDED:
            changes["refund_minor"] = rng.randint(0, sale.gross_sale_minor)
        elif changes["status"] is SaleStatus.COMPLETED:
            changes["settled_at"] = rng.choice((None, now))
        inventory.update_sale(
            session,
            sale.id,
            changes,
            simulation=True,
            restock=changes["status"] is SaleStatus.REFUNDED and rng.random() < 0.5,
        )
    elif action == "fix_sale" and sales:
        inventory.correct_sale(
            session,
            rng.choice(sales).id,
            {"gross_sale_minor": rng.randint(0, 30000)},
            reason="errata",
            simulation=True,
        )
    return action


def _check_books(session: Session) -> None:
    purchases = inventory.list_purchases(session, simulation=True)
    committed = 0
    for purchase in purchases:
        total = inventory.purchase_total_cost(purchase)
        if purchase.status in TRANSIT:
            committed += total
        if purchase.status != PurchaseStatus.RECEIVED.value:
            assert sum(lot.quantity_available for lot in purchase.lots) == 0
            continue
        assert sum(lot.quantity_acquired for lot in purchase.lots) == purchase.quantity
        costs = (lot.unit_cost_basis_minor * lot.quantity_acquired for lot in purchase.lots)
        assert sum(costs) == total
        for lot in purchase.lots:
            sold = sum(s.quantity for s in lot.sales if s.status in SOLD)
            refunded = sum(s.quantity for s in lot.sales if s.status == SaleStatus.REFUNDED.value)
            missing = lot.quantity_acquired - lot.quantity_available - sold
            assert 0 <= missing <= refunded
            unpaid = sum(s.quantity for s in lot.sales if s.status in SOLD and s.settled_at is None)
            committed += (lot.quantity_available + unpaid) * lot.unit_cost_basis_minor
    status = capital_status(session, CapitalLimits(), simulation=True)
    assert status.committed_minor == committed
    months = monthly_results(session, simulation=True, timezone=ZoneInfo("Europe/Madrid"))
    summary = inventory.inventory_summary(session, simulation=True)
    assert sum(m.profit_minor for m in months) == sum(s.realized_profit_minor for s in summary)
    for month in months:
        costs = month.selling_costs_minor + month.units_cost_minor
        assert month.gross_minor - costs == month.profit_minor


@pytest.mark.parametrize("seed", range(6))
def test_random_operations_always_balance(session: Session, seed: int) -> None:
    rng, now, done = random.Random(seed), datetime.now(UTC), set()
    reached: set[str] = set()
    variant = Variant(
        product=Product(brand="Marca", name="Modelo", category="sneakers"), size="EU 42"
    )
    session.add(variant)
    session.flush()
    variant_id = variant.id
    session.commit()
    for _ in range(200):
        try:
            done.add(_random_step(session, rng, variant_id, now))
            session.commit()
        except ApplicationError:
            session.rollback()  # una operación rechazada no debe dejar rastro
        _check_books(session)
        reached |= {sale.status for sale in inventory.list_sales(session, simulation=True)}
    assert {"buy", "advance", "sell", "sale"} <= done
    # Si nunca se llega a cobrar ni a reembolsar, la prueba no demuestra nada.
    assert {status.value for status in SaleStatus} <= reached
