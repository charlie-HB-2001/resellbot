import pytest

from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Confidence
from app.domain.pricing import PriceBasis, SalePriceEstimate
from app.domain.scoring import (
    assess_confidence,
    percent,
    score_demand,
    score_liquidity,
    score_margin,
    score_quality,
    score_risk,
    summarize_shortfalls,
)

CONFIG = AnalysisConfig()


def _price(basis=PriceBasis.COMPLETED_SALES, sample=10, age=1, half=1000, conflict=False, region=0):
    return SalePriceEstimate(
        basis=basis,
        low_minor=20000 - half,
        base_minor=20000,
        high_minor=20000 + half,
        sample_size=sample,
        window_days=30,
        latest_age_days=age,
        sales_in_window=sample,
        sales_recent=sample,
        q1_minor=20000 - half if sample >= 4 else None,
        q3_minor=20000 + half if sample >= 4 else None,
        sources_conflict=conflict,
        known_region_count=region,
    )


@pytest.mark.parametrize(
    ("margin", "points"), [(None, 0), (-500, 0), (0, 0), (1250, 15), (2500, 30), (9000, 30)]
)
def test_margin(margin, points) -> None:
    component = score_margin(margin, CONFIG)
    assert (component.points, component.max_points) == (points, 30)


@pytest.mark.parametrize(("sales", "points"), [(0, 0), (1, 2), (5, 12), (10, 25), (50, 25)])
def test_demand(sales, points) -> None:
    component = score_demand(sales, CONFIG)
    assert (component.points, component.max_points) == (points, 25)


@pytest.mark.parametrize(("sales", "points"), [(0, 0), (4, 10), (8, 20), (30, 20)])
def test_liquidity(sales, points) -> None:
    component = score_liquidity(sales, CONFIG)
    assert (component.points, component.max_points) == (points, 20)


@pytest.mark.parametrize(
    ("price", "points"),
    [
        (None, 0),
        (_price(basis=PriceBasis.ASKING_PRICES), 0),
        (_price(age=7), 10),  # sin región conocida no suma esos 5 puntos
        (_price(age=7, region=5), 12),
        (_price(age=7, region=10), 15),
        (_price(age=7, region=10, conflict=True), 10),
        (_price(age=60), 0),
    ],
)
def test_quality(price, points) -> None:
    component = score_quality(price, CONFIG)
    assert (component.points, component.max_points) == (points, 15)


@pytest.mark.parametrize(
    ("spread", "verified", "points"),
    [(None, False, 0), (None, True, 4), (1000, False, 6), (1000, True, 10), (2500, False, 3)],
)
def test_risk(spread, verified, points) -> None:
    component = score_risk(spread, verified, CONFIG)
    assert (component.points, component.max_points) == (points, 10)


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        (_price(age=14), Confidence.HIGH),
        (_price(age=14, half=2001), Confidence.MEDIUM),
        (_price(sample=3, age=30), Confidence.MEDIUM),
        (_price(sample=2), Confidence.LOW),
        (_price(age=31), Confidence.LOW),
        (_price(conflict=True), Confidence.LOW),
        (_price(basis=PriceBasis.ASKING_PRICES), Confidence.LOW),
        (None, Confidence.LOW),
    ],
)
def test_confidence(price, expected) -> None:
    assert assess_confidence(price, CONFIG) is expected


def test_summary_explains_what_lowers_the_score() -> None:
    components = [score_demand(2, CONFIG), score_quality(_price(sample=2, age=45), CONFIG)]
    assert summarize_shortfalls(components) == (
        "Puntuación reducida porque solo hay 2 ventas comparables y los datos tienen 45 días."
    )
    assert summarize_shortfalls([score_demand(10, CONFIG)]) is None


def test_percent_format() -> None:
    assert [percent(v) for v in (1808, -50, 0)] == ["18,08 %", "-0,50 %", "0,00 %"]


@pytest.mark.parametrize(
    "changes",
    [
        {"margin_points": 31},
        {"recent_window_days": 61},
        {"min_comparable_sales": 0},
        {"review_min_score": 20},
        {"sales_window_days": -1},
        {"demand_full_sales": 0},
        {"volatility_low_basis_points": 5000},
        {"return_reserve_basis_points": 10001},
    ],
)
def test_invalid_configuration(changes) -> None:
    with pytest.raises(ValueError):
        AnalysisConfig(**changes)
