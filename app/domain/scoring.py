"""Puntuación explicable de oportunidades (0-100).

La fórmula está documentada en ``docs/OPORTUNIDADES.md``. Si cambia cualquier
peso, umbral o regla (también en ``profitability.py``) hay que cambiar
``CALCULATION_VERSION`` para poder distinguir los resultados antiguos.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.models import Confidence, OpportunityStatus
from app.domain.profitability import PriceBasis, ProfitEstimate, SalePriceEstimate

CALCULATION_VERSION = "v1"

ROI_POINTS, ROI_FULL_BASIS_POINTS = 40, 5_000  # 50 % de ROI
PROFIT_POINTS, PROFIT_FULL_MINOR = 25, 5_000  # 50 EUR
LIQUIDITY_POINTS, LIQUIDITY_FULL_SALES = 20, 10
FRESHNESS_POINTS, FRESH_DAYS, STALE_DAYS = 15, 7, 90
ASKING_PRICE_CAP = 40
REVIEW_MIN_SCORE = 60


@dataclass(frozen=True, slots=True)
class ScoreComponent:
    name: str
    points: int
    max_points: int
    reason: str


@dataclass(frozen=True, slots=True)
class ScoreResult:
    score: int
    confidence: Confidence
    components: tuple[ScoreComponent, ...]
    notes: tuple[str, ...]


def _linear(value: int, full: int, max_points: int) -> int:
    return min(max_points, max(0, value) * max_points // full)


def _confidence(price: SalePriceEstimate) -> Confidence:
    if price.basis is not PriceBasis.COMPLETED_SALES:
        return Confidence.LOW
    if (
        price.sample_size >= 10
        and price.latest_age_days <= 14
        and price.dispersion_basis_points <= 3_000
    ):
        return Confidence.HIGH
    if price.sample_size >= 3 and price.latest_age_days <= 30:
        return Confidence.MEDIUM
    return Confidence.LOW


def percent(basis_points: int) -> str:
    sign = "-" if basis_points < 0 else ""
    whole, rest = divmod(abs(basis_points), 100)
    return f"{sign}{whole},{rest:02d} %"


def score_opportunity(profit: ProfitEstimate, price: SalePriceEstimate) -> ScoreResult:
    from_sales = price.basis is PriceBasis.COMPLETED_SALES
    sales = price.sample_size if from_sales else 0
    age = price.latest_age_days
    if age <= FRESH_DAYS:
        freshness = FRESHNESS_POINTS
    else:
        freshness = max(0, FRESHNESS_POINTS * (STALE_DAYS - age) // (STALE_DAYS - FRESH_DAYS))

    components = (
        ScoreComponent(
            "Rentabilidad",
            _linear(profit.roi_basis_points, ROI_FULL_BASIS_POINTS, ROI_POINTS),
            ROI_POINTS,
            f"ROI estimado {percent(profit.roi_basis_points)}",
        ),
        ScoreComponent(
            "Beneficio",
            _linear(profit.profit_minor, PROFIT_FULL_MINOR, PROFIT_POINTS),
            PROFIT_POINTS,
            "beneficio estimado por unidad",
        ),
        ScoreComponent(
            "Liquidez",
            _linear(sales, LIQUIDITY_FULL_SALES, LIQUIDITY_POINTS),
            LIQUIDITY_POINTS,
            f"{sales} ventas completadas en 90 días",
        ),
        ScoreComponent(
            "Actualidad",
            freshness,
            FRESHNESS_POINTS,
            f"último dato de hace {age} días",
        ),
    )
    score = sum(c.points for c in components)
    notes: list[str] = []
    if not from_sales and score > ASKING_PRICE_CAP:
        score = ASKING_PRICE_CAP
        notes.append(f"Limitada a {ASKING_PRICE_CAP}: solo hay precios pedidos, no ventas")
    if profit.profit_minor <= 0:
        score = 0
        notes.append("Puntuación 0: no hay beneficio estimado")
    return ScoreResult(score, _confidence(price), components, tuple(notes))


def initial_status(result: ScoreResult) -> OpportunityStatus:
    """``review`` si merece revisión manual; ``watch`` en caso contrario."""
    if result.score >= REVIEW_MIN_SCORE and result.confidence is not Confidence.LOW:
        return OpportunityStatus.REVIEW
    return OpportunityStatus.WATCH
