"""A cuánto se vende ahora lo que hay en stock."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.application import inventory
from app.application.stock_prices import StockValue, stock_prices, stock_value
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, PurchaseStatus, SourceType
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def _lot(session: Session, name: str, quantity: int, **values: object) -> inventory.InventoryLot:
    variant = Variant(product=Product(brand="Marca", name=name), size="EU 42")
    session.add(variant)
    session.flush()
    bought = inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=quantity,
        unit_purchase_price_minor=100_00,
        status=PurchaseStatus.RECEIVED,
        simulation=False,
        **values,
    )
    return bought.lots[0]


def _sale(session: Session, lot: inventory.InventoryLot, source: Source, price: int, days: int = 1):
    session.add(
        MarketObservation(
            variant=lot.variant,
            source=source,
            observed_at=NOW - timedelta(days=days),
            price_minor=price,
            currency="EUR",
            observation_type="completed_sale",
            condition="new",
        )
    )


def test_only_recent_real_sales_of_the_same_thing_count(session: Session) -> None:
    real = Source(name="GOAT", source_type=SourceType.MARKETPLACE)
    demo = Source(name="Ficticia", source_type=SourceType.DEMO)
    lots = [
        _lot(session, "Con precio", 2),
        _lot(session, "Usada", 1, condition=Condition.USED),
        _lot(session, "Ficticia", 1),
        _lot(session, "Vieja", 1),
        _lot(session, "En dólares", 1, currency="USD"),
    ]
    priced, used, fake, old, dollars = lots
    for price in (150_00, 170_00, 900_00):
        _sale(session, priced, real, price)
    _sale(session, used, real, 200_00)  # de una nueva: no dice nada de una usada
    _sale(session, fake, demo, 300_00)
    _sale(session, old, real, 300_00, days=1000)
    _sale(session, dollars, real, 300_00)
    session.flush()

    prices = stock_prices(session, lots, config=AnalysisConfig(), now=NOW)
    assert {i: p.price_minor for i, p in prices.items()} == {priced.id: 170_00, fake.id: 300_00}
    assert prices[fake.id].is_demo and not prices[priced.id].is_demo
    assert stock_value(lots, prices) == StockValue(340_00, 2, 4)
