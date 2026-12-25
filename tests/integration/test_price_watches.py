"""Precios vigilados: cuándo se alcanzan, a quién se avisa y cuántas veces."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application.attention import attention_items
from app.application.errors import NotFoundError, RuleViolation
from app.application.price_watches import set_watch, watch_states
from app.application.task_runner import run_task
from app.application.tasks import TaskServices, build_tasks
from app.config import get_settings
from app.domain.models import WatchDirection
from app.infrastructure.database.models import (
    MarketObservation,
    PriceWatch,
    Product,
    Source,
    Variant,
)
from app.infrastructure.database.session import create_session_factory

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
BELOW, ABOVE = WatchDirection.BELOW, WatchDirection.ABOVE


class Phone:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def send(self, text: str, buttons=()) -> None:
        self.texts.append(text)


@pytest.fixture
def variant(session: Session) -> Variant:
    found = Variant(product=Product(brand="Marca", name="Air"), size="EU 42")
    session.add(found)
    session.commit()
    return found


@pytest.fixture
def add(session: Session, variant: Variant):
    sources: dict[str, Source] = {}

    def save(price: int, kind: str = "ask", hours: float = 1, source="StockX", **other) -> None:
        demo = source == "DEMO"
        if source not in sources:
            sources[source] = Source(name=source, source_type="demo" if demo else "marketplace")
        session.add(
            MarketObservation(
                variant=variant,
                source=sources[source],
                observed_at=NOW - timedelta(hours=hours),
                price_minor=price,
                observation_type=kind,
                **({"currency": "EUR", "condition": "new"} | other),
            )
        )
        session.commit()

    return save


def _reached(session: Session) -> list[int]:
    session.expire_all()
    return [s.best.price_minor for s in watch_states(session, NOW) if s.reached]


def test_buying_looks_at_asks_and_selling_at_bids_and_sales(
    session: Session, variant: Variant, add
) -> None:
    set_watch(session, variant.id, BELOW, 10000)
    set_watch(session, variant.id, ABOVE, 20000)
    add(25000, "ask")
    add(9000, "bid")
    add(8000, "completed_sale")
    assert _reached(session) == []
    add(10000, "ask", source="GOAT")
    add(20000, "bid", source="GOAT")
    assert _reached(session) == [10000, 20000]


def test_only_current_real_new_prices_in_euros_count(
    session: Session, variant: Variant, add
) -> None:
    set_watch(session, variant.id, BELOW, 10000)
    add(9000, hours=49)
    add(9000, source="DEMO")
    add(9000, source="A", currency="USD")
    add(9000, source="B", condition="used")
    add(9000, source="C", discard_reason="mal")
    add(9000, hours=5)
    add(11000, hours=1)  # StockX ya no lo pide a 90
    assert _reached(session) == []


def test_change_and_remove(session: Session, variant: Variant) -> None:
    watch = set_watch(session, variant.id, BELOW, 10000)
    watch.notified_minor = 9000
    assert set_watch(session, variant.id, BELOW, 10000).notified_minor == 9000
    assert set_watch(session, variant.id, BELOW, 9500).notified_minor is None
    assert session.query(PriceWatch).count() == 1
    assert set_watch(session, variant.id, BELOW, None) is None
    assert session.query(PriceWatch).count() == 0
    with pytest.raises(RuleViolation):
        set_watch(session, variant.id, BELOW, 0)
    with pytest.raises(NotFoundError):
        set_watch(session, 999, BELOW, 100)


def test_warns_once_and_again_only_if_it_improves(
    session: Session, variant: Variant, add, engine
) -> None:
    phone = Phone()
    sessions = create_session_factory(engine)
    task = build_tasks(TaskServices(get_settings(), phone, {}, clock=lambda: NOW))["price_watches"]

    def run() -> int:
        before = len(phone.texts)
        assert run_task(sessions, task).status == "ok"
        return len(phone.texts) - before

    set_watch(session, variant.id, BELOW, 10000)
    session.commit()
    assert run() == 0
    add(9900, hours=8)
    assert run() == 1 and run() == 0
    assert "99,00 € en StockX" in phone.texts[0] and "no compra ni vende" in phone.texts[0]
    add(9950, hours=7)  # sigue cumpliéndose, pero es peor
    assert run() == 0
    add(9500, hours=6)
    assert run() == 1
    add(12000, hours=5)  # deja de cumplirse
    assert run() == 0
    add(9800, hours=4)  # y vuelve
    assert run() == 1


def test_it_is_shown_in_the_summary(session: Session, variant: Variant, add) -> None:
    set_watch(session, variant.id, BELOW, 10000)
    add(9900)
    found = attention_items(session, get_settings(), NOW)
    assert [i.page for i in found] == ["Producto"] and "99,00 €" in found[0].text
