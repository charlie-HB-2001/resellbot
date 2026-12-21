from dataclasses import replace
from datetime import UTC, datetime, timedelta

from app.domain.analysis import AnalysisRequest, analyze
from app.domain.backtesting import run_backtest
from app.domain.models import ObservationType, Recommendation
from app.domain.pricing import PricePoint
from app.domain.profitability import AcquisitionCosts, Scenario, SellingCosts

NOW = datetime(2026, 12, 1, tzinfo=UTC)
DECISION = NOW - timedelta(days=60)
HORIZON = timedelta(days=30)
REQUEST = AnalysisRequest(AcquisitionCosts(10000), SellingCosts(1000, 500))


def _sale(price: int, day: int, recorded: int | None = None) -> PricePoint:
    """Venta ``day`` días después de la decisión (negativo: antes)."""
    return PricePoint(
        price,
        DECISION + timedelta(days=day),
        ObservationType.COMPLETED_SALE,
        recorded_at=None if recorded is None else DECISION + timedelta(days=recorded),
    )


BEFORE = [_sale(18000, -day) for day in range(1, 11)]


def _run(points, dates=(DECISION,), **changes):
    options = {"horizon": HORIZON, "now": NOW} | changes
    return run_backtest(points, REQUEST, dates, **options)


def test_estimate_is_compared_with_later_sales() -> None:
    report = _run(BEFORE + [_sale(15000, 5), _sale(16000, 10), _sale(17000, 30), _sale(1, 31)])
    (decision,) = report.decisions
    assert decision.estimated_price_minor == 18000
    assert (decision.actual_price_minor, decision.later_sales) == (16000, 3)
    metrics = report.metrics
    assert metrics.mean_absolute_error_minor == 2000
    assert metrics.mean_absolute_error_basis_points == 1250
    assert metrics.optimistic_basis_points == 10000
    # 160 - 16 de comisión - 5 de envío - 4,80 de reserva - 100 de coste
    assert metrics.mean_actual_profit_minor == 3420
    assert metrics.mean_estimated_profit_minor == 5160
    assert metrics.small_sample


def test_future_information_never_changes_a_past_decision() -> None:
    clean = _run(BEFORE).decisions[0]
    polluted = _run(BEFORE + [_sale(99000, day) for day in range(1, 20)]).decisions[0]
    for name in ("recommendation", "score", "estimated_price_minor", "estimated_profit_minor"):
        assert getattr(clean, name) == getattr(polluted, name)
    original = analyze(BEFORE, REQUEST, DECISION)
    assert clean.estimated_price_minor == original.scenarios[Scenario.BASE].sale_price_minor


def test_only_recorded_ignores_data_imported_later() -> None:
    imported_later = [replace(p, recorded_at=NOW) for p in BEFORE]
    report = _run(imported_later + [_sale(16000, 5)], only_recorded=True)
    assert report.decisions[0].recommendation is Recommendation.INSUFFICIENT_DATA
    known = [replace(p, recorded_at=p.observed_at) for p in BEFORE]
    report = _run(known + [_sale(16000, 5, recorded=6)], only_recorded=True)
    assert report.decisions[0].estimated_price_minor == 18000
    assert report.metrics.measured == 1


def test_unfinished_horizon_is_not_measured() -> None:
    now = DECISION + timedelta(days=29)
    report = _run(BEFORE + [_sale(16000, 5)], now=now)
    (decision,) = report.decisions
    assert not decision.horizon_complete and decision.actual_price_minor is None
    assert report.metrics.measured == 0
    assert report.metrics.mean_absolute_error_minor is None


def test_insufficient_decisions_are_counted_but_not_measured() -> None:
    report = _run([_sale(18000, -1), _sale(16000, 5)])
    assert (report.metrics.insufficient, report.metrics.measured) == (1, 0)


def test_losses_on_recommended_purchases_are_reported() -> None:
    report = _run(BEFORE + [_sale(9000, 5)])
    assert report.decisions[0].recommendation is Recommendation.REVIEW
    assert (report.metrics.reviewed, report.metrics.reviewed_with_loss) == (1, 1)
