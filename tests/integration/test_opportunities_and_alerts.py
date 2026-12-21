import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application import alerts, opportunities
from app.application.alerts import AlertOutcome, NotificationError
from app.application.connectors import run_connector
from app.application.errors import ConflictError, RuleViolation
from app.application.market_data import record_observation
from app.domain.models import Condition, ObservationInput, ObservationType, OpportunityStatus
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.models import Opportunity, Variant

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
BUY, SELL = AcquisitionCosts(10000), SellingCosts(1000, 500)


class FakeNotifier:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.sent = fail, []

    def send(self, text: str) -> None:
        if self.fail:
            raise NotificationError("sin red")
        self.sent.append(text)


def _observe(session: Session, days: int, price: int = 18000, **changes) -> int:
    values = dict(
        brand="Marca",
        product_name="Modelo",
        sku="SKU-1",
        size="EU 42",
        source="Fuente",
        observed_at=NOW - timedelta(days=days),
        price_minor=price,
        currency="EUR",
        observation_type=ObservationType.COMPLETED_SALE,
        condition=Condition.NEW,
        source_reference=None,
    )
    return record_observation(session, ObservationInput(**(values | changes))).variant_id


def _good_opportunity(session: Session, now: datetime = NOW) -> Opportunity:
    if session.scalar(select(Variant)) is None:
        for days in range(1, 11):
            _observe(session, days)
    variant_id = session.scalar(select(Variant.id))
    opportunity = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=now)
    session.commit()
    return opportunity


def test_calculation_is_saved_explained_and_reproducible(session: Session) -> None:
    opportunity = _good_opportunity(session)
    assert opportunity.estimated_profit_minor == 18000 - 1800 - 500 - 10000 == 5700
    assert opportunity.estimated_acquisition_cost_minor == 10000
    assert (opportunity.score, opportunity.confidence, opportunity.status) == (
        100,
        "high",
        "review",
    )
    assert "10 ventas completadas" in opportunity.explanation
    assert "pueden variar" in opportunity.explanation
    # Una observación posterior no altera lo ya calculado.
    _observe(session, 0, price=99900)
    again = opportunities.evaluate_inputs(json.loads(opportunity.calculation_inputs))
    assert again.profit.profit_minor == opportunity.estimated_profit_minor
    assert again.score.score == opportunity.score


def test_other_currencies_and_conditions_are_excluded(session: Session) -> None:
    variant_id = _observe(session, 1, currency="USD")
    _observe(session, 2, condition=Condition.UNKNOWN)
    with pytest.raises(RuleViolation, match="2 excluidas"):
        opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    _observe(session, 3)
    result = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert "Se excluyen 2" in result.explanation


def test_recalculation_replaces_the_open_one(session: Session) -> None:
    first = _good_opportunity(session)
    second = _good_opportunity(session, NOW + timedelta(hours=1))
    session.refresh(first)
    assert first.status == "expired"
    assert opportunities.list_opportunities(session) == [second]
    assert len(opportunities.list_opportunities(session, include_closed=True)) == 2


def test_manual_status_rules(session: Session) -> None:
    opportunity = _good_opportunity(session)
    with pytest.raises(RuleViolation, match="Registra la compra"):
        opportunities.set_opportunity_status(session, opportunity.id, OpportunityStatus.PURCHASED)
    opportunities.set_opportunity_status(session, opportunity.id, OpportunityStatus.EXPIRED)
    with pytest.raises(ConflictError):
        opportunities.set_opportunity_status(session, opportunity.id, OpportunityStatus.WATCH)


def _alert(session, opportunity, notifier, now=NOW, min_score=60, simulation=False):
    return alerts.alert_opportunity(
        session, opportunity, notifier, min_score=min_score, simulation=simulation, now=now
    )


def test_alert_is_informative_and_sent_once(session: Session) -> None:
    notifier, opportunity = FakeNotifier(), _good_opportunity(session)
    assert _alert(session, opportunity, None) is AlertOutcome.DISABLED
    assert _alert(session, opportunity, notifier) is AlertOutcome.SENT
    assert _alert(session, opportunity, notifier) is AlertOutcome.NOT_ELIGIBLE
    (text,) = notifier.sent
    assert "pueden variar" in text and "no compra" in text and "57.00 EUR" in text
    assert "SIMULACIÓN" not in text
    assert "[SIMULACIÓN]" in alerts.format_alert(opportunity, simulation=True)

    again = _good_opportunity(session, NOW + timedelta(hours=1))
    assert _alert(session, again, notifier, NOW + timedelta(hours=1)) is AlertOutcome.COOLDOWN
    assert _alert(session, again, notifier, NOW + timedelta(hours=25)) is AlertOutcome.SENT


def test_failed_alert_stays_pending(session: Session) -> None:
    opportunity = _good_opportunity(session)
    assert _alert(session, opportunity, FakeNotifier(fail=True)) is AlertOutcome.FAILED
    assert opportunity.alerted_at is None
    counts = alerts.send_pending_alerts(
        session, FakeNotifier(), min_score=60, simulation=False, now=NOW
    )
    assert counts[AlertOutcome.SENT] == 1


def test_threshold_is_respected(session: Session) -> None:
    variant_id = _observe(session, 1)
    low = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert low.confidence == "low"
    assert _alert(session, low, FakeNotifier(), min_score=0) is AlertOutcome.NOT_ELIGIBLE


def test_demo_data_is_labelled_never_alerted_and_never_mixed(session: Session) -> None:
    run_connector(session, DemoConnector(clock=lambda: NOW), now=NOW)
    variant = session.scalar(select(Variant).where(Variant.sku == "DEMO-001"))
    demo = opportunities.calculate_opportunity(session, variant.id, BUY, SELL, now=NOW)
    assert demo.uses_demo_data and demo.explanation.startswith("DATOS FICTICIOS")
    notifier = FakeNotifier()
    assert _alert(session, demo, notifier, min_score=0) is AlertOutcome.NOT_ELIGIBLE
    assert notifier.sent == []
    _observe(
        session,
        1,
        price=20000,
        brand=variant.product.brand,
        product_name=variant.product.name,
        sku=variant.sku,
    )
    real = opportunities.calculate_opportunity(session, variant.id, BUY, SELL, now=NOW)
    assert not real.uses_demo_data and real.estimated_sale_price_minor == 20000
