import pytest

from app.domain.models import Confidence, OpportunityStatus
from app.domain.profitability import PriceBasis, ProfitEstimate, SalePriceEstimate
from app.domain.scoring import initial_status, percent, score_opportunity


def _score(profit=5000, roi=5000, basis=PriceBasis.COMPLETED_SALES, sample=10, age=1, spread=1000):
    return score_opportunity(
        ProfitEstimate(20000, 0, 0, 0, 10000, profit, roi),
        SalePriceEstimate(20000, basis, sample, age, spread),
    )


def test_maximum_score_and_explained_components() -> None:
    result = _score()
    assert result.score == 100 == sum(c.points for c in result.components)
    assert sum(c.max_points for c in result.components) == 100
    assert result.confidence is Confidence.HIGH
    assert initial_status(result) is OpportunityStatus.REVIEW


def test_partial_components() -> None:
    result = _score(profit=2500, roi=2500, sample=5, age=48)
    assert [c.points for c in result.components] == [20, 12, 10, 7]


def test_no_profit_scores_zero() -> None:
    assert _score(profit=0, roi=0).score == 0
    assert _score(profit=-100, roi=-50).score == 0


def test_asking_prices_are_capped_and_low_confidence() -> None:
    result = _score(basis=PriceBasis.ASKING_PRICES)
    assert (result.score, result.confidence) == (40, Confidence.LOW)
    assert "precios pedidos" in result.notes[0]
    assert initial_status(result) is OpportunityStatus.WATCH


@pytest.mark.parametrize(
    ("sample", "age", "spread", "expected"),
    [
        (10, 14, 3000, Confidence.HIGH),
        (10, 14, 3001, Confidence.MEDIUM),
        (3, 30, 0, Confidence.MEDIUM),
        (2, 1, 0, Confidence.LOW),
        (20, 31, 0, Confidence.LOW),
    ],
)
def test_confidence(sample, age, spread, expected) -> None:
    assert _score(sample=sample, age=age, spread=spread).confidence is expected


def test_percent_format() -> None:
    assert [percent(v) for v in (1808, -50, 0)] == ["18,08 %", "-0,50 %", "0,00 %"]
