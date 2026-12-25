import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application import alerts, opportunities
from app.application.alerts import AlertOutcome, AlertPolicy
from app.application.connectors import run_connector
from app.application.drops import create_drop, create_source
from app.application.errors import ConflictError, RuleViolation
from app.application.fees import create_fee_schedule
from app.application.market_data import record_observation
from app.application.notifications import NotificationError
from app.application.opportunities import max_purchase_prices
from app.domain.models import (
    Condition,
    ObservationInput,
    ObservationType,
    OpportunityStatus,
    SourceType,
)
from app.domain.money import Money
from app.domain.profitability import AcquisitionCosts, Scenario, SellingCosts
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.models import Opportunity, Product, Variant

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
BUY, SELL = AcquisitionCosts(10000), SellingCosts(1000, 500)


class FakeNotifier:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.sent, self.buttons = fail, [], []

    def send(self, text: str, buttons=()) -> None:
        if self.fail:
            raise NotificationError("sin red")
        self.sent.append(text)
        self.buttons.append(list(buttons))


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
    assert opportunity.estimated_return_reserve_minor == 540
    assert opportunity.estimated_profit_minor == 18000 - 1800 - 500 - 540 - 10000 == 5160
    assert opportunity.estimated_acquisition_cost_minor == 10000
    assert (opportunity.confidence, opportunity.status) == ("high", "review")
    assert opportunity.recommendation == "review" and opportunity.score == 91
    assert "10 ventas completadas" in opportunity.explanation
    assert "pueden variar" in opportunity.explanation
    # Una observación posterior no altera lo ya calculado.
    _observe(session, 0, price=99900)
    again = opportunities.evaluate_inputs(json.loads(opportunity.calculation_inputs))
    assert again.scenarios[Scenario.BASE].profit_minor == opportunity.estimated_profit_minor
    assert again.score == opportunity.score
    assert "Conservador" in opportunity.explanation and "Riesgos:" in opportunity.explanation


def test_formula_of_another_version_is_not_reinterpreted(session: Session) -> None:
    inputs = json.loads(_good_opportunity(session).calculation_inputs)
    with pytest.raises(RuleViolation, match="otra versión"):
        opportunities.evaluate_inputs(inputs | {"version": "v1"})


def test_other_currencies_and_conditions_are_excluded(session: Session) -> None:
    variant_id = _observe(session, 1, currency="USD")
    _observe(session, 2, condition=Condition.UNKNOWN)
    result = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert (result.recommendation, result.status) == ("insufficient_data", "watch")
    assert result.estimated_sale_price_minor is None and result.score is None
    assert result.estimated_acquisition_cost_minor == 10000
    assert "Se excluyen 2" in result.explanation


def test_unprofitable_result_is_saved_as_dismissed(session: Session) -> None:
    for days in range(1, 6):
        variant_id = _observe(session, days, price=9000)
    result = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert (result.recommendation, result.status, result.score) == ("discard", "dismissed", 0)
    assert opportunities.list_opportunities(session) == []


def test_zero_cost_has_no_roi(session: Session) -> None:
    for days in range(1, 11):
        variant_id = _observe(session, days)
    free = AcquisitionCosts(0)
    result = opportunities.calculate_opportunity(session, variant_id, free, SELL, now=NOW)
    assert result.estimated_roi_basis_points is None and result.estimated_profit_minor > 0
    assert "ROI no calculable" in result.explanation
    assert "ROI no calculable" in alerts.format_alert(session, result, NOW)


def test_fee_schedule_is_applied_and_shown(session: Session) -> None:
    _good_opportunity(session)
    variant_id = session.scalar(select(Variant.id))
    fee = create_fee_schedule(
        session,
        marketplace="Mercado",
        region="es",
        fee_basis_points=800,
        fixed_fee_minor=50,
        verified_at=NOW - timedelta(days=3),
    )

    def calculate(selling: SellingCosts, fee_id: int):
        return opportunities.calculate_opportunity(
            session, variant_id, BUY, selling, now=NOW, fee_schedule_id=fee_id
        )

    result = calculate(SellingCosts(None, 500), fee.id)
    assert result.estimated_fees_minor == 1440 + 50
    assert "tarifa de Mercado (ES), verificada el 28/11/2026" in result.explanation
    assert result.score == 95  # cuatro puntos más que con la comisión escrita a mano
    with pytest.raises(RuleViolation, match="no ambas"):
        calculate(SELL, fee.id)
    create_fee_schedule(session, marketplace="MERCADO", region="ES", fee_basis_points=900)
    with pytest.raises(ConflictError, match="más reciente"):
        calculate(SellingCosts(None, 500), fee.id)
    # El cálculo antiguo se repite con la tarifa de entonces.
    again = opportunities.evaluate_inputs(json.loads(result.calculation_inputs))
    assert again.scenarios[Scenario.BASE].fees_minor == 1490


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


def _alert(session, opportunity, notifier, now=NOW, **policy):
    policy = AlertPolicy(**({"min_score": 60, "simulation": False} | policy))
    return alerts.alert_opportunity(session, opportunity, notifier, policy, now)


