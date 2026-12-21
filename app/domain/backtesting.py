"""Backtesting puro: decisiones pasadas simuladas sin información futura.

Cada decisión usa solo observaciones anteriores a su fecha. Las ventas
posteriores se miran después, únicamente para medir el error.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.domain.analysis import AnalysisRequest, analyze
from app.domain.models import ObservationType, Recommendation
from app.domain.pricing import (
    BASIS_POINTS,
    PricePoint,
    divide_half_up,
    median,
    select_comparables,
)
from app.domain.profitability import Scenario, estimate_profit

# Por debajo de este número de decisiones comparadas, el resultado es anecdótico.
MIN_MEASURED_DECISIONS = 30


@dataclass(frozen=True, slots=True)
class BacktestDecision:
    as_of: datetime
    recommendation: Recommendation
    score: int | None
    estimated_price_minor: int | None
    estimated_profit_minor: int | None
    later_sales: int
    horizon_complete: bool
    actual_price_minor: int | None  # mediana de las ventas posteriores
    actual_profit_minor: int | None  # mismos costes, con el precio posterior

    @property
    def is_measurable(self) -> bool:
        """Solo se miden estimaciones que el motor considera suficientes."""
        return (
            self.recommendation is not Recommendation.INSUFFICIENT_DATA
            and self.actual_price_minor is not None
        )


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    decisions: int
    insufficient: int
    measured: int
    mean_absolute_error_minor: int | None
    mean_absolute_error_basis_points: int | None
    optimistic_basis_points: int | None  # % de estimaciones por encima del precio posterior
    mean_estimated_profit_minor: int | None
    mean_actual_profit_minor: int | None
    reviewed: int  # decisiones medidas que se recomendaron revisar
    reviewed_with_loss: int
    small_sample: bool


@dataclass(frozen=True, slots=True)
class BacktestReport:
    decisions: tuple[BacktestDecision, ...]
    metrics: BacktestMetrics


def _known_at(point: PricePoint, as_of: datetime, only_recorded: bool) -> bool:
    if point.observed_at > as_of:
        return False
    return not only_recorded or (point.recorded_at is not None and point.recorded_at <= as_of)


def _decide(
    points: Sequence[PricePoint],
    request: AnalysisRequest,
    as_of: datetime,
    horizon: timedelta,
    now: datetime,
    only_recorded: bool,
) -> BacktestDecision:
    analysis = analyze([p for p in points if _known_at(p, as_of, only_recorded)], request, as_of)
    base = analysis.scenarios.get(Scenario.BASE)

    complete = as_of + horizon <= now
    later = [
        p.price_minor
        for p in select_comparables(points, request.condition, request.region).points
        if p.observation_type is ObservationType.COMPLETED_SALE
        and as_of < p.observed_at <= as_of + horizon
    ]
    actual_price = median(later) if complete and later else None
    actual_profit = None
    if actual_price is not None:
        actual_profit = estimate_profit(
            actual_price,
            request.acquisition,
            request.selling,
            request.config.return_reserve_basis_points,
        ).profit_minor
    return BacktestDecision(
        as_of=as_of,
        recommendation=analysis.recommendation,
        score=analysis.score,
        estimated_price_minor=base.sale_price_minor if base else None,
        estimated_profit_minor=base.profit_minor if base else None,
        later_sales=len(later),
        horizon_complete=complete,
        actual_price_minor=actual_price,
        actual_profit_minor=actual_profit,
    )


def _mean(values: Sequence[int]) -> int | None:
    return divide_half_up(sum(values), len(values)) if values else None


def measure(decisions: Sequence[BacktestDecision]) -> BacktestMetrics:
    measured = [d for d in decisions if d.is_measurable]
    errors = [abs(d.estimated_price_minor - d.actual_price_minor) for d in measured]
    relative = [
        divide_half_up(error * BASIS_POINTS, d.actual_price_minor)
        for error, d in zip(errors, measured, strict=True)
    ]
    optimistic = sum(d.estimated_price_minor > d.actual_price_minor for d in measured)
    reviewed = [d for d in measured if d.recommendation is Recommendation.REVIEW]
    return BacktestMetrics(
        decisions=len(decisions),
        insufficient=sum(d.recommendation is Recommendation.INSUFFICIENT_DATA for d in decisions),
        measured=len(measured),
        mean_absolute_error_minor=_mean(errors),
        mean_absolute_error_basis_points=_mean(relative),
        optimistic_basis_points=(
            divide_half_up(optimistic * BASIS_POINTS, len(measured)) if measured else None
        ),
        mean_estimated_profit_minor=_mean([d.estimated_profit_minor for d in measured]),
        mean_actual_profit_minor=_mean([d.actual_profit_minor for d in measured]),
        reviewed=len(reviewed),
        reviewed_with_loss=sum(d.actual_profit_minor <= 0 for d in reviewed),
        small_sample=len(measured) < MIN_MEASURED_DECISIONS,
    )


def run_backtest(
    points: Sequence[PricePoint],
    request: AnalysisRequest,
    dates: Sequence[datetime],
    *,
    horizon: timedelta,
    now: datetime,
    only_recorded: bool = False,
) -> BacktestReport:
    """Repite el análisis en cada fecha y lo compara con las ventas del horizonte.

    ``only_recorded`` exige además que el dato ya estuviera guardado en la base
    en esa fecha: es la prueba más estricta, pero descarta el histórico importado
    después.
    """
    decisions = tuple(
        _decide(points, request, as_of, horizon, now, only_recorded) for as_of in dates
    )
    return BacktestReport(decisions, measure(decisions))
