"""Casos de uso de oportunidades: reunir datos, calcular y guardar.

Las fórmulas viven en el dominio (``profitability`` y ``scoring``). Aquí se
eligen las observaciones y se guarda todo lo necesario para repetir el cálculo.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, joinedload

from app.application.errors import ConflictError, RuleViolation, get_or_fail
from app.application.products import get_variant
from app.domain.models import Condition, ObservationType, OpportunityStatus, SourceType
from app.domain.money import BASE_CURRENCY, Money
from app.domain.profitability import (
    SALES_WINDOW,
    AcquisitionCosts,
    PriceBasis,
    PricePoint,
    ProfitabilityError,
    ProfitEstimate,
    SalePriceEstimate,
    SellingCosts,
    estimate_profit,
    estimate_sale_price,
)
from app.domain.scoring import (
    CALCULATION_VERSION,
    ScoreResult,
    initial_status,
    percent,
    score_opportunity,
)
from app.infrastructure.database.models import (
    MarketObservation,
    Opportunity,
    Source,
    Variant,
)

OPEN_STATUSES = (OpportunityStatus.WATCH.value, OpportunityStatus.REVIEW.value)
ESTIMATE_WARNING = "Estimación, no beneficio realizado: precios y costes pueden variar."


@dataclass(frozen=True, slots=True)
class Evaluation:
    price: SalePriceEstimate
    profit: ProfitEstimate
    score: ScoreResult


def evaluate_inputs(inputs: dict[str, Any]) -> Evaluation:
    """Calcula solo a partir de las entradas guardadas; mismo dato, mismo resultado."""
    if inputs["version"] != CALCULATION_VERSION:
        raise RuleViolation(f"Cálculo hecho con otra versión de fórmula: {inputs['version']}")
    points = [
        PricePoint(
            o["price_minor"],
            datetime.fromisoformat(o["observed_at"]),
            ObservationType(o["type"]),
        )
        for o in inputs["observations"]
    ]
    try:
        price = estimate_sale_price(points, datetime.fromisoformat(inputs["as_of"]))
        if price is None:
            raise RuleViolation("No hay precios de mercado recientes para estimar la venta")
        profit = estimate_profit(
            price.price_minor,
            AcquisitionCosts(**inputs["acquisition"]),
            SellingCosts(**inputs["selling"]),
        )
    except ProfitabilityError as exc:
        raise RuleViolation(str(exc)) from exc
    return Evaluation(price, profit, score_opportunity(profit, price))


def _explain(evaluation: Evaluation, inputs: dict[str, Any], is_demo: bool) -> str:
    price, profit, score = evaluation.price, evaluation.profit, evaluation.score

    def eur(minor: int) -> str:
        return str(Money(minor, BASE_CURRENCY))

    if price.basis is PriceBasis.COMPLETED_SALES:
        basis = f"mediana de {price.sample_size} ventas completadas (90 días)"
    else:
        basis = f"anuncio más barato de {price.sample_size} (30 días); no hay ventas completadas"
    fee = percent(inputs["selling"]["fee_basis_points"])
    lines = ["DATOS FICTICIOS de demostración."] if is_demo else []
    lines += [
        ESTIMATE_WARNING,
        f"Venta estimada: {eur(price.price_minor)} — {basis}.",
        f"Coste de adquisición: {eur(profit.acquisition_cost_minor)}.",
        f"Comisiones: {eur(profit.fees_minor)} ({fee} más fijo); "
        f"envío: {eur(profit.shipping_minor)}; otros: {eur(profit.other_costs_minor)}.",
        f"Beneficio estimado: {eur(profit.profit_minor)}; "
        f"ROI estimado: {percent(profit.roi_basis_points)}.",
        f"Puntuación {score.score}/100 (fórmula {inputs['version']}):",
    ]
    lines += [f"- {c.name}: {c.points}/{c.max_points} ({c.reason})" for c in score.components]
    lines += [f"- {note}" for note in score.notes]
    if inputs["excluded_observations"]:
        lines.append(
            f"Se excluyen {inputs['excluded_observations']} observaciones de otra moneda, "
            "otra condición o condición desconocida."
        )
    return "\n".join(lines)


def _market_inputs(
    session: Session, variant: Variant, condition: Condition, as_of: datetime
) -> tuple[list[MarketObservation], int, bool]:
    """Observaciones utilizables, cuántas se excluyen y si son de demostración."""
    rows = session.execute(
        select(MarketObservation, Source.source_type)
        .join(Source)
        .where(
            MarketObservation.variant_id == variant.id,
            MarketObservation.observed_at >= as_of - SALES_WINDOW,
            MarketObservation.observed_at <= as_of,
            MarketObservation.observation_type.in_(
                [
                    ObservationType.COMPLETED_SALE.value,
                    ObservationType.ACTIVE_LISTING.value,
                    ObservationType.ASK.value,
                ]
            ),
        )
        .order_by(MarketObservation.observed_at, MarketObservation.id)
    ).all()
    # Los datos ficticios nunca se mezclan con los reales.
    real = [obs for obs, kind in rows if kind != SourceType.DEMO.value]
    is_demo = bool(rows) and not real
    candidates = real or [obs for obs, _ in rows]
    usable = [
        obs
        for obs in candidates
        if obs.currency == BASE_CURRENCY and obs.condition == condition.value
    ]
    return usable, len(candidates) - len(usable), is_demo


def calculate_opportunity(
    session: Session,
    variant_id: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    condition: Condition = Condition.NEW,
    now: datetime | None = None,
) -> Opportunity:
    """Calcula y guarda una oportunidad en EUR. El llamador hace ``commit``.

    Las oportunidades abiertas anteriores de la misma variante pasan a
    ``expired``: se conservan como historial.
    """
    now = now or datetime.now(UTC)
    if acquisition.quantity != 1:
        raise RuleViolation("Las oportunidades se calculan por unidad")
    variant = get_variant(session, variant_id)
    observations, excluded, is_demo = _market_inputs(session, variant, Condition(condition), now)
    if not observations:
        detail = f" ({excluded} excluidas por moneda o condición)" if excluded else ""
        raise RuleViolation(f"No hay precios de mercado utilizables para esta variante{detail}")
    inputs: dict[str, Any] = {
        "version": CALCULATION_VERSION,
        "as_of": now.isoformat(),
        "currency": BASE_CURRENCY,
        "condition": Condition(condition).value,
        "acquisition": asdict(acquisition),
        "selling": asdict(selling),
        "excluded_observations": excluded,
        "observations": [
            {
                "id": obs.id,
                "type": obs.observation_type,
                "price_minor": obs.price_minor,
                "observed_at": obs.observed_at.isoformat(),
            }
            for obs in observations
        ],
    }
    evaluation = evaluate_inputs(inputs)
    session.execute(
        update(Opportunity)
        .where(Opportunity.variant_id == variant.id, Opportunity.status.in_(OPEN_STATUSES))
        .values(status=OpportunityStatus.EXPIRED.value)
    )
    opportunity = Opportunity(
        variant=variant,
        calculated_at=now,
        currency=BASE_CURRENCY,
        estimated_sale_price_minor=evaluation.profit.sale_price_minor,
        estimated_fees_minor=evaluation.profit.fees_minor,
        estimated_shipping_minor=evaluation.profit.shipping_minor,
        estimated_other_costs_minor=evaluation.profit.other_costs_minor,
        estimated_profit_minor=evaluation.profit.profit_minor,
        estimated_roi_basis_points=evaluation.profit.roi_basis_points,
        score=evaluation.score.score,
        confidence=evaluation.score.confidence.value,
        status=initial_status(evaluation.score).value,
        calculation_version=CALCULATION_VERSION,
        explanation=_explain(evaluation, inputs, is_demo),
        calculation_inputs=json.dumps(inputs),
        uses_demo_data=is_demo,
    )
    session.add(opportunity)
    session.flush()
    return opportunity


def get_opportunity(session: Session, opportunity_id: int) -> Opportunity:
    return get_or_fail(session, Opportunity, opportunity_id, "una oportunidad")


def list_opportunities(
    session: Session, *, include_closed: bool = False, min_score: int = 0
) -> list[Opportunity]:
    """De mayor a menor puntuación; por defecto, solo las abiertas."""
    query = select(Opportunity).options(joinedload(Opportunity.variant).joinedload(Variant.product))
    if not include_closed:
        query = query.where(Opportunity.status.in_(OPEN_STATUSES))
    if min_score:
        query = query.where(Opportunity.score >= min_score)
    return list(
        session.scalars(query.order_by(Opportunity.score.desc(), Opportunity.calculated_at.desc()))
    )


def set_opportunity_status(
    session: Session, opportunity_id: int, status: OpportunityStatus
) -> Opportunity:
    """Cambia el estado a mano. ``purchased`` solo se alcanza registrando la compra."""
    opportunity = get_opportunity(session, opportunity_id)
    status = OpportunityStatus(status)
    if status is OpportunityStatus.PURCHASED:
        raise RuleViolation("Registra la compra para marcar la oportunidad como comprada")
    if opportunity.status in (OpportunityStatus.PURCHASED.value, OpportunityStatus.EXPIRED.value):
        raise ConflictError(f"La oportunidad ya está cerrada ({opportunity.status})")
    opportunity.status = status.value
    session.flush()
    return opportunity
