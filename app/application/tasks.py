"""Tareas programadas. Leen, calculan y avisan; ninguna compra ni vende.

Todas pueden repetirse sin duplicar observaciones, cálculos ni avisos.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.application.alerts import AlertPolicy, is_web_url, product_url, send_pending_alerts
from app.application.attention import attention_items, stale_orders
from app.application.capital import capital_status
from app.application.connectors import RunStatus, run_connector
from app.application.drops import release_text
from app.application.inventory import inventory_summary
from app.application.notifications import DeliveryOutcome, LinkButton, Notifier, notify
from app.application.opportunities import (
    list_opportunities,
    recalculable_ids,
    recalculate_opportunity,
)
from app.application.price_watches import watch_states
from app.application.products import variant_label
from app.application.summary import estimated_stock_profit, upcoming_drops
from app.application.task_runner import TaskContext, TaskDefinition, TaskFailed
from app.config import Settings
from app.domain.errors import ErrorKind
from app.domain.models import PurchaseStatus, ReleaseStatus, SourceType, WatchDirection
from app.domain.money import BASE_CURRENCY, Money
from app.infrastructure.connectors.base import MarketConnector
from app.infrastructure.database.backup import BackupError, daily_backup, sqlite_path_from_url
from app.infrastructure.database.models import Opportunity

RELEASE_LABELS = {
    ReleaseStatus.RUMOR: "rumor",
    ReleaseStatus.EXPECTED: "esperado, sin confirmar",
    ReleaseStatus.CONFIRMED: "confirmado",
}
PURCHASE_LABELS = {PurchaseStatus.ORDERED: "pedida", PurchaseStatus.SHIPPED: "enviada"}


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class TaskServices:
    settings: Settings
    notifier: Notifier | None
    connectors: Mapping[str, MarketConnector]
    clock: Callable[[], datetime] = field(default=_utc_now)

    @property
    def alert_policy(self) -> AlertPolicy:
        return alert_policy(self.settings)


def alert_policy(settings: Settings) -> AlertPolicy:
    return AlertPolicy(
        min_score=settings.alert_min_score,
        simulation=settings.simulation_mode,
        max_per_hour=settings.alert_max_per_hour,
        dashboard_url=settings.dashboard_url,
    )


def _notify(
    services: TaskServices,
    session: Session,
    key: str,
    text: str,
    buttons: Iterable[tuple[str, str | None]] = (),
) -> DeliveryOutcome:
    settings = services.settings
    return notify(
        session,
        services.notifier,
        key=f"{'sim' if settings.simulation_mode else 'real'}:{key}",
        text=text,
        max_per_hour=settings.alert_max_per_hour,
        simulation=settings.simulation_mode,
        buttons=[LinkButton(label, url) for label, url in buttons if is_web_url(url)],
        now=services.clock(),
    )


def _telegram_blocked() -> TaskFailed:
    return TaskFailed(
        "Telegram rechaza el token o el chat y no se le vuelve a llamar. Corrige la "
        "configuración y reactívalo en «Fuentes y sistema»",
        kind=ErrorKind.PERMISSION,
    )


def _delivery_report(outcomes: list[DeliveryOutcome], subject: str) -> str:
    """Resumen de los envíos; lanza ``TaskFailed`` si hay que reintentar alguno."""
    if not outcomes:
        return f"{subject}: nada que avisar"
    if DeliveryOutcome.DISABLED in outcomes:
        return f"{subject}: {len(outcomes)}; Telegram desactivado, no se envían avisos"
    if DeliveryOutcome.BLOCKED in outcomes:
        raise _telegram_blocked()
    sent = outcomes.count(DeliveryOutcome.SENT)
    failed = outcomes.count(DeliveryOutcome.FAILED)
    limited = outcomes.count(DeliveryOutcome.RATE_LIMITED)
    if failed:
        raise TaskFailed(
            f"{subject}: {sent} avisos enviados y {failed} fallidos", kind=ErrorKind.NOTIFICATION
        )
    text = f"{subject}: {len(outcomes)}, {sent} avisos nuevos"
    return text + (f"; {limited} en espera por el límite por hora" if limited else "")


def check_drops(ctx: TaskContext, services: TaskServices) -> str:
    settings, outcomes = services.settings, []
    found = upcoming_drops(
        ctx.session, within=settings.drop_notice, now=services.clock(), include_rumors=False
    )
    for drop in found:
        ctx.check()
        price = (
            "desconocido"
            if drop.retail_price_minor is None
            else str(Money(drop.retail_price_minor, drop.currency))
        )
        name = f"{drop.product.brand} {drop.product.name}"
        text = (
            f"Lanzamiento próximo: {name}\n"
            f"Fecha: {release_text(drop, settings.timezone)}\n"
            f"Estado: {RELEASE_LABELS[ReleaseStatus(drop.release_status)]}\n"
            f"Precio oficial: {price}\n"
            f"Fuente: {drop.source.name}"
        )
        outcomes.append(
            _notify(
                services,
                ctx.session,
                f"drop:{drop.id}:{drop.release_at.isoformat()}",
                text,
                (
                    ("Tienda oficial", drop.official_url),
                    ("Ver ficha", product_url(settings.dashboard_url, drop.product_id)),
                ),
            )
        )
    return _delivery_report(outcomes, "Lanzamientos próximos")


def refresh_observations(ctx: TaskContext, services: TaskServices) -> str:
    """Consulta los conectores reales. Los datos ficticios solo se cargan a mano."""
    minutes = services.settings.connector_intervals_minutes
    runs = []
    for key, connector in services.connectors.items():
        ctx.check()
        if connector.info.source_type is SourceType.DEMO:
            continue
        interval = timedelta(minutes=minutes[key]) if key in minutes else None
        runs.append(run_connector(ctx.session, connector, now=services.clock(), interval=interval))
    if not runs:
        return "No hay conectores automáticos"
    report = "; ".join(f"{run.key}: {run.message}" for run in runs)
    if any(run.status is RunStatus.FAILED for run in runs):
        kinds = {run.error_kind for run in runs if run.status is RunStatus.FAILED}
        raise TaskFailed(report, kind=kinds.pop() if len(kinds) == 1 else None)
    return report


def recalculate(ctx: TaskContext, services: TaskServices) -> str:
    changed, pending = 0, recalculable_ids(ctx.session)
    for opportunity_id in pending:
        ctx.check()
        opportunity = ctx.session.get(Opportunity, opportunity_id)
        renewed = recalculate_opportunity(
            ctx.session, opportunity, services.settings.analysis, services.clock()
        )
        ctx.session.commit()
        changed += renewed is not None
    return f"{len(pending)} oportunidades revisadas, {changed} con cambios"


def send_alerts(ctx: TaskContext, services: TaskServices) -> str:
    if services.notifier is None:
        return "Telegram desactivado, no se envían avisos"
    counts = send_pending_alerts(
        ctx.session, services.notifier, services.alert_policy, services.clock()
    )
    outcomes = {outcome.value: count for outcome, count in counts.items()}
    if outcomes["blocked"]:
        raise _telegram_blocked()
    if outcomes["failed"]:
        raise TaskFailed(
            f"{outcomes['sent']} alertas enviadas y {outcomes['failed']} fallidas",
            kind=ErrorKind.NOTIFICATION,
        )
    text = f"{outcomes['sent']} alertas enviadas"
    if outcomes["rate_limited"]:
        text += f"; {outcomes['rate_limited']} en espera por el límite por hora"
    return text


WATCH_TEXTS = {
    WatchDirection.BELOW: ("Ha bajado al precio que esperabas", "Lo piden por", "Querías, o menos"),
    WatchDirection.ABOVE: ("Ha subido al precio que esperabas", "Lo pagan a", "Querías, o más"),
}


def check_price_watches(ctx: TaskContext, services: TaskServices) -> str:
    """Avisa cuando un precio vigilado llega, y otra vez solo si mejora o si vuelve a llegar."""
    settings, now, outcomes = services.settings, services.clock(), []
    states = watch_states(ctx.session, now)
    for state in states:
        ctx.check()
        watch, best = state.watch, state.best
        if not state.reached and watch.notified_minor is not None:
            watch.notified_minor = None
            ctx.session.commit()
        if not state.is_news:
            continue
        title, seen, wanted = WATCH_TEXTS[WatchDirection(watch.direction)]
        text = (
            f"{title}: {variant_label(watch.variant)}\n"
            f"{seen}: {Money(best.price_minor, best.currency)} en {best.source.name}\n"
            f"{wanted}: {Money(watch.target_minor, BASE_CURRENCY)}\n"
            f"Visto: {best.observed_at.astimezone(settings.timezone):%d/%m/%Y %H:%M}\n"
            "No incluye envío ni comisiones. Compruébalo antes de decidir: puede haber cambiado.\n"
            "Mensaje informativo: ResellBot no compra ni vende."
        )
        outcome = _notify(
            services,
            ctx.session,
            f"watch:{watch.id}:{watch.target_minor}:{best.price_minor}:{best.observed_at:%Y%m%d}",
            text,
            (("Ver ficha", product_url(settings.dashboard_url, watch.variant.product_id)),),
        )
        outcomes.append(outcome)
        if outcome in (DeliveryOutcome.SENT, DeliveryOutcome.DUPLICATE):
            watch.notified_minor = best.price_minor
            ctx.session.commit()
    return _delivery_report(outcomes, "Precios vigilados")


def check_stale_orders(ctx: TaskContext, services: TaskServices) -> str:
    settings, now, outcomes = services.settings, services.clock(), []
    for purchase, updated in stale_orders(
        ctx.session,
        older_than=settings.stale_order,
        simulation=settings.simulation_mode,
        now=now,
    ):
        ctx.check()
        text = (
            f"Pedido sin novedades desde hace {(now - updated).days} días\n"
            f"{variant_label(purchase.variant)} · {purchase.quantity} uds.\n"
            f"Tienda: {purchase.retailer or 'desconocida'}\n"
            f"Estado: {PURCHASE_LABELS[PurchaseStatus(purchase.status)]}\n"
            "Comprueba el envío y actualiza la compra en el panel."
        )
        key = f"stale:{purchase.id}:{updated.isoformat()}"
        outcomes.append(_notify(services, ctx.session, key, text))
    return _delivery_report(outcomes, "Pedidos sin actualizar")


def daily_summary_text(session: Session, settings: Settings, now: datetime) -> str:
    simulation = settings.simulation_mode

    def money(minor: int) -> str:
        return str(Money(minor, BASE_CURRENCY))

    capital = capital_status(session, settings.capital, simulation=simulation)
    totals = inventory_summary(session, simulation=simulation)
    realized = ", ".join(str(Money(t.realized_profit_minor, t.currency)) for t in totals)
    estimated = estimated_stock_profit(session, simulation=simulation)
    available = capital.available_minor
    # En modo real, los datos ficticios no cuentan como oportunidades.
    open_opportunities = list_opportunities(session, include_demo=simulation)
    pending = attention_items(session, settings, now)
    lines = [
        f"Resumen del {now.astimezone(settings.timezone):%d/%m/%Y}",
        f"Oportunidades abiertas: {len(open_opportunities)}",
        "Lanzamientos en 7 días: "
        f"{len(upcoming_drops(session, within=timedelta(days=7), now=now))}",
        f"Unidades en stock: {sum(t.units_in_stock for t in totals)}",
        f"Capital comprometido: {money(capital.committed_minor)}",
        "Capital disponible: "
        + ("sin presupuesto configurado" if available is None else money(available)),
        "",
        f"Beneficio realizado: {realized or money(0)}",
        "",
        f"Beneficio estimado del stock, no realizado: {money(estimated.profit_minor)}",
    ]
    if estimated.units_without_estimate:
        lines.append(f"({estimated.units_without_estimate} unidades sin estimación)")
    if pending:
        lines += ["", "Pendiente de ti:", *(f"- {item.text}" for item in pending)]
    if capital.integrity_error:
        lines += ["", capital.integrity_error]
    return "\n".join(lines)


def send_daily_summary(ctx: TaskContext, services: TaskServices) -> str:
    now, settings = services.clock(), services.settings
    if services.notifier is None:
        return "Telegram desactivado, no se envía el resumen"
    outcome = _notify(
        services,
        ctx.session,
        f"daily:{now.astimezone(settings.timezone):%Y-%m-%d}",
        daily_summary_text(ctx.session, settings, now),
    )
    if outcome is DeliveryOutcome.BLOCKED:
        raise _telegram_blocked()
    if outcome in (DeliveryOutcome.FAILED, DeliveryOutcome.RATE_LIMITED):
        raise TaskFailed("El resumen diario no se pudo enviar todavía", kind=ErrorKind.NOTIFICATION)
    return (
        "Resumen enviado" if outcome is DeliveryOutcome.SENT else "El resumen ya se había enviado"
    )


def back_up(ctx: TaskContext, services: TaskServices) -> str:
    """Copia la base de datos en su misma carpeta. No envía nada fuera del equipo."""
    settings = services.settings
    unarchivable = [
        c.info.source_name for c in services.connectors.values() if c.info.max_retention is not None
    ]
    try:
        created = daily_backup(
            sqlite_path_from_url(settings.database_url),
            keep=settings.backup_keep,
            unarchivable_sources=unarchivable,
            now=services.clock(),
        )
    except (BackupError, OSError, sqlite3.Error) as exc:
        reason = str(exc) if isinstance(exc, BackupError) else type(exc).__name__
        raise TaskFailed(
            f"No se pudo hacer la copia: {reason}", kind=ErrorKind.PERSISTENCE
        ) from exc
    return f"Copia verificada: {created.name}"


# (clave, título, función, minutos entre ejecuciones, crítica)
_PERIODIC = (
    ("check_drops", "Lanzamientos próximos", check_drops, 60, False),
    ("refresh_observations", "Actualizar observaciones", refresh_observations, 60, False),
    ("recalculate", "Recalcular oportunidades", recalculate, 360, False),
    ("price_watches", "Precios vigilados", check_price_watches, 30, False),
    ("send_alerts", "Enviar alertas pendientes", send_alerts, 10, False),
    # Hay dinero ya pagado en juego: la pausa general no la detiene.
    ("stale_orders", "Pedidos sin actualizar", check_stale_orders, 720, True),
    # Por intervalo y no a una hora fija: el equipo puede estar apagado a esa hora.
    ("backup", "Copia de seguridad", back_up, 1440, True),
)


# Consultar varias fuentes respetando sus pausas tarda más que el máximo normal.
_TIMEOUTS = {"refresh_observations": timedelta(minutes=10)}


def build_tasks(services: TaskServices) -> dict[str, TaskDefinition]:
    """Tareas con los intervalos configurados. Falla si se configura una inexistente."""
    settings = services.settings
    intervals = settings.task_intervals_minutes
    unknown = set(intervals) - {key for key, *_ in _PERIODIC}
    if unknown:
        raise ValueError(
            f"TASK_INTERVALS_MINUTES: tareas desconocidas: {', '.join(sorted(unknown))}"
        )
    unknown = set(settings.connector_intervals_minutes) - set(services.connectors)
    if unknown:
        raise ValueError(
            f"CONNECTOR_INTERVALS_MINUTES: conectores desconocidos: {', '.join(sorted(unknown))}"
        )

    def bind(function: Callable[[TaskContext, TaskServices], str]) -> Callable[[TaskContext], str]:
        return lambda ctx: function(ctx, services)

    tasks = [
        TaskDefinition(
            key=key,
            title=title,
            run=bind(function),
            interval=timedelta(minutes=intervals.get(key, minutes)),
            critical=critical,
            timeout=_TIMEOUTS.get(key, timedelta(minutes=2)),
        )
        for key, title, function, minutes, critical in _PERIODIC
    ]
    tasks.append(
        TaskDefinition(
            key="daily_summary",
            title="Resumen diario",
            run=bind(send_daily_summary),
            daily_at=settings.daily_summary_time,
            timezone=settings.timezone,
        )
    )
    return {task.key: task for task in tasks}
