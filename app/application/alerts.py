"""Alertas de oportunidades. Solo describen una estimación: no ejecutan nada."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.application.notifications import (
    DeliveryOutcome,
    LinkButton,
    NotificationError,
    Notifier,
    notify,
)
from app.application.opportunities import OPEN_STATUSES, RECOMMENDATION_LABELS, max_purchase_prices
from app.application.products import variant_label
from app.domain.models import Confidence, ObservationType, Recommendation
from app.domain.money import Money
from app.domain.profitability import Scenario
from app.domain.scoring import percent
from app.infrastructure.database.models import Drop, MarketObservation, Opportunity, Variant

__all__ = ["AlertOutcome", "AlertPolicy", "NotificationError", "Notifier", "alert_opportunity"]

# No se repite la alerta de una misma variante hasta pasado este tiempo.
ALERT_COOLDOWN = timedelta(hours=24)
CONFIDENCE_LABELS = {"low": "baja", "medium": "media", "high": "alta"}
ALERT_WARNING = "Estimación, no garantía: precios y costes pueden variar."


class AlertOutcome(StrEnum):
    SENT = "sent"
    DISABLED = "disabled"
    NOT_ELIGIBLE = "not_eligible"
    COOLDOWN = "cooldown"
    UNCHANGED = "unchanged"  # ya se avisó de lo mismo
    RATE_LIMITED = "rate_limited"
    FAILED = "failed"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class AlertPolicy:
    min_score: int
    simulation: bool
    max_per_hour: int = 10
    dashboard_url: str | None = None


def is_web_url(url: str | None) -> bool:
    """Telegram rechaza los enlaces locales o sin dominio."""
    if not url or any(c.isspace() for c in url):
        return False
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (
        parts.scheme in ("http", "https")
        and "." in host
        and not host.replace(".", "").isdigit()
        and not host.endswith(".local")
    )


def product_url(dashboard_url: str | None, product_id: int) -> str | None:
    return f"{dashboard_url.rstrip('/')}/?producto={product_id}" if dashboard_url else None


def _retail_price(session: Session, variant: Variant) -> str:
    drop = session.scalar(
        select(Drop)
        .where(Drop.product_id == variant.product_id, Drop.retail_price_minor.is_not(None))
        .order_by(Drop.release_at.desc().nulls_last(), Drop.id.desc())
        .limit(1)
    )
    if drop is not None:
        return str(Money(drop.retail_price_minor, drop.currency))
    observed = session.scalar(
        select(MarketObservation)
        .where(
            MarketObservation.variant_id == variant.id,
            MarketObservation.observation_type == ObservationType.OFFICIAL_RETAIL.value,
            MarketObservation.discard_reason.is_(None),
        )
        .order_by(MarketObservation.observed_at.desc())
        .limit(1)
    )
    return str(Money(observed.price_minor, observed.currency)) if observed else "desconocido"


def _official_url(session: Session, variant: Variant) -> str | None:
    return session.scalar(
        select(Drop.official_url)
        .where(Drop.product_id == variant.product_id, Drop.official_url.is_not(None))
        .order_by(Drop.release_at.desc().nulls_last(), Drop.id.desc())
        .limit(1)
    )


def _origin(session: Session, opportunity: Opportunity) -> tuple[str, str | None]:
    """Fuente y enlace de la venta comparable más reciente usada en el cálculo."""
    inputs = json.loads(opportunity.calculation_inputs)
    sales = [o for o in inputs["observations"] if o["type"] == ObservationType.COMPLETED_SALE.value]
    if not sales:
        return "desconocida", None
    latest = max(sales, key=lambda o: o["observed_at"])
    observation = session.get(MarketObservation, latest["id"])
    reference = observation.source_reference if observation else None
    return latest["source"], reference if is_web_url(reference) else None


def _costs(opportunity: Opportunity) -> str:
    inputs = json.loads(opportunity.calculation_inputs)
    buy, sell = inputs["acquisition"], inputs["selling"]

    def money(minor: int) -> str:
        return str(Money(minor, opportunity.currency))

    parts = [
        f"compra {money(buy['unit_price_minor'])}",
        f"envío de entrada {money(buy['inbound_shipping_minor'])}",
        f"impuestos {money(buy['taxes_minor'])}",
        f"comisión {money(opportunity.estimated_fees_minor)}",
        f"envío de salida {money(sell['outbound_shipping_minor'])}",
        f"reserva por devoluciones {money(opportunity.estimated_return_reserve_minor)}",
        f"otros {money(buy['other_costs_minor'] + sell['other_costs_minor'])}",
    ]
    return ", ".join(parts)


def format_alert(session: Session, opportunity: Opportunity, now: datetime) -> str:
    def money(minor: int) -> str:
        return str(Money(minor, opportunity.currency))

    price = opportunity.analysis["price"]
    conservative = opportunity.analysis["scenarios"]["conservative"]["profit_minor"]
    roi = opportunity.estimated_roi_basis_points
    # La antigüedad se guardó al calcular; se suman los días transcurridos.
    age = price["latest_age_days"] + max((now - opportunity.calculated_at).days, 0)
    source, url = _origin(session, opportunity)
    limit = max_purchase_prices(opportunity).get(Scenario.CONSERVATIVE)
    max_price = "no calculable" if limit is None else money(limit)
    lines = [
        f"{RECOMMENDATION_LABELS[Recommendation(opportunity.recommendation)]}: "
        f"{variant_label(opportunity.variant)}",
        f"Precio oficial: {_retail_price(session, opportunity.variant)}",
        f"Venta estimada: {money(opportunity.estimated_sale_price_minor)} "
        "(mediana de ventas completadas)",
        f"Beneficio estimado, conservador: {money(conservative)}",
        f"Beneficio estimado, base: {money(opportunity.estimated_profit_minor)} "
        f"(ROI {'no calculable' if roi is None else percent(roi)})",
        f"Precio máximo de compra para no perder, conservador: {max_price}",
        f"Puntuación {opportunity.score}/100 · "
        f"confianza {CONFIDENCE_LABELS[opportunity.confidence]}",
        f"Datos: {price['sample_size']} ventas comparables, la última de hace {age} días",
        f"Costes incluidos: {_costs(opportunity)}.",
        "Costes no incluidos: impuestos sobre tu beneficio, embalaje y tu tiempo, salvo que los "
        "hayas anotado en «otros».",
        f"Origen: {source}{f' · {url}' if url else ''}",
        "",
        ALERT_WARNING,
        "Mensaje informativo: ResellBot no compra ni vende.",
    ]
    return "\n".join(lines)


def _buttons(session: Session, opportunity: Opportunity, policy: AlertPolicy) -> list[LinkButton]:
    variant = opportunity.variant
    links = (
        ("Ver ficha", product_url(policy.dashboard_url, variant.product_id)),
        ("Tienda oficial", _official_url(session, variant)),
    )
    return [LinkButton(label, url) for label, url in links if is_web_url(url)]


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


def _same_content(a: Opportunity, b: Opportunity) -> bool:
    names = (
        "recommendation",
        "estimated_sale_price_minor",
        "estimated_acquisition_cost_minor",
        "estimated_profit_minor",
    )
    return all(getattr(a, name) == getattr(b, name) for name in names)


def alert_opportunity(
    session: Session,
    opportunity: Opportunity,
    notifier: Notifier | None,
    policy: AlertPolicy,
    now: datetime | None = None,
) -> AlertOutcome:
    """Avisa de una oportunidad ya guardada si procede. Hace ``commit``.

    Un fallo de envío no se propaga: la alerta queda pendiente de reintento.
    """
    now = now or datetime.now(UTC)
    if notifier is None:
        return AlertOutcome.DISABLED
    if not _is_eligible(opportunity, policy.min_score):
        return AlertOutcome.NOT_ELIGIBLE
    last = session.scalar(
        select(Opportunity)
        .where(
            Opportunity.variant_id == opportunity.variant_id,
            Opportunity.alerted_at.is_not(None),
        )
        .order_by(Opportunity.alerted_at.desc())
        .limit(1)
        # Otro proceso pudo avisar de esta misma mientras tanto: se relee lo ya cargado.
        .execution_options(populate_existing=True)
    )
    if last is not None:
        if last.alerted_at > now - ALERT_COOLDOWN:
            return AlertOutcome.COOLDOWN
        if _same_content(last, opportunity):
            return AlertOutcome.UNCHANGED
    outcome = notify(
        session,
        notifier,
        key=f"opportunity:{opportunity.id}",
        text=format_alert(session, opportunity, now),
        max_per_hour=policy.max_per_hour,
        simulation=policy.simulation,
        buttons=_buttons(session, opportunity, policy),
        now=now,
    )
    if outcome is DeliveryOutcome.SENT:
        opportunity.alerted_at = now
        session.commit()
    if outcome is DeliveryOutcome.DUPLICATE:
        return AlertOutcome.UNCHANGED
    return AlertOutcome(outcome.value)


def send_pending_alerts(
    session: Session,
    notifier: Notifier | None,
    policy: AlertPolicy,
    now: datetime | None = None,
) -> dict[AlertOutcome, int]:
    """Intenta las alertas pendientes, primero las de mayor puntuación."""
    pending = session.scalars(
        select(Opportunity)
        .options(joinedload(Opportunity.variant).joinedload(Variant.product))
        .where(Opportunity.status.in_(OPEN_STATUSES), Opportunity.alerted_at.is_(None))
        .order_by(Opportunity.score.desc().nulls_last(), Opportunity.id)
    ).all()
    counts = dict.fromkeys(AlertOutcome, 0)
    for opportunity in pending:
        counts[alert_opportunity(session, opportunity, notifier, policy, now)] += 1
    return counts
