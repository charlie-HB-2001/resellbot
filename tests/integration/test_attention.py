from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application import inventory
from app.application.attention import attention_items
from app.application.errors import RuleViolation
from app.application.tasks import daily_summary_text
from app.config import Settings
from app.domain.models import PurchaseStatus, SaleStatus
from app.infrastructure.database.models import Product, Variant

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _buy(session: Session, days: int, status: PurchaseStatus, simulation: bool = True):
    variant = session.get(Variant, 1)
    if variant is None:
        variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
        session.add(variant)
        session.flush()
    return inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=3,
        unit_purchase_price_minor=9000,
        status=status,
        purchase_at=NOW - timedelta(days=days),
        simulation=simulation,
    )


def _sell(session: Session, lot_id: int, days: int, settled: bool = False) -> None:
    sold_at = NOW - timedelta(days=days)
    inventory.create_sale(
        session,
        inventory_lot_id=lot_id,
        quantity=1,
        gross_sale_minor=15000,
        status=SaleStatus.COMPLETED,
        sold_at=sold_at,
        settled_at=sold_at if settled else None,
        simulation=True,
    )


def test_only_what_is_stuck_needs_attention(session: Session) -> None:
    settings = Settings(simulation_mode=True)
    recent = _buy(session, 5, PurchaseStatus.RECEIVED)
    _sell(session, recent.lots[0].id, days=3)
    _buy(session, 200, PurchaseStatus.ORDERED, simulation=False)  # del otro modo
    assert attention_items(session, settings, NOW) == []
    assert "Pendiente de ti" not in daily_summary_text(session, settings, NOW)

    _buy(session, 20, PurchaseStatus.ORDERED)
    old = _buy(session, 120, PurchaseStatus.RECEIVED)
    _sell(session, old.lots[0].id, days=30)
    _sell(session, old.lots[0].id, days=30, settled=True)
    texts = [item.text for item in attention_items(session, settings, NOW)]
    assert texts == [
        "Pedidos sin novedades desde hace 10 días o más: 1",
        "Ventas sin cobrar desde hace 14 días o más: 1",
        "Unidades sin vender compradas hace más de 90 días: 1",
    ]
    summary = daily_summary_text(session, settings, NOW)
    assert all(f"- {text}" in summary for text in texts)


def test_the_return_window_warns_only_while_it_helps(session: Session) -> None:
    settings = Settings(simulation_mode=True)
    purchase = _buy(session, 5, PurchaseStatus.RECEIVED)

    def texts(at: datetime = NOW) -> list[str]:
        return [item.text for item in attention_items(session, settings, at)]

    def until(moment: datetime | None) -> None:
        inventory.correct_purchase(
            session, purchase.id, {"return_by_at": moment}, reason="Plazo", simulation=True
        )

    until(NOW + timedelta(days=5))
    assert texts() == ["Puedes devolverla hasta el 06/12: Marca Modelo · EU 42, 3 sin vender"]
    assert texts()[0] in daily_summary_text(session, settings, NOW)
    assert not any("devolverla" in text for text in texts(NOW + timedelta(days=6)))  # caducado
    until(NOW + timedelta(days=30))
    assert texts() == []  # todavía falta
    until(NOW + timedelta(days=2))
    for _ in range(3):
        _sell(session, purchase.lots[0].id, days=1, settled=True)
    session.refresh(purchase)
    assert texts() == []  # todo vendido
    with pytest.raises(RuleViolation, match="antes de la compra"):
        until(NOW - timedelta(days=6))
