"""Preguntar al bot por un producto escribiendo su SKU o su nombre."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application.bot import IncomingCommand, handle_command
from app.application.fees import create_fee_schedule
from app.application.price_lookup import look_up
from app.application.price_watches import set_watch
from app.config import Settings
from app.domain.models import WatchDirection
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


@pytest.fixture
def dunk(session: Session) -> Product:
    product = Product(brand="Nike", name="Dunk Low")
    product.variants = [Variant(size=s, sku="DD1391-100") for s in ("EU 42", "EU 42.5", "EU 43")]
    session.add(product)
    session.add(Product(brand="Nike", name="Air Max", variants=[Variant(size="EU 42", sku="AM1")]))
    source = Source(name="StockX", source_type="marketplace")
    for variant, kind, price in (
        (0, "completed_sale", 20000),
        (0, "ask", 21000),
        (1, "ask", 15000),
    ):
        session.add(
            MarketObservation(
                variant=product.variants[variant],
                source=source,
                observed_at=NOW - timedelta(days=1),
                price_minor=price,
                currency="EUR",
                observation_type=kind,
                condition="new",
            )
        )
    session.commit()
    return product


def _ask(session: Session, text: str) -> str:
    settings = Settings(telegram_bot_token="1:a", telegram_chat_id="7", simulation_mode=False)
    return handle_command(session, settings, IncomingCommand("7", "7", True, text), NOW)


def test_size_prices_and_limit(session: Session, dunk: Product) -> None:
    text = _ask(session, "dd1391-100 42")
    assert text.startswith("Nike Dunk Low · DD1391-100")
    assert "EU 42: se vende por 200,00 €, la piden por 210,00 €" in text
    assert "42.5" not in text and "Guarda una tarifa" in text
    create_fee_schedule(
        session, marketplace="StockX", region="ES", fee_basis_points=1000, verified_at=NOW
    )
    session.commit()
    # 200 menos el 10 % de comisión y el 3 % de reserva.
    assert "paga como mucho 174,00 €" in _ask(session, "Dunk Low EU 42")


def test_every_size_when_none_is_given(session: Session, dunk: Product) -> None:
    text = _ask(session, "dunk")
    assert "EU 42:" in text and "EU 42.5: la piden por 150,00 €" in text and "EU 43" not in text
    assert "150,00 €" in _ask(session, "dunk 42,5")
    assert "Sin precios recientes" in _ask(session, "dunk 43")


def test_several_none_and_empty(session: Session, dunk: Product) -> None:
    text = _ask(session, "nike")
    assert "Hay varios" in text and "- Nike Air Max · AM1" in text
    assert "No tengo ningún producto" in _ask(session, "hola") and "/help" in _ask(session, "hola")
    assert look_up(session, Settings(), "  ", NOW) is None


def test_watches_command(session: Session, dunk: Product) -> None:
    assert "No vigilas" in _ask(session, "/watches")
    set_watch(session, dunk.variants[1].id, WatchDirection.BELOW, 15500)
    set_watch(session, dunk.variants[2].id, WatchDirection.ABOVE, 30000)
    session.commit()
    text = _ask(session, "/watches")
    assert (
        "[ALCANZADO] Nike Dunk Low · EU 42.5 · DD1391-100: 155,00 € o menos, ahora 150,00 €" in text
    )
    assert "300,00 € o más, sin precio reciente" in text


def test_shop_price_says_what_each_size_leaves(session: Session, dunk: Product) -> None:
    assert "hacen falta ventas" in _ask(session, "dunk 120€")  # sin tarifa
    create_fee_schedule(
        session, marketplace="StockX", region="ES", fee_basis_points=1000, verified_at=NOW
    )
    session.commit()
    # 200 menos el 10 % de comisión, el 3 % de reserva y lo que cuesta.
    for text in ("dd1391-100 120€", "DD1391-100 42 120 €", "dunk 120,00 eur"):
        assert "EU 42: ganarías 54,00 € (1 venta)" in _ask(session, text)
    assert "EU 42: perderías 1.026,00 €" in _ask(session, "dunk 1200€")
    assert "Escríbelo sin separar los miles: 1200" in _ask(session, "dunk 1.200€")
    assert "ni ganas ni pierdes" in _ask(session, "dunk 174€")
    assert "hacen falta ventas" in _ask(session, "dunk 42.5 120€")  # solo la piden
    assert "se vende por" in _ask(session, "dunk 42")  # sin moneda es una talla
    assert "No tengo ningún producto" in _ask(session, "120€")
