"""Casos del documento 04, §9."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.analysis import AnalysisRequest, analyze, is_fee_verified
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, Confidence, ObservationType, Recommendation
from app.domain.pricing import PricePoint
from app.domain.profitability import AcquisitionCosts, Scenario, SellingCosts

NOW = datetime(2026, 12, 1, tzinfo=UTC)
REQUEST = AnalysisRequest(
    AcquisitionCosts(10000, 500), SellingCosts(1000, 500), region="ES", fee_verified_at=NOW
)


def _sales(*prices: int, first_day: int = 1, **changes) -> list[PricePoint]:
    values = {"region": "ES", "source": "A"} | changes
    return [
        PricePoint(
            price,
            NOW - timedelta(days=first_day + i),
            ObservationType.COMPLETED_SALE,
            **values,
        )
        for i, price in enumerate(prices)
    ]


def _codes(analysis) -> set[str]:
    return {r.code for r in analysis.risks if r.detected}


GOOD = _sales(*[18000, 18200, 17900, 18100, 18300] * 2)


def test_good_opportunity_is_reviewed() -> None:
    result = analyze(GOOD, REQUEST, NOW)
    assert result.recommendation is Recommendation.REVIEW and result.reasons == ()
    assert result.confidence is Confidence.HIGH
    assert result.score == sum(c.points for c in result.components) >= 90
    assert _codes(result) == set()
    # Los riesgos generales se muestran siempre, aunque los datos sean buenos.
    assert {r.code for r in result.risks} == {
        "returns",
        "availability",
        "order_cancelled",
        "taxes",
    }


def test_sale_below_cost_is_discarded() -> None:
    result = analyze(_sales(*[9000] * 10), REQUEST, NOW)
    assert result.recommendation is Recommendation.DISCARD and result.score == 0
    assert result.scenarios[Scenario.BASE].profit_minor < 0
    assert "no deja beneficio" in result.reasons[0]


def test_small_positive_margin_is_not_recommended() -> None:
    result = analyze(_sales(*[12800] * 10), REQUEST, NOW)
    assert 0 < result.scenarios[Scenario.BASE].profit_minor < 200
    assert result.scenarios[Scenario.CONSERVATIVE].profit_minor < 0
    assert result.recommendation is Recommendation.WATCH
    assert "conservador" in result.reasons[0]


def test_higher_fee_than_expected_removes_the_profit() -> None:
    expensive = replace(REQUEST, selling=SellingCosts(4000, 500))
    result = analyze(GOOD, expensive, NOW)
    assert result.scenarios[Scenario.BASE].profit_minor < 0
    assert result.recommendation is Recommendation.DISCARD


def test_only_listings_are_insufficient_even_with_high_margin() -> None:
    listings = [replace(p, observation_type=ObservationType.ACTIVE_LISTING) for p in GOOD]
    result = analyze(listings, REQUEST, NOW)
    assert result.recommendation is Recommendation.INSUFFICIENT_DATA
    assert result.confidence is Confidence.LOW
    points = {c.name: c.points for c in result.components}
    assert points["Demanda"] == points["Liquidez"] == points["Calidad y frescura"] == 0
    assert "precios pedidos" in result.reasons[0]


def test_single_extreme_sale_is_insufficient() -> None:
    result = analyze(_sales(90000), REQUEST, NOW)
    assert result.recommendation is Recommendation.INSUFFICIENT_DATA
    assert "Solo hay 1 de las 3" in result.reasons[0]
    assert "few_sales" in _codes(result)


def test_old_sales_do_not_count_but_are_mentioned() -> None:
    result = analyze(_sales(*[18000] * 10, first_day=70), REQUEST, NOW)
    assert result.price is None and result.score is None and result.scenarios == {}
    assert result.recommendation is Recommendation.INSUFFICIENT_DATA
    assert any("demasiado antiguas" in reason for reason in result.reasons)


def test_ageing_sales_lower_score_and_confidence() -> None:
    result = analyze(_sales(*[18000] * 10, first_day=45), REQUEST, NOW)
    assert result.confidence is Confidence.LOW
    assert result.recommendation is not Recommendation.REVIEW
    assert "old_data" in _codes(result)
    assert result.score < analyze(GOOD, REQUEST, NOW).score


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"currency": "USD"}, None), ({"condition": Condition.USED}, "condition")],
)
def test_other_currency_or_condition_is_never_mixed(changes, code) -> None:
    result = analyze(_sales(*[18000] * 5, **changes), REQUEST, NOW)
    assert result.recommendation is Recommendation.INSUFFICIENT_DATA
    assert any("descartado 5" in reason for reason in result.reasons)
    assert code is None or code in _codes(result)
    mixed = analyze(GOOD + _sales(*[99000] * 5, **changes), REQUEST, NOW)
    assert mixed.price == analyze(GOOD, REQUEST, NOW).price


def test_unknown_shipping_is_insufficient() -> None:
    result = analyze(GOOD, replace(REQUEST, selling=SellingCosts(1000, None)), NOW)
    assert result.recommendation is Recommendation.INSUFFICIENT_DATA
    assert result.score is None
    assert result.reasons == ("Costes desconocidos: envío de salida.",)
    assert result.scenarios[Scenario.BASE].sale_price_minor > 0


def test_contradictory_sources_block_the_recommendation() -> None:
    points = _sales(*[18000] * 5) + _sales(*[30000] * 5, source="B")
    result = analyze(points, REQUEST, NOW)
    assert "source_conflict" in _codes(result)
    assert result.confidence is Confidence.LOW
    assert result.recommendation is not Recommendation.REVIEW


def test_unknown_region_and_manual_fee_are_flagged() -> None:
    points = [replace(p, region=None) for p in GOOD]
    result = analyze(points, replace(REQUEST, fee_verified_at=None), NOW)
    assert {"region", "unverified_fee"} <= _codes(result)
    assert result.score < analyze(GOOD, REQUEST, NOW).score


def test_fee_verification_expires_and_cannot_be_in_the_future() -> None:
    config = AnalysisConfig()
    assert is_fee_verified(NOW - timedelta(days=180), NOW, config)
    assert not is_fee_verified(NOW - timedelta(days=181), NOW, config)
    assert not is_fee_verified(NOW + timedelta(seconds=1), NOW, config)
    assert not is_fee_verified(None, NOW, config)


def test_weights_are_configurable() -> None:
    config = AnalysisConfig(margin_points=100, demand_points=0, liquidity_points=0,
                            quality_points=0, risk_points=0)  # fmt: skip
    result = analyze(GOOD, replace(REQUEST, config=config), NOW)
    assert [c.max_points for c in result.components] == [100, 0, 0, 0, 0]
