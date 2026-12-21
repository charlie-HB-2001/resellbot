"""Puntuación explicable de oportunidades (0-100).

Cada subpuntuación es una función pura. La falta de información nunca suma
puntos. La fórmula está documentada en ``docs/OPORTUNIDADES.md``; si cambia
alguna regla del motor hay que cambiar ``CALCULATION_VERSION``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Confidence
from app.domain.pricing import PriceBasis, SalePriceEstimate

CALCULATION_VERSION = "v2"


@dataclass(frozen=True, slots=True)
class ScoreComponent:
    name: str
    points: int
    max_points: int
    reason: str
    # Por qué resta puntos de forma apreciable; ``None`` si no lo hace.
    shortfall: str | None = None


def percent(basis_points: int) -> str:
    sign = "-" if basis_points < 0 else ""
    whole, rest = divmod(abs(basis_points), 100)
    return f"{sign}{whole},{rest:02d} %"


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _linear(value: int, full: int, max_points: int) -> int:
    return min(max_points, max(0, value) * max_points // full)


def _decreasing(value: int, best: int, worst: int, max_points: int) -> int:
    """Máximo hasta ``best``, 0 desde ``worst`` y proporcional entre ambos."""
    if value <= best:
        return max_points
    return max(0, max_points * (worst - value) // (worst - best))


def _component(
    name: str, points: int, max_points: int, reason: str, shortfall: str
) -> ScoreComponent:
    low = points * 2 < max_points
    return ScoreComponent(name, points, max_points, reason, shortfall if low else None)


def score_margin(margin_basis_points: int | None, config: AnalysisConfig) -> ScoreComponent:
    maximum = config.margin_points
    if margin_basis_points is None:
        return ScoreComponent(
            "Margen neto", 0, maximum, "faltan costes", "no se puede calcular el margen"
        )
    text = percent(margin_basis_points)
    return _component(
        "Margen neto",
        _linear(margin_basis_points, config.margin_full_basis_points, maximum),
        maximum,
        f"margen neto estimado del {text} sobre la venta",
        "no hay margen" if margin_basis_points <= 0 else f"el margen neto es solo del {text}",
    )


def score_demand(sales_in_window: int, config: AnalysisConfig) -> ScoreComponent:
    maximum = config.demand_points
    if sales_in_window == 0:
        reason = "sin ventas completadas comparables"
        return ScoreComponent("Demanda", 0, maximum, reason, "no hay ventas completadas")
    sales = _plural(sales_in_window, "venta comparable", "ventas comparables")
    return _component(
        "Demanda",
        _linear(sales_in_window, config.demand_full_sales, maximum),
        maximum,
        f"{sales} en {config.sales_window_days} días",
        f"solo hay {sales}",
    )


def score_liquidity(sales_recent: int, config: AnalysisConfig) -> ScoreComponent:
    days = config.recent_window_days
    if sales_recent == 0:
        reason = shortfall = f"no consta ninguna venta en los últimos {days} días"
    else:
        pace = _plural(sales_recent, "venta", "ventas")
        reason = f"{pace} en los últimos {days} días"
        shortfall = f"el ritmo de venta es bajo ({pace} en {days} días)"
    return _component(
        "Liquidez",
        _linear(sales_recent, config.liquidity_full_sales, config.liquidity_points),
        config.liquidity_points,
        reason,
        shortfall,
    )


def score_quality(price: SalePriceEstimate | None, config: AnalysisConfig) -> ScoreComponent:
    """Dos tercios por frescura y uno por coherencia y región conocida."""
    maximum = config.quality_points
    if price is None or price.basis is not PriceBasis.COMPLETED_SALES:
        reason = "sin ventas completadas que valorar"
        return ScoreComponent("Calidad y frescura", 0, maximum, reason, None)
    fresh_max = maximum * 2 // 3
    age = _plural(price.latest_age_days, "día", "días")
    points = _decreasing(
        price.latest_age_days, config.fresh_days, config.sales_window_days, fresh_max
    )
    reason = f"última venta de hace {age}"
    shortfall = f"los datos tienen {age}"
    if price.sources_conflict:
        reason += "; las fuentes se contradicen"
        shortfall = "las fuentes se contradicen"
    else:
        points += (maximum - fresh_max) * price.known_region_count // price.sample_size
        reason += f"; región conocida en {price.known_region_count} de {price.sample_size}"
    return _component("Calidad y frescura", points, maximum, reason, shortfall)


def score_risk(
    spread_basis_points: int | None, fee_verified: bool, config: AnalysisConfig
) -> ScoreComponent:
    """El 60 % por estabilidad del precio y el 40 % por comisión verificada."""
    maximum = config.risk_points
    volatility_max = maximum * 3 // 5
    points, reasons, problems = 0, [], []
    if spread_basis_points is None:
        reasons.append("variación de precios desconocida")
        problems.append("no hay datos para medir la variación de precios")
    else:
        volatility = _decreasing(
            spread_basis_points,
            config.volatility_low_basis_points,
            config.volatility_high_basis_points,
            volatility_max,
        )
        points += volatility
        reasons.append(f"rango intercuartílico del {percent(spread_basis_points)}")
        if volatility * 2 < volatility_max:
            problems.append("los precios varían mucho")
    if fee_verified:
        points += maximum - volatility_max
        reasons.append("comisión verificada")
    else:
        reasons.append("comisión sin verificar")
        problems.append("la comisión no está verificada")
    return ScoreComponent(
        "Riesgo", points, maximum, "; ".join(reasons), " y ".join(problems) or None
    )


def assess_confidence(price: SalePriceEstimate | None, config: AnalysisConfig) -> Confidence:
    if (
        price is None
        or price.basis is not PriceBasis.COMPLETED_SALES
        or price.sources_conflict
        or price.sample_size < config.min_comparable_sales
    ):
        return Confidence.LOW
    spread = price.spread_basis_points
    if (
        price.sample_size >= config.high_confidence_sales
        and price.latest_age_days <= config.high_confidence_days
        and spread is not None
        and spread <= config.high_confidence_spread_basis_points
    ):
        return Confidence.HIGH
    if price.latest_age_days <= config.medium_confidence_days:
        return Confidence.MEDIUM
    return Confidence.LOW


def summarize_shortfalls(components: Sequence[ScoreComponent]) -> str | None:
    """Frase legible con lo que más ha reducido la puntuación."""
    reasons = [c.shortfall for c in components if c.shortfall]
    if not reasons:
        return None
    joined = ", ".join(reasons[:-1]) + (" y " if len(reasons) > 1 else "") + reasons[-1]
    return f"Puntuación reducida porque {joined}."
