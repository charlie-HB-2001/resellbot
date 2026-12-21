from datetime import UTC, datetime, timedelta

import pytest

from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, ObservationType
from app.domain.pricing import (
    PriceBasis,
    PricePoint,
    estimate_sale_price,
    median,
    quantile,
    select_comparables,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
CONFIG = AnalysisConfig()
SALE, ASK, LISTING, BID = (
    ObservationType.COMPLETED_SALE,
    ObservationType.ASK,
    ObservationType.ACTIVE_LISTING,
    ObservationType.BID,
)


def _point(price: int, days: int, kind: ObservationType = SALE, **changes) -> PricePoint:
    return PricePoint(price, NOW - timedelta(days=days), kind, **changes)


def _estimate(points, config=CONFIG):
    return estimate_sale_price(points, NOW, config)


def test_quantiles_are_exact_integers() -> None:
    assert median([300, 100, 200]) == 200
    assert median([100, 201]) == 150
    assert [quantile([10, 20, 30, 40, 50], q, 4) for q in (1, 2, 3)] == [20, 30, 40]
    assert quantile([100, 200, 300, 400], 1, 4) == 175


def test_completed_sales_win_over_asking_prices() -> None:
    price = _estimate([_point(100, 1), _point(300, 2), _point(200, 5), _point(50, 0, LISTING)])
    assert (price.base_minor, price.basis, price.sample_size) == (
        200,
        PriceBasis.COMPLETED_SALES,
        3,
    )
    # Con tres ventas no hay cuartiles: los extremos son el mínimo y el máximo.
    assert (price.low_minor, price.high_minor, price.spread_basis_points) == (100, 300, None)


def test_recent_sales_are_preferred_when_there_are_enough() -> None:
    old = [_point(500, 45), _point(500, 50)]
    recent = [_point(p, 3) for p in (200, 210, 220)]
    price = _estimate(old + recent)
    assert (price.base_minor, price.window_days, price.sample_size) == (210, 30, 3)
    assert (price.sales_in_window, price.sales_recent) == (5, 3)
    price = _estimate(old + recent[:2])
    assert (price.window_days, price.sample_size, price.base_minor) == (60, 4, 355)


def test_window_is_configurable() -> None:
    points = [_point(100, 45)]
    assert _estimate(points).sample_size == 1
    assert _estimate(points, AnalysisConfig(sales_window_days=30)) is None


def test_median_resists_one_extreme_sale() -> None:
    price = _estimate([_point(p, 2) for p in (178, 180, 182, 184, 2000)])
    assert price.base_minor == 182 and price.high_minor == 184


def test_asking_prices_are_only_a_reference() -> None:
    price = _estimate([_point(300, 1, ASK), _point(250, 2, LISTING), _point(280, 2, LISTING)])
    assert price.basis is PriceBasis.ASKING_PRICES
    assert (price.low_minor, price.base_minor, price.high_minor) == (250, 250, 280)
    assert price.sales_in_window == 0 and price.spread_basis_points is None


def test_old_future_and_bid_prices_are_not_used() -> None:
    assert _estimate([]) is None
    points = [_point(100, 61), _point(100, -1), _point(100, 31, ASK), _point(100, 1, BID)]
    assert _estimate(points) is None


def test_comparables_are_filtered_by_currency_condition_and_region() -> None:
    found = select_comparables(
        [
            _point(100, 1, region="es"),
            _point(101, 1),
            _point(102, 1, currency="USD"),
            _point(103, 1, condition=Condition.USED),
            _point(104, 1, condition=Condition.UNKNOWN),
            _point(105, 1, region="US"),
            _point(106, 1, BID),
        ],
        Condition.NEW,
        "ES",
    )
    assert [p.price_minor for p in found.points] == [100, 101]
    assert (found.other_currency, found.other_condition, found.other_region) == (1, 2, 1)
    assert found.excluded == 4


@pytest.mark.parametrize(("second", "conflict"), [(20000, False), (30000, True)])
def test_conflicting_sources(second: int, conflict: bool) -> None:
    points = [_point(18000, 1, source="A"), _point(18200, 2, source="A")]
    points += [_point(second, 1, source="B"), _point(second, 2, source="B")]
    assert _estimate(points).sources_conflict is conflict