def test_alert_is_informative_and_sent_once(session: Session) -> None:
    notifier, opportunity = FakeNotifier(), _good_opportunity(session)
    assert _alert(session, opportunity, None) is AlertOutcome.DISABLED
    assert _alert(session, opportunity, notifier) is AlertOutcome.SENT
    assert _alert(session, opportunity, notifier) is AlertOutcome.NOT_ELIGIBLE
    (text,) = notifier.sent
    assert "pueden variar" in text and "no compra" in text and "51,60 €" in text
    assert "conservador" in text and "10 ventas comparables" in text
    assert "SIMULACIÓN" not in text

    again = _good_opportunity(session, NOW + timedelta(hours=1))
    assert _alert(session, again, notifier, NOW + timedelta(hours=1)) is AlertOutcome.COOLDOWN
    # Pasado un día no se repite lo mismo, pero sí se avisa si cambia el resultado.
    later = NOW + timedelta(hours=25)
    assert _alert(session, again, notifier, later) is AlertOutcome.UNCHANGED
    for extra in range(12):
        _observe(session, 0, price=19000 + extra)
    changed = _good_opportunity(session, later)
    assert _alert(session, changed, notifier, later, simulation=True) is AlertOutcome.SENT
    assert notifier.sent[1].startswith("[SIMULACIÓN]")


def test_alert_has_every_required_field(session: Session) -> None:
    _good_opportunity(session)
    _observe(session, 0, source_reference="https://mercado.example/venta/1?id=2")
    opportunity = _good_opportunity(session, NOW + timedelta(minutes=1))
    source = create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    create_drop(
        session,
        product_id=opportunity.variant.product_id,
        source_id=source.id,
        retail_price_minor=12000,
        official_url="https://tienda.example/modelo",
    )
    notifier = FakeNotifier()
    outcome = _alert(session, opportunity, notifier, dashboard_url="https://panel.example/")
    assert outcome is AlertOutcome.SENT
    (text,), (buttons,) = notifier.sent, notifier.buttons
    limit = max_purchase_prices(opportunity)[Scenario.CONSERVATIVE]
    conservative = opportunity.analysis["scenarios"]["conservative"]
    assert limit == conservative["acquisition_cost_minor"] + conservative["profit_minor"]
    for expected in (
        "Marca Modelo · EU 42 · SKU-1",
        "Precio oficial: 120,00 €",
        "mediana de ventas completadas",
        "Costes incluidos: compra 100,00 €",
        "Costes no incluidos",
        f"para no perder, conservador: {Money(limit, 'EUR')}",
        "Puntuación",
        "confianza alta",
        "11 ventas comparables, la última de hace 0 días",
        "https://mercado.example/venta/1?id=2",
        "Estimación, no garantía",
    ):
        assert expected in text, expected
    assert [(b.label, b.url) for b in buttons] == [
        ("Ver ficha", f"https://panel.example/?producto={opportunity.variant.product_id}"),
        ("Tienda oficial", "https://tienda.example/modelo"),
    ]


def test_local_dashboard_gets_no_button(session: Session) -> None:
    notifier = FakeNotifier()
    _alert(session, _good_opportunity(session), notifier, dashboard_url="http://127.0.0.1:8501")
    assert notifier.buttons == [[]]


def test_hourly_limit_leaves_alerts_pending(session: Session) -> None:
    notifier, first = FakeNotifier(), _good_opportunity(session)
    for days in range(1, 11):
        other = _observe(session, days, product_name="Otro", sku="SKU-2")
    second = opportunities.calculate_opportunity(session, other, BUY, SELL, now=NOW)
    session.commit()
    policy = AlertPolicy(min_score=60, simulation=False, max_per_hour=1)
    counts = alerts.send_pending_alerts(session, notifier, policy, NOW)
    assert (counts[AlertOutcome.SENT], counts[AlertOutcome.RATE_LIMITED]) == (1, 1)
    counts = alerts.send_pending_alerts(session, notifier, policy, NOW + timedelta(minutes=61))
    assert counts[AlertOutcome.SENT] == 1 and len(notifier.sent) == 2
    assert first.alerted_at and second.alerted_at


def test_alert_gives_up_after_limited_attempts(session: Session) -> None:
    opportunity, broken = _good_opportunity(session), FakeNotifier(fail=True)
    outcomes = [_alert(session, opportunity, broken) for _ in range(6)]
    assert outcomes == [AlertOutcome.FAILED] * 5 + [AlertOutcome.UNCHANGED]


