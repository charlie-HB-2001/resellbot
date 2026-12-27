"""Respuestas a los comandos de Telegram.

Solo consulta datos y pausa o reanuda tareas: ningún comando compra ni vende.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.application import flags
from app.application.alerts import ALERT_WARNING
from app.application.capital import capital_status
from app.application.drops import release_text
from app.application.inventory import inventory_summary, list_lots
from app.application.notifications import tag_simulation
from app.application.opportunities import RECOMMENDATION_LABELS, list_opportunities
from app.application.price_lookup import look_up
from app.application.price_watches import watch_states
from app.application.products import variant_label
from app.application.public_bot import public_reply, quote_text, read_numbers
from app.application.results import monthly_results
from app.application.selling import cheapest_break_even
from app.application.summary import (
    estimated_stock_profit,
    pending_sales_profit,
    upcoming_drops,
)
from app.application.tasks import RELEASE_LABELS
from app.config import Settings
from app.domain.models import Recommendation, ReleaseStatus, WatchDirection
from app.domain.money import BASE_CURRENCY, Money
from app.infrastructure.database.models import InventoryLot

logger = logging.getLogger(__name__)

MAX_ITEMS = 5
MAX_MONTHS = 6
MAX_WATCHES = 20
MAX_LENGTH = 4000  # Telegram admite 4096 caracteres

HELP = """Escribe un SKU o un nombre, con la talla si quieres (DD1391-100 42), y te digo
los precios guardados y cuánto pagar como mucho. Con el precio de la tienda al final
(DD1391-100 120€), te digo qué deja cada talla. Con dos precios (120 180), lo que
quedaría comprando por el primero y vendiendo por el segundo.

