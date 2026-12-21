"""Alertas informativas. Solo describen una oportunidad: no ejecutan nada."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application.opportunities import (
    ESTIMATE_WARNING,
    OPEN_STATUSES,
    RECOMMENDATION_LABELS,
)
from app.application.products import variant_label
from app.domain.models import Confidence, Recommendation
from app.domain.money import Money
from app.domain.scoring import percent
from app.infrastructure.database.models import Opportunity

logger = logging.getLogger(__name__)

# No se repite la alerta de una misma variante hasta pasado este tiempo.
ALERT_COOLDOWN = timedelta(hours=24)
CONFIDENCE_LABELS = {"low": "baja", "medium": "media", "high": "alta"}


class NotificationError(RuntimeError):
    """No se pudo enviar el mensaje. El texto nunca contiene credenciales."""


class Notifier(Protocol):
    def send(self, text: str) -> None:
        """Envía un texto o lanza ``NotificationError``."""


class AlertOutcome(StrEnum):
    SENT = "sent"
    DISABLED = "disabled"
    NOT_ELIGIBLE = "not_eligible"
    COOLDOWN = "cooldown"
    FAILED = "failed"


def format_alert(opportunity: Opportunity, *, simulation: bool) -> str:
    def money(minor: int) -> str:
        return str(Money(minor, opportunity.currency))

    analysis = opportunity.analysis
    conservative = analysis["scenarios"]["conservative"]["profit_minor"]
    roi = opportunity.estimated_roi_basis_points

    lines = ["[SIMULACIÓN]"] if simulation else []
    lines += [
        f"{RECOMMENDATION_LABELS[Recommendation(opportunity.recommendation)]}: "
        f"{variant_label(opportunity.variant)}",
        f"Puntuación {opportunity.score}/100 · "
        f"confianza {CONFIDENCE_LABELS[opportunity.confidence]}",
        f"Coste: {money(opportunity.estimated_acquisition_cost_minor)}",
        f"Venta estimada: {money(opportunity.estimated_sale_price_minor)} "
        f"({analysis['price']['sample_size']} ventas comparables)",
        f"Beneficio estimado, conservador: {money(conservative)}",
        f"Beneficio estimado, base: {money(opportunity.estimated_profit_minor)} "
        f"(ROI {'no calculable' if roi is None else percent(roi)})",
        "",
        ESTIMATE_WARNING,
        "Mensaje informativo: ResellBot no compra ni vende.",
    ]
    return "\n".join(lines)


def _is_eligible(opportunity: Opportunity, min_score: int) -> bool:
    """Nunca con datos insuficientes, descartadas o de una fórmula sin recomendación."""
    return (
        not opportunity.uses_demo_data
        and opportunity.alerted_at is None
        and opportunity.status in OPEN_STATUSES
        and opportunity.confidence in (Confidence.MEDIUM.value, Confidence.HIGH.value)
        and opportunity.recommendation in (Recommendation.REVIEW.value, Recommendation.WATCH.value)
        and (opportunity.estimated_profit_minor or 0) > 0
        and (opportunity.score or 0) >= min_score
    )


def alert_opportunity(
    session: Session,
    opportunity: Opportunity,
    notifier: Notifier | None,
    *,
    min_score: int,
    simulation: bool,
    now: datetime | None = None,
) -> AlertOutcome:
    """Avisa de una oportunidad ya guardada si procede. Hace ``commit``.

    Un fallo de envío no se propaga: la alerta queda pendiente de reintento.
    """
    now = now or datetime.now(UTC)
    if notifier is None:
        return AlertOutcome.DISABLED
    if not _is_eligible(opportunity, min_score):
        return AlertOutcome.NOT_ELIGIBLE
    recent = session.scalar(
        select(Opportunity.id)
        .where(
            Opportunity.variant_id == opportunity.variant_id,
            Opportunity.alerted_at > now - ALERT_COOLDOWN,
        )
        .limit(1)
    )
    if recent is not None:
        return AlertOutcome.COOLDOWN
    try:
        notifier.send(format_alert(opportunity, simulation=simulation))
    except NotificationError as exc:
        logger.warning("Alerta de la oportunidad %s no enviada: %s", opportunity.id, exc)
        return AlertOutcome.FAILED
    opportunity.alerted_at = now
    session.commit()
    return AlertOutcome.SENT


def send_pending_alerts(
    session: Session,
    notifier: Notifier | None,
    *,
    min_score: int,
    simulation: bool,
    now: datetime | None = None,
) -> dict[AlertOutcome, int]:
    """Intenta todas las alertas pendientes y devuelve el recuento por resultado."""
    pending = session.scalars(
        select(Opportunity).where(
            Opportunity.status.in_(OPEN_STATUSES), Opportunity.alerted_at.is_(None)
        )
    ).all()
    counts = dict.fromkeys(AlertOutcome, 0)
    for opportunity in pending:
        outcome = alert_opportunity(
            session, opportunity, notifier, min_score=min_score, simulation=simulation, now=now
        )
        counts[outcome] += 1
    return counts
