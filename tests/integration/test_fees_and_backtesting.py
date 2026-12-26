from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.backtesting import backtest_variant
from app.application.errors import ConflictError, RuleViolation
from app.application.fees import (
    add_known_fees,
    create_fee_schedule,
    list_fee_schedules,
    missing_known_fees,
    retire_fee_schedule,
)
from app.application.market_data import add_manual_observation
from app.domain.models import Condition, ObservationType
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.database.models import (
    FeeSchedule,
    MarketObservation,
    Opportunity,
    Product,
    Source,
    Variant,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
BUY, SELL = AcquisitionCosts(10000), SellingCosts(1000, 500)


@pytest.fixture
def variant(session: Session) -> Variant:
    variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
    session.add(variant)
    session.flush()
    return variant


def _add(session: Session, variant: Variant, days_ago: int, price: int = 18000, **changes):
    values = dict(
        variant_id=variant.id,
        source="Fuente",
        observed_at=NOW - timedelta(days=days_ago),
        price_minor=price,
        observation_type=ObservationType.COMPLETED_SALE,
        condition=Condition.NEW,
    )
    return add_manual_observation(session, **(values | changes))


def test_new_fee_replaces_the_current_one_and_keeps_history(session: Session) -> None:
    create_fee_schedule(session, marketplace="Mercado", region="ES", fee_basis_points=800)
    newer = create_fee_schedule(session, marketplace="mercado", region=" es ", fee_basis_points=900)
    other = create_fee_schedule(session, marketplace="Mercado", region="FR", fee_basis_points=700)
    assert list_fee_schedules(session) == [newer, other]
    assert session.scalar(select(func.count(FeeSchedule.id))) == 3


def test_a_retired_fee_is_not_offered_until_saved_again(session: Session) -> None:
    create_fee_schedule(session, marketplace="Mercado", region="ES", fee_basis_points=800)
    fee = create_fee_schedule(session, marketplace="Mercado", region="ES", fee_basis_points=900)
    retire_fee_schedule(session, fee.id)
    assert list_fee_schedules(session) == []  # tampoco vuelve la anterior
    with pytest.raises(ConflictError, match="se retiró"):
        retire_fee_schedule(session, fee.id)
    again = create_fee_schedule(session, marketplace="Mercado", region="ES", fee_basis_points=850)
    assert list_fee_schedules(session) == [again]
    assert session.scalar(select(func.count(FeeSchedule.id))) == 3


def test_known_fees_never_replace_what_the_user_wrote(session: Session) -> None:
    mine = create_fee_schedule(session, marketplace="goat", region="ES", fee_basis_points=900)
    old = create_fee_schedule(session, marketplace="Vinted", region="ES", fee_basis_points=0)
    retire_fee_schedule(session, old.id)
    assert add_known_fees(session) == 1
    assert add_known_fees(session) == 0 and missing_known_fees(session) == []
    goat, stockx = list_fee_schedules(session)
    assert goat == mine
    assert (stockx.marketplace, stockx.fee_basis_points, stockx.fixed_fee_minor) == (
        "StockX",
        1_200,
        0,
    )
    assert stockx.verified_at is not None and stockx.source_url.startswith("https://")


def test_known_dollar_fee_is_converted(session: Session) -> None:
    add_known_fees(session)
    goat = next(f for f in list_fee_schedules(session) if f.marketplace == "GOAT (alias)")
    # 8 $ / 1,0695 = 7,48 €
    assert (goat.fee_basis_points, goat.fixed_fee_minor) == (1_240, 748)


@pytest.mark.parametrize(
    "changes",
    [
        {"fee_basis_points": 10001},
        {"fixed_fee_minor": -1},
        {"region": " "},
        {"verified_at": datetime(2099, 1, 1, tzinfo=UTC)},
        {"source_url": "javascript:alert(1)"},
    ],
)
def test_invalid_fees(session: Session, changes) -> None:
    values = {"marketplace": "Mercado", "region": "ES", "fee_basis_points": 800} | changes
    with pytest.raises(RuleViolation):
        create_fee_schedule(session, **values)


def test_manual_observation_is_normalized(session: Session, variant: Variant) -> None:
    observation = _add(session, variant, 1, region=" es ", sample_size=12)
    assert observation.variant_id == variant.id
    assert (observation.region, observation.quantity_or_sample_size) == ("ES", 12)
    assert observation.recorded_at is not None and not observation.is_verified
    with pytest.raises(RuleViolation, match="duplicada"):
        _add(session, variant, 1, region="ES")
    _add(session, variant, 1, region="FR")
    for bad in ({"price": 0}, {"days_ago": -9999}, {"currency": "XXX"}, {"sample_size": 0}):
        with pytest.raises(RuleViolation):
            _add(session, variant, **({"days_ago": 3} | bad))


def test_manual_data_cannot_enter_a_demo_source(session: Session, variant: Variant) -> None:
    session.add(Source(name="DEMO", source_type="demo"))
    with pytest.raises(RuleViolation, match="demostración"):
        _add(session, variant, 1, source="demo")


def _backtest(session: Session, variant: Variant, **changes):
    start = NOW - timedelta(days=50)
    options = {"start": start, "end": start + timedelta(days=14), "now": NOW} | changes
    return backtest_variant(session, variant.id, BUY, SELL, **options)


def test_backtest_reads_history_and_saves_nothing(session: Session, variant: Variant) -> None:
    for days in range(52, 62):
        _add(session, variant, days)
    _add(session, variant, 30, price=16000)
    before = session.scalar(select(func.count(MarketObservation.id)))
    result = _backtest(session, variant)
    assert result.report.metrics.decisions == 3 and not result.uses_demo_data
    assert result.report.decisions[0].estimated_price_minor == 18000
    assert result.report.decisions[0].actual_price_minor == 16000
    assert session.scalar(select(func.count(Opportunity.id))) == 0
    assert session.scalar(select(func.count(MarketObservation.id))) == before
    # Todo se ha guardado hoy: con el modo estricto nada se conocía entonces.
    strict = _backtest(session, variant, only_recorded=True)
    assert strict.report.metrics.insufficient == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"end": NOW + timedelta(days=1)},
        {"end": NOW - timedelta(days=51)},
        {"step_days": 0},
        {"horizon_days": 0},
        {"start": NOW - timedelta(days=300), "step_days": 1},
        {"start": datetime(2026, 10, 1)},
    ],
)
def test_invalid_backtests(session: Session, variant: Variant, changes) -> None:
    with pytest.raises(RuleViolation):
        _backtest(session, variant, **changes)