def test_failed_alert_stays_pending(session: Session) -> None:
    opportunity = _good_opportunity(session)
    assert _alert(session, opportunity, FakeNotifier(fail=True)) is AlertOutcome.FAILED
    assert opportunity.alerted_at is None
    counts = alerts.send_pending_alerts(
        session, FakeNotifier(), AlertPolicy(min_score=60, simulation=False), NOW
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


def test_saved_prices_are_split_as_the_engine_used_them(session: Session) -> None:
    variant_id = _observe(session, days=1, price=18000, region="ES")
    _observe(session, days=2, price=18100, region="ES")
    _observe(session, days=3, price=18200)
    _observe(session, days=45, price=9000, region="ES")  # fuera de la ventana usada
    _observe(session, days=4, price=9100, region="US")
    _observe(session, days=5, price=9200, currency="USD")
    _observe(session, days=6, price=9300, condition=Condition.USED)
    _observe(session, days=7, price=9400, observation_type=ObservationType.ASK)
    opportunity = opportunities.calculate_opportunity(
        session, variant_id, BUY, SELL, now=NOW, region="es"
    )
    used, others = opportunities.split_observations(opportunity)
    assert [o["price_minor"] for o in used] == [18200, 18100, 18000]
    assert len(used) == opportunity.analysis["price"]["sample_size"]
    assert len(others) == 5 and opportunities.comparable_sales(opportunity) == 3
    # Un dato guardado después no cambia lo que usó este cálculo.
    _observe(session, days=1, price=18300, region="ES")
    assert opportunities.split_observations(opportunity) == (used, others)


def test_listings_never_count_as_sales(session: Session) -> None:
    variant_id = _observe(session, days=1, observation_type=ObservationType.ACTIVE_LISTING)
    opportunity = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    used, others = opportunities.split_observations(opportunity)
    assert (len(used), others) == (1, [])
    assert opportunities.comparable_sales(opportunity) == 0
    assert opportunities.data_warnings(opportunity, NOW) == ["Pocas ventas comparables: 0."]
    late = opportunities.data_warnings(opportunity, NOW + timedelta(days=60))
    assert late[-1] == "Datos anticuados: el más reciente es de hace 61 días."


@pytest.mark.parametrize("order", list(opportunities.OpportunityOrder))
def test_unknown_values_are_sorted_last(session: Session, order) -> None:
    good = _good_opportunity(session)
    product = Product(brand="Otra", name="Sin precios")
    empty_variant = Variant(product=product, size="EU 40")
    session.add(empty_variant)
    session.flush()
    empty = opportunities.calculate_opportunity(session, empty_variant.id, BUY, SELL, now=NOW)
    assert opportunities.sort_opportunities([empty, good], order, NOW) == [good, empty]


def test_marketplaces_are_compared_with_the_same_sale_price(session: Session) -> None:
    opportunity = _good_opportunity(session)
    assert opportunities.marketplace_options(session, opportunity) == []
    for name, points in (("Caro", 1500), ("Barato", 500)):
        create_fee_schedule(session, marketplace=name, region="ES", fee_basis_points=points)
    cheap, costly = opportunities.marketplace_options(session, opportunity)
    assert (cheap.fee.marketplace, costly.fee.marketplace) == ("Barato", "Caro")
    # Igual que el cálculo original (comisión del 10 %, 51,60), con 5 puntos menos y 5 más.
    assert (cheap.base.profit_minor, costly.base.profit_minor) == (5160 + 900, 5160 - 900)
    assert cheap.max_unit_price_minor == 10000 + cheap.conservative.profit_minor
    # Sin precio de compra no hay beneficio, pero sí precio máximo.
    unknown = opportunities.calculate_opportunity(
        session, opportunity.variant_id, AcquisitionCosts(None), SELL, now=NOW
    )
    first = opportunities.marketplace_options(session, unknown)[0]
    assert first.base.profit_minor is None
    assert first.max_unit_price_minor == cheap.max_unit_price_minor


def test_sales_spread_says_which_sales_cover_the_costs(session: Session) -> None:
    # Coste 100 y envío 5, con 10 % de comisión y 3 % de reserva: hace falta vender a 120,69 €.
    for days, price in enumerate((11000, 12000, 12100, 13000, 15000, 15000), start=1):
        variant_id = _observe(session, days, price)
    opportunity = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    spread = opportunities.sales_spread(opportunity, 4)
    assert (spread.lowest_minor, spread.highest_minor) == (11000, 15000)
    assert spread.break_even_minor == 12069
    assert (spread.sales, spread.winning_sales) == (6, 4)
    assert spread.counts == (1, 2, 1, 2)
    assert spread.winning == (False, True, True, True)


def test_sales_spread_needs_sales_and_every_cost(session: Session) -> None:
    variant_id = _observe(session, 1, observation_type=ObservationType.ASK)
    asked = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert opportunities.sales_spread(asked, 4) is None
    for days in range(2, 6):
        _observe(session, days)
    unknown_fee = SellingCosts(None, 500)
    for buying, selling in ((AcquisitionCosts(None), SELL), (BUY, unknown_fee)):
        found = opportunities.calculate_opportunity(session, variant_id, buying, selling, now=NOW)
        assert opportunities.sales_spread(found, 4) is None


def test_sales_spread_with_every_sale_at_the_limit(session: Session) -> None:
    for days in range(1, 5):
        variant_id = _observe(session, days, 12069)
    opportunity = opportunities.calculate_opportunity(session, variant_id, BUY, SELL, now=NOW)
    assert opportunities.sales_spread(opportunity, 4).counts == (4, 0, 0, 0)
