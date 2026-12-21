"""Decisiones hipotéticas del modo simulación y medida de su acierto."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.application.errors import ConflictError, RuleViolation
from app.application.opportunities import get_opportunity, load_price_points
from app.domain.models import Condition, HypotheticalDecision, ObservationType, Recommendation
from app.domain.pricing import median, select_comparables
from app.domain.profitability import AcquisitionCosts, SellingCosts, estimate_profit
from app.infrastructure.database.models import Opportunity, SimulatedDecision, Variant

HORIZON = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class DecisionResult:
    decision: SimulatedDecision
    later_sales: int
    actual_price_minor: int | None  # mediana de las ventas del mes siguiente
    actual_profit_minor: int | None
    was_right: bool | None  # ``None`` mientras no se pueda comprobar


def record_decision(
    session: Session,
    opportunity_id: int,
    decision: HypotheticalDecision,
    *,
    simulation: bool,
    now: datetime | None = None,
) -> SimulatedDecision:
    """Anota qué habrías hecho. No crea ninguna compra. El llamador hace ``commit``."""
    if not simulation:
        raise ConflictError("Las decisiones hipotéticas solo se anotan en modo simulación")
    opportunity = get_opportunity(session, opportunity_id)
    if (
        opportunity.estimated_profit_minor is None
        or opportunity.recommendation == Recommendation.INSUFFICIENT_DATA.value
    ):
        raise RuleViolation("Con datos insuficientes no hay estimación que comprobar después")
    previous = session.scalar(
        select(SimulatedDecision).where(SimulatedDecision.opportunity_id == opportunity.id)
    )
    if previous is not None:
        if previous.decision == HypotheticalDecision(decision).value:
            return previous
        raise ConflictError("Ya anotaste una decisión sobre este cálculo y no se puede cambiar")
    record = SimulatedDecision(
        opportunity=opportunity,
        decision=HypotheticalDecision(decision).value,
        decided_at=now or datetime.now(UTC),
    )
    session.add(record)
    session.flush()
    return record


def evaluate_decisions(session: Session, now: datetime | None = None) -> list[DecisionResult]:
    """Compara cada decisión con las ventas de los 30 días siguientes, ya cumplidos."""
    now = now or datetime.now(UTC)
    records = session.scalars(
        select(SimulatedDecision)
        .options(
            joinedload(SimulatedDecision.opportunity)
            .joinedload(Opportunity.variant)
            .joinedload(Variant.product)
        )
        .order_by(SimulatedDecision.decided_at.desc())
    )
    return [_evaluate(session, record, now) for record in records]


def _evaluate(session: Session, record: SimulatedDecision, now: datetime) -> DecisionResult:
    opportunity = record.opportunity
    inputs = json.loads(opportunity.calculation_inputs)
    end = record.decided_at + HORIZON
    points, is_demo = load_price_points(
        session, opportunity.variant_id, record.decided_at, min(end, now)
    )
    comparable = select_comparables(points, Condition(inputs["condition"]), inputs["region"])
    later = [
        p.price_minor
        for p in comparable.points
        if p.observation_type is ObservationType.COMPLETED_SALE
        and p.observed_at > record.decided_at
    ]
    # No se juzga una estimación real con ventas ficticias, ni al revés.
    if end > now or not later or is_demo != opportunity.uses_demo_data:
        return DecisionResult(record, len(later), None, None, None)
    price = median(later)
    profit = estimate_profit(
        price,
        AcquisitionCosts(**inputs["acquisition"]),
        SellingCosts(**inputs["selling"]),
        inputs["config"]["return_reserve_basis_points"],
    ).profit_minor
    would_buy = record.decision == HypotheticalDecision.BUY.value
    return DecisionResult(record, len(later), price, profit, would_buy == (profit > 0))


def hit_rate(results: Sequence[DecisionResult]) -> tuple[int, int]:
    """Decisiones acertadas y decisiones que ya se pueden comprobar."""
    measured = [r for r in results if r.was_right is not None]
    return sum(r.was_right for r in measured), len(measured)