Comandos:
/watches - precios que vigilas
/opportunities - oportunidades recientes
/drops - lanzamientos próximos
/inventory - inventario, con el precio mínimo para no perder
/capital - capital comprometido y disponible
/profit - beneficio realizado y estimado, por separado
/months - resultado de los últimos meses
/pause - pausar las tareas no críticas
/resume - reanudarlas
/help - esta lista"""
NOT_FOUND = "No tengo ningún producto guardado con ese SKU o nombre."
START = (
    "Soy ResellBot. Te aviso de oportunidades y lanzamientos y respondo a consultas. "
    "Solo informo: no compro ni vendo.\n\n"
)


@dataclass(frozen=True, slots=True)
class IncomingCommand:
    chat_id: str
    user_id: str
    is_private: bool
    text: str


def _money(minor: int | None, currency: str = BASE_CURRENCY) -> str:
    return "desconocido" if minor is None else str(Money(minor, currency))


def is_authorized(command: IncomingCommand, allowed: frozenset[str]) -> bool:
    """El chat debe estar autorizado; en un grupo, también la persona que escribe."""
    return command.chat_id in allowed and (command.is_private or command.user_id in allowed)


def is_public(command: IncomingCommand, settings: Settings) -> bool:
    """Si es alguien de fuera que puede usar la calculadora."""
    return (
        settings.telegram_public_calculator
        and command.is_private
        and not is_authorized(command, settings.allowed_chat_ids)
    )


def parse_update(update: dict[str, Any]) -> IncomingCommand | None:
    """Mensaje de texto de una actualización de Telegram; ``None`` para lo demás."""
    message = update.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("text"), str):
        return None
    chat, sender = message.get("chat") or {}, message.get("from") or {}
    if "id" not in chat or "id" not in sender:
        return None
    return IncomingCommand(
        chat_id=str(chat["id"]),
        user_id=str(sender["id"]),
        is_private=chat.get("type") == "private",
        text=message["text"],
    )


def _opportunities(session: Session, settings: Settings, _now: datetime) -> str:
    # En modo real, los datos ficticios no cuentan como oportunidades.
    candidates = list_opportunities(session, include_demo=settings.simulation_mode)
    found = [o for o in candidates if o.estimated_profit_minor is not None]
    found.sort(key=lambda o: o.calculated_at, reverse=True)
    if not found:
        return "No hay oportunidades abiertas con beneficio estimado."
    lines = ["Oportunidades recientes:"]
    for o in found[:MAX_ITEMS]:
        demo = "[DATOS FICTICIOS] " if o.uses_demo_data else ""
        result = RECOMMENDATION_LABELS[Recommendation(o.recommendation)]
        score = "sin puntuación" if o.score is None else f"{o.score}/100"
        lines.append(
            f"- {demo}{variant_label(o.variant)}: {result.lower()}, {score}, "
            f"beneficio estimado {_money(o.estimated_profit_minor, o.currency)}"
        )
    return "\n".join([*lines, "", ALERT_WARNING])


def _watches(session: Session, settings: Settings, now: datetime) -> str:
    found = watch_states(session, now)
    if not found:
        return "No vigilas ningún precio. Se ponen en el panel, en «Producto»."
    lines = ["Precios que vigilas:"]
    for state in found[:MAX_WATCHES]:
        verb = "o menos" if state.watch.direction == WatchDirection.BELOW else "o más"
        seen = (
            "sin precio reciente"
            if state.best is None
            else f"ahora {_money(state.best.price_minor)} en {state.best.source.name}"
        )
        done = "[ALCANZADO] " if state.reached else ""
        lines.append(
            f"- {done}{variant_label(state.watch.variant)}: "
            f"{_money(state.watch.target_minor)} {verb}, {seen}"
        )
    if len(found) > MAX_WATCHES:
        lines.append(f"... y {len(found) - MAX_WATCHES} más")
    return "\n".join(lines)


def _drops(session: Session, settings: Settings, now: datetime) -> str:
    found = upcoming_drops(session, now=now)
    if not found:
        return "No hay lanzamientos próximos con fecha."
    lines = ["Lanzamientos próximos:"]
    for drop in found[:MAX_ITEMS]:
        when = release_text(drop, settings.timezone)
        status = RELEASE_LABELS[ReleaseStatus(drop.release_status)]
        price = _money(drop.retail_price_minor, drop.currency)
        lines.append(
            f"- {drop.product.brand} {drop.product.name}: {when} ({status}), precio {price}"
            + (f"\n  {drop.official_url}" if drop.official_url else "")
        )
    return "\n".join(lines)


def _lot_line(session: Session, settings: Settings, lot: InventoryLot, now: datetime) -> str:
    line = (
        f"- {variant_label(lot.variant)}: {lot.quantity_available} uds. a "
        f"{_money(lot.unit_cost_basis_minor, lot.currency)}"
    )
    if lot.purchase.purchase_at:
        line += f", {(now - lot.purchase.purchase_at).days} días"
    cheapest = cheapest_break_even(session, lot, config=settings.analysis)
    if cheapest:
        price = _money(cheapest.break_even_minor, lot.currency)
        line += f"\n  Mínimo para no perder: {price} en {cheapest.fee.marketplace}"
    return line


def _inventory(session: Session, settings: Settings, now: datetime) -> str:
    lots = list_lots(session, simulation=settings.simulation_mode)
    if not lots:
        return "No hay existencias."
    lines = [f"Inventario: {sum(lot.quantity_available for lot in lots)} unidades"]
    lots_lines = [_lot_line(session, settings, lot, now) for lot in lots[:20]]
    lines += lots_lines
    if len(lots) > 20:
        lines.append(f"... y {len(lots) - 20} lotes más en el panel")
    if any("Mínimo" in line for line in lots_lines):
        lines += ["", "El mínimo no incluye el envío que pagues tú: calcúlalo en el panel."]
    return "\n".join(lines)


def _capital(session: Session, settings: Settings, _now: datetime) -> str:
    status = capital_status(session, settings.capital, simulation=settings.simulation_mode)
    lines = [f"Capital comprometido: {_money(status.committed_minor)}"]
    if status.available_minor is None:
        lines.append("Capital disponible: configura tu presupuesto para calcularlo")
    else:
        lines += [
            f"Capital disponible: {_money(status.available_minor)}",
            f"Presupuesto: {_money(status.limits.total_budget_minor)}",
            f"Reserva: {_money(status.limits.reserve_minor)}",
        ]
    if status.other_currencies:
        lines.append(f"No incluye lo comprometido en {', '.join(status.other_currencies)}")
    if status.integrity_error:
        lines += ["", status.integrity_error]
    return "\n".join(lines)


def _profit(session: Session, settings: Settings, _now: datetime) -> str:
    simulation = settings.simulation_mode
    totals = inventory_summary(session, simulation=simulation)
    lines = ["REALIZADO (ventas cobradas)"]
    lines += [f"- {_money(t.realized_profit_minor, t.currency)}" for t in totals] or ["- Ninguno"]
    pending = pending_sales_profit(session, simulation=simulation)
    if pending:
        lines += ["", "VENDIDO, SIN COBRAR"]
        lines += [f"- {_money(minor, currency)}" for currency, minor in sorted(pending.items())]
    estimated = estimated_stock_profit(session, simulation=simulation)
    lines += [
        "",
        "ESTIMADO (stock sin vender)",
        f"- {_money(estimated.profit_minor)} en {estimated.units} unidades",
    ]
    if estimated.units_without_estimate:
        lines.append(f"- {estimated.units_without_estimate} unidades sin estimación")
    if estimated.uses_demo_data:
        lines.append("- Incluye DATOS FICTICIOS")
    return "\n".join([*lines, "", ALERT_WARNING])


def _months(session: Session, settings: Settings, _now: datetime) -> str:
    found = monthly_results(
        session, simulation=settings.simulation_mode, timezone=settings.timezone
    )
    if not found:
        return "Todavía no hay ventas cobradas."
    found.sort(key=lambda m: m.month, reverse=True)
    recent = sorted({m.month for m in found}, reverse=True)[:MAX_MONTHS]
    lines = ["Beneficio realizado por mes de cobro:"]
    lines += [
        f"- {m.month:%m/%Y}: {_money(m.profit_minor, m.currency)}"
        f" ({m.units} uds., ingresos {_money(m.gross_minor, m.currency)})"
        for m in found
        if m.month in recent
    ]
    return "\n".join(lines)


def _pause(session: Session, _settings: Settings, _now: datetime) -> str:
    flags.set_paused(session, True)
    session.commit()
    return (
        "Tareas no críticas en pausa. Sigue activo el aviso de pedidos sin actualizar. "
        "Usa /resume para reanudarlas."
    )


def _resume(session: Session, _settings: Settings, _now: datetime) -> str:
    flags.set_paused(session, False)
    session.commit()
    return "Tareas reanudadas. Las que pausaste una a una en el panel siguen en pausa."


COMMANDS: dict[str, Callable[[Session, Settings, datetime], str]] = {
    "/start": lambda *_: START + HELP,
    "/help": lambda *_: HELP,
    "/watches": _watches,
    "/opportunities": _opportunities,
    "/drops": _drops,
    "/inventory": _inventory,
    "/capital": _capital,
    "/profit": _profit,
    "/months": _months,
    "/pause": _pause,
    "/resume": _resume,
}


def handle_command(
    session: Session, settings: Settings, command: IncomingCommand, now: datetime | None = None
) -> str | None:
    """Respuesta al comando, o ``None`` si no debe responderse.

    A un desconocido no se le contesta: ni siquiera se le confirma que el bot existe. Si el
    usuario abre la calculadora, en privado puede hacer cuentas y nada más.
    """
    if not is_authorized(command, settings.allowed_chat_ids):
        if is_public(command, settings):
            return public_reply(command.text, settings.analysis)
        logger.warning("Mensaje de Telegram no autorizado", extra={"result": "rejected"})
        return None
    words = command.text.split()
    # En los grupos llega como /comando@nombre_del_bot.
    name = words[0].split("@")[0].lower() if words else ""
    now = now or datetime.now(UTC)
    if not name.startswith("/"):
        if not command.is_private:
            return None
        text = look_up(session, settings, command.text, now)
        if text is None and (numbers := read_numbers(command.text)):
            return quote_text(numbers, settings.analysis)
        text = text or f"{NOT_FOUND}\n\n{HELP}"
    elif action := COMMANDS.get(name):
        text = action(session, settings, now)
    else:
        text = f"No conozco ese comando.\n\n{HELP}"
    tagged = tag_simulation(text, simulation=settings.simulation_mode)
    return tagged if len(tagged) <= MAX_LENGTH else tagged[: MAX_LENGTH - 1] + "…"
