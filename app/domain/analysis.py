"""Motor de análisis: une precio, costes, puntuación y riesgos en un resultado.

Es puro: con las mismas entradas da siempre el mismo resultado y solo mira
observaciones anteriores o iguales a ``as_of``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, Confidence, ObservationType, Recommendation
from app.domain.pricing import (
    Comparables,
    PriceBasis,
    PricePoint,
    SalePriceEstimate,
    estimate_sale_price,
    normalize_region,
    select_comparables,
)
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitEstimate,
    Scenario,
    SellingCosts,
    estimate_scenarios,
    missing_costs,
)
from app.domain.scoring import (
    ScoreComponent,
    assess_confidence,
    percent,
    score_demand,
    score_liquidity,
    score_margin,
    score_quality,
    score_risk,
)


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    """Lo que el usuario quiere evaluar, sin los datos de mercado."""

    acquisition: AcquisitionCosts
    selling: SellingCosts
    condition: Condition = Condition.NEW
    region: str | None = None
    fee_verified_at: datetime | None = None
    config: AnalysisConfig = field(default_factory=AnalysisConfig)


@dataclass(frozen=True, slots=True)
class Risk:
    code: str
    message: str
    # ``True`` si lo indican los datos de este cálculo; ``False`` si afecta a cualquiera.
    detected: bool


@dataclass(frozen=True, slots=True)
class Analysis:
    price: SalePriceEstimate | None
    scenarios: dict[Scenario, ProfitEstimate]  # vacío si no hay precio
    score: int | None  # ``None`` si no hay beneficio que puntuar
    components: tuple[ScoreComponent, ...]
    confidence: Confidence
    recommendation: Recommendation
    reasons: tuple[str, ...]  # por qué no se recomienda revisar la compra
    risks: tuple[Risk, ...]
    comparables: Comparables


def is_fee_verified(verified_at: datetime | None, as_of: datetime, config: AnalysisConfig) -> bool:
    """Una verificación futura o caducada no cuenta."""
    if verified_at is None:
        return False
    return timedelta(0) <= as_of - verified_at <= timedelta(days=config.fee_max_age_days)


def _has_older_sales(points: Sequence[PricePoint], as_of: datetime, config: AnalysisConfig) -> bool:
    start = as_of - timedelta(days=config.sales_window_days)
    return any(
        p.observation_type is ObservationType.COMPLETED_SALE and p.observed_at < start
        for p in points
    )


def _insufficiency(
    price: SalePriceEstimate | None,
    comparables: Comparables,
    has_older: bool,
    request: AnalysisRequest,
) -> list[str]:
    config = request.config
    reasons = []
    if price is None:
        reasons.append("No hay precios comparables recientes.")
    elif price.basis is PriceBasis.ASKING_PRICES:
        reasons.append(
            "No hay ventas completadas: los anuncios son precios pedidos y solo sirven de "
            "referencia."
        )
    elif price.sample_size < config.min_comparable_sales:
        reasons.append(
            f"Solo hay {price.sample_size} de las {config.min_comparable_sales} ventas "
            "comparables necesarias."
        )
    if reasons and has_older:
        reasons.append(
            f"Hay ventas de hace más de {config.sales_window_days} días, demasiado antiguas "
            "para usarlas."
        )
    if reasons and comparables.excluded:
        reasons.append(
            f"Se han descartado {comparables.excluded} observaciones por moneda, condición "
            "o región distintas."
        )
    if missing := missing_costs(request.acquisition, request.selling):
        reasons.append(f"Costes desconocidos: {', '.join(missing)}.")
    return reasons


def _recommend(
    scenarios: dict[Scenario, ProfitEstimate],
    score: int | None,
    confidence: Confidence,
    insufficient: list[str],
    config: AnalysisConfig,
) -> tuple[Recommendation, list[str]]:
    if insufficient or score is None:
        return Recommendation.INSUFFICIENT_DATA, insufficient
    if scenarios[Scenario.BASE].profit_minor <= 0:
        return Recommendation.DISCARD, ["El escenario base no deja beneficio."]
    if score < config.watch_min_score:
        return Recommendation.DISCARD, [f"Puntuación inferior a {config.watch_min_score}."]
    reasons = []
    if scenarios[Scenario.CONSERVATIVE].profit_minor <= 0:
        reasons.append("El escenario conservador no deja beneficio.")
    if confidence is Confidence.LOW:
        reasons.append("La confianza en los datos es baja.")
    if score < config.review_min_score:
        reasons.append(f"Puntuación inferior a {config.review_min_score}.")
    return (Recommendation.WATCH if reasons else Recommendation.REVIEW), reasons


def assess_risks(
    price: SalePriceEstimate | None,
    comparables: Comparables,
    request: AnalysisRequest,
    as_of: datetime,
) -> tuple[Risk, ...]:
    config = request.config
    risks: list[Risk] = []

    def detected(code: str, message: str) -> None:
        risks.append(Risk(code, message, True))

    spread = price.spread_basis_points if price else None
    if spread is None:
        detected("uncertain_price", "Precio de venta incierto: no se puede medir su variación.")
    elif spread > config.high_confidence_spread_basis_points:
        detected(
            "uncertain_price",
            f"Precio de venta incierto: el rango intercuartílico es del {percent(spread)}.",
        )
    if not is_fee_verified(request.fee_verified_at, as_of, config):
        detected("unverified_fee", "Comisión no verificada o con la verificación caducada.")
    sales = price.sales_in_window if price else 0
    if sales < config.high_confidence_sales:
        detected("few_sales", f"Pocas ventas comparables: {sales}.")
    if price and price.latest_age_days > config.medium_confidence_days:
        detected(
            "old_data",
            f"Observaciones antiguas: la última es de hace {price.latest_age_days} días.",
        )
    if price and price.sources_conflict:
        detected("source_conflict", "Las fuentes dan precios muy distintos entre sí.")
    if comparables.other_region:
        detected(
            "region",
            f"Se han descartado {comparables.other_region} observaciones de otra región.",
        )
    elif price and (
        normalize_region(request.region) is None or price.known_region_count < price.sample_size
    ):
        detected("region", "Región sin indicar en el cálculo o en parte de los datos.")
    if request.condition is not Condition.NEW:
        detected("condition", "Producto usado: su estado concreto cambia el precio.")
    elif comparables.other_condition:
        detected(
            "condition",
            f"Se han descartado {comparables.other_condition} observaciones de otra condición "
            "o de condición desconocida.",
        )
    if price and price.sales_recent:
        days = config.recent_window_days // price.sales_recent
        pace = f"consta una venta cada {max(days, 1)} días aproximadamente"
    else:
        pace = "no consta ninguna venta reciente"
    if not price or price.sales_recent < config.liquidity_full_sales:
        detected("capital_lockup", f"El capital puede quedar inmovilizado: {pace}.")

    reserve = percent(config.return_reserve_basis_points)
    general = (
        ("returns", f"Una devolución puede costar más que la reserva aplicada ({reserve})."),
        ("availability", "La disponibilidad real a ese precio de compra no está comprobada."),
        ("order_cancelled", "La tienda puede cancelar el pedido."),
        ("taxes", "No incluye costes fiscales ni de actividad que no hayas indicado."),
    )
    risks += [Risk(code, message, False) for code, message in general]
    return tuple(risks)


def analyze(points: Sequence[PricePoint], request: AnalysisRequest, as_of: datetime) -> Analysis:
    """Evalúa una compra con la información disponible en ``as_of``."""
    config = request.config
    known = [p for p in points if p.observed_at <= as_of]
    start = as_of - timedelta(days=max(config.sales_window_days, config.listings_window_days))
    comparables = select_comparables(
        [p for p in known if p.observed_at >= start], request.condition, request.region
    )
    has_older = _has_older_sales(
        select_comparables(known, request.condition, request.region).points, as_of, config
    )
    price = estimate_sale_price(comparables.points, as_of, config)
    scenarios = (
        estimate_scenarios(price, request.acquisition, request.selling, config) if price else {}
    )
    base = scenarios.get(Scenario.BASE)
    components = (
        score_margin(base.margin_basis_points if base else None, config),
        score_demand(price.sales_in_window if price else 0, config),
        score_liquidity(price.sales_recent if price else 0, config),
        score_quality(price, config),
        score_risk(
            price.spread_basis_points if price else None,
            is_fee_verified(request.fee_verified_at, as_of, config),
            config,
        ),
    )
    score = None
    if base is not None and base.profit_minor is not None:
        # Sin beneficio estimado no hay puntuación que valga, por buenos que sean los datos.
        score = sum(c.points for c in components) if base.profit_minor > 0 else 0
    confidence = assess_confidence(price, config)
    insufficient = _insufficiency(price, comparables, has_older, request)
    recommendation, reasons = _recommend(scenarios, score, confidence, insufficient, config)
    return Analysis(
        price=price,
        scenarios=scenarios,
        score=score,
        components=components,
        confidence=confidence,
        recommendation=recommendation,
        reasons=tuple(reasons),
        risks=assess_risks(price, comparables, request, as_of),
        comparables=comparables,
    )
