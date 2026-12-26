"""Fichas de compra propias: la cuenta de un par, guardada, y el mensaje listo para publicar.

Una ficha solo se guarda si a precio de tienda no se pierde dinero ni vendiendo barato: así lo que
se publica nunca contradice el precio máximo que recomienda. El llamador hace ``commit``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.application.deal_sheets import LOW_SALE_BASIS_POINTS
from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_url,
    clean_text,
    get_or_fail,
    require_text,
)
from app.application.notifications import NotificationError, Notifier
from app.domain.money import BASE_CURRENCY, Money
from app.domain.pricing import BASIS_POINTS, divide_half_up
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitEstimate,
    SellingCosts,
    estimate_profit,
    max_unit_price,
)
from app.infrastructure.database.models import OwnSheet

# Pasado este plazo una ficha ya no se borra: el historial tiene que enseñar también los fallos.
DELETABLE = timedelta(hours=24)
# Cuándo se mira si acertó, y cuánto se puede corregir después esa revisión.
REVIEW_AFTER = timedelta(days=30)
CORRECTABLE = timedelta(hours=24)
# Pasado este plazo el precio de la tienda puede haber cambiado: hay que volver a mirarlo.
PUBLISHABLE = timedelta(hours=24)
MAX_LISTED = 20  # en el historial para publicar: un mensaje de Telegram tiene un máximo


@dataclass(frozen=True, slots=True)
class SheetNumbers:
    """Los importes de una ficha, en céntimos de euro y para una unidad."""

    shop_minor: int
    inbound_minor: int
    usual_sale_minor: int
    low_sale_minor: int
    fee_basis_points: int
    outbound_minor: int
    reserve_basis_points: int


@dataclass(frozen=True, slots=True)
class SheetTexts:
    model: str
    sku: str | None
    sizes: str
    shop: str
    shop_url: str
    marketplace: str
    risk: str
    exit_plan: str
    is_affiliate: bool = False
    return_by_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SheetOutcome:
    profit_minor: int
    low_profit_minor: int
    limit_minor: int | None  # lo máximo que pagar para no perder ni vendiendo barato

    @property
    def is_safe(self) -> bool:
        return self.low_profit_minor >= 0


def default_low_sale(usual_sale_minor: int) -> int:
    """El precio de «si se vende barato» cuando no se escribe otro: un 10 % menos."""
    return divide_half_up(usual_sale_minor * LOW_SALE_BASIS_POINTS, BASIS_POINTS)


def outcome(numbers: SheetNumbers) -> SheetOutcome:
    if numbers.shop_minor <= 0:
        raise RuleViolation("El precio en la tienda debe ser mayor que cero")
    if numbers.low_sale_minor <= 0:
        raise RuleViolation("El precio si se vende barato debe ser mayor que cero")
    if numbers.low_sale_minor > numbers.usual_sale_minor:
        raise RuleViolation("El precio si se vende barato no puede superar al habitual")
    buying = AcquisitionCosts(numbers.shop_minor, numbers.inbound_minor)
    low = _estimate(numbers, numbers.low_sale_minor)
    return SheetOutcome(
        profit_at(numbers, numbers.usual_sale_minor),
        low.profit_minor,
        max_unit_price(low, buying),
    )


def profit_at(numbers: SheetNumbers, sale_minor: int) -> int:
    """Lo que quedaría vendiendo a ese precio, con los gastos de la ficha."""
    return _estimate(numbers, sale_minor).profit_minor


def _estimate(numbers: SheetNumbers, sale_minor: int) -> ProfitEstimate:
    return estimate_profit(
        sale_minor,
        AcquisitionCosts(numbers.shop_minor, numbers.inbound_minor),
        SellingCosts(numbers.fee_basis_points, numbers.outbound_minor),
        numbers.reserve_basis_points,
    )


def numbers_of(sheet: OwnSheet) -> SheetNumbers:
    return SheetNumbers(**{f.name: getattr(sheet, f.name) for f in fields(SheetNumbers)})


def create_sheet(
    session: Session, texts: SheetTexts, numbers: SheetNumbers, now: datetime | None = None
) -> OwnSheet:
    now = now or datetime.now(UTC)
    if not outcome(numbers).is_safe:
        raise RuleViolation(
            "A ese precio de tienda se pierde dinero si se vende barato: esta ficha no se guarda"
        )
    if texts.return_by_at is not None and texts.return_by_at < now:
        raise RuleViolation("El plazo de devolución ya ha pasado")
    url = require_text(texts.shop_url, "El enlace")
    check_url(url)
    sheet = OwnSheet(
        created_at=now,
        model=_short(texts.model, "El modelo", 120),
        sku=clean_text(texts.sku),
        sizes=_short(texts.sizes, "Las tallas", 120),
        shop=_short(texts.shop, "La tienda", 80),
        shop_url=_short(url, "El enlace", 1_000),
        marketplace=_short(texts.marketplace, "Dónde se vende", 60),
        risk=_short(texts.risk, "El riesgo principal", 300),
        exit_plan=_short(texts.exit_plan, "Qué hacer si no se vende", 300),
        is_affiliate=texts.is_affiliate,
        return_by_at=texts.return_by_at,
        **{f.name: getattr(numbers, f.name) for f in fields(SheetNumbers)},
    )
    if sheet.sku is not None and len(sheet.sku) > 60:
        raise RuleViolation("El código no puede pasar de 60 caracteres")
    session.add(sheet)
    session.flush()
    return sheet


def _short(value: str, label: str, limit: int) -> str:
    text = require_text(value, label)
    if len(text) > limit:
        raise RuleViolation(f"{label}: máximo {limit} caracteres")
    return text


@dataclass(frozen=True, slots=True)
class Record:
    """Cuántas acertaron, contando también las que nadie ha revisado todavía."""

    hits: int
    reviewed: int
    due: int  # ya cumplieron el plazo y falta revisarlas
    waiting: int  # todavía no ha pasado el plazo


def is_due(sheet: OwnSheet, now: datetime) -> bool:
    return sheet.reviewed_at is None and now - sheet.created_at >= REVIEW_AFTER


def can_review(sheet: OwnSheet, now: datetime) -> bool:
    """Al cumplir el plazo, y un día más para corregir un error al escribir."""
    if sheet.reviewed_at is None:
        return is_due(sheet, now)
    return sheet.result_sent_at is None and now - sheet.reviewed_at < CORRECTABLE


def review_profit(sheet: OwnSheet) -> int | None:
    """Lo que habría quedado con el precio de la revisión, o ``None`` si no se ha hecho."""
    if sheet.review_sale_minor is None:
        return None
    return profit_at(numbers_of(sheet), sheet.review_sale_minor)


def is_hit(sheet: OwnSheet) -> bool:
    """Acierto: con el precio de la revisión habría quedado dinero."""
    return (review_profit(sheet) or 0) > 0


def review_sheet(
    session: Session, sheet_id: int, sale_minor: int, note: str, now: datetime | None = None
) -> OwnSheet:
    now = now or datetime.now(UTC)
    sheet = get_or_fail(session, OwnSheet, sheet_id, "una ficha")
    if not can_review(sheet, now):
        raise ConflictError(
            f"Se revisa a los {REVIEW_AFTER.days} días"
            if sheet.reviewed_at is None
            else "Esta ficha ya está revisada"
        )
    if sale_minor <= 0:
        raise RuleViolation("El precio de hoy debe ser mayor que cero")
    sheet.review_note = _short(note, "El motivo", 300)
    sheet.review_sale_minor = sale_minor
    sheet.reviewed_at = sheet.reviewed_at or now
    session.flush()
    return sheet


def record(sheets: Sequence[OwnSheet], now: datetime) -> Record:
    reviewed = [s for s in sheets if s.reviewed_at is not None]
    due = sum(is_due(s, now) for s in sheets)
    return Record(
        hits=sum(map(is_hit, reviewed)),
        reviewed=len(reviewed),
        due=due,
        waiting=len(sheets) - len(reviewed) - due,
    )


def due_count(session: Session, now: datetime) -> int:
    return session.scalar(
        select(func.count(OwnSheet.id)).where(
            OwnSheet.reviewed_at.is_(None), OwnSheet.created_at <= now - REVIEW_AFTER
        )
    )


def list_sheets(session: Session) -> list[OwnSheet]:
    """Todas, primero la más reciente."""
    return list(
        session.scalars(select(OwnSheet).order_by(OwnSheet.created_at.desc(), OwnSheet.id.desc()))
    )


def can_delete(sheet: OwnSheet, now: datetime) -> bool:
    return sheet.sent_at is None and now - sheet.created_at < DELETABLE


def delete_sheet(session: Session, sheet_id: int, now: datetime | None = None) -> None:
    sheet = get_or_fail(session, OwnSheet, sheet_id, "una ficha")
    if not can_delete(sheet, now or datetime.now(UTC)):
        raise ConflictError(
            "Ya está publicada o han pasado 24 horas: se queda en el historial, acierte o falle"
        )
    session.delete(sheet)
    session.flush()


def _euros(minor: int) -> str:
    return str(Money(minor, BASE_CURRENCY))


def sheet_message(sheet: OwnSheet, zone: ZoneInfo) -> str:
    """El texto para publicar, sin formato: vale para Telegram, WhatsApp o un correo."""
    result = outcome(numbers_of(sheet))
    code = f" · {sheet.sku}" if sheet.sku else ""
    exit_plan = sheet.exit_plan.rstrip(".") + "."
    if sheet.return_by_at is not None:
        exit_plan += f" Devolución hasta el {sheet.return_by_at.astimezone(zone):%d/%m/%Y}."
    lines = [
        f"👟 {sheet.model}{code}",
        f"Tallas que compensan: {sheet.sizes}",
        "",
        f"Tienda: {sheet.shop}, {_euros(sheet.shop_minor)} "
        f"(visto el {sheet.created_at.astimezone(zone):%d/%m a las %H:%M})",
        f"Paga como máximo: {_euros(result.limit_minor or 0)}",
        "",
        f"Si se vende bien, a {_euros(sheet.usual_sale_minor)}: "
        f"te quedan unos {_euros(result.profit_minor)}",
        f"Si se vende barato, a {_euros(sheet.low_sale_minor)}: {_euros(result.low_profit_minor)}",
        f"Cuenta hecha para vender en {sheet.marketplace}, con comisión, envío y una reserva por "
        "devoluciones.",
        "",
        f"Riesgo principal: {sheet.risk}",
        f"Si no se vende: {exit_plan}",
        "",
        sheet.shop_url,
        "Es una estimación. Puedes perder dinero. Comprueba el precio antes de comprar.",
    ]
    if sheet.is_affiliate:
        lines.append("Publicidad: si compras desde este enlace, cobro una comisión.")
    return "\n".join(lines)


def result_text(sheet: OwnSheet) -> str:
    return "ACIERTO" if is_hit(sheet) else "FALLO"


def review_message(sheet: OwnSheet, totals: Record, zone: ZoneInfo) -> str:
    """El resultado de una ficha revisada, para publicarlo acierte o falle."""
    estimated = outcome(numbers_of(sheet)).profit_minor
    return "\n".join(
        (
            f"Revisión de {sheet.model}, ficha del {sheet.created_at.astimezone(zone):%d/%m/%Y}.",
            f"Estimé que quedarían {_euros(estimated)}. "
            f"Hoy quedarían {_euros(review_profit(sheet) or 0)}.",
            f"Resultado: {result_text(sheet)}. Motivo: {sheet.review_note}",
            f"Aciertos hasta hoy: {totals.hits} de {totals.reviewed}.",
        )
    )


def record_message(sheets: Sequence[OwnSheet], now: datetime, zone: ZoneInfo) -> str:
    """El historial entero en un mensaje: aciertos, fallos y lo que falta por revisar."""
    totals = record(sheets, now)
    reviewed = [s for s in sheets if s.reviewed_at is not None]
    lines = [
        f"Historial de fichas. Aciertos: {totals.hits} de {totals.reviewed} revisadas.",
        f"Pendientes de revisar: {totals.due}. "
        f"Con menos de {REVIEW_AFTER.days} días: {totals.waiting}.",
        "",
    ]
    for sheet in reviewed[:MAX_LISTED]:
        lines.append(
            f"{result_text(sheet)} · {sheet.model} "
            f"({sheet.created_at.astimezone(zone):%d/%m/%Y}): "
            f"estimé {_euros(outcome(numbers_of(sheet)).profit_minor)}, "
            f"quedarían {_euros(review_profit(sheet) or 0)}"
        )
    if len(reviewed) > MAX_LISTED:
        lines.append(f"Y otras {len(reviewed) - MAX_LISTED} más antiguas, incluidas en la cuenta.")
    lines += ["", "Son cuentas con el precio del día de la revisión, no ventas hechas."]
    return "\n".join(lines)


def can_publish(sheet: OwnSheet, now: datetime) -> bool:
    return sheet.sent_at is None and now - sheet.created_at < PUBLISHABLE


def can_publish_result(sheet: OwnSheet) -> bool:
    return sheet.reviewed_at is not None and sheet.result_sent_at is None


def publish_sheet(
    session: Session,
    channel: Notifier,
    sheet_id: int,
    zone: ZoneInfo,
    now: datetime | None = None,
) -> None:
    """Publica la ficha en el canal, una sola vez. Hace ``commit``."""
    now = now or datetime.now(UTC)
    sheet = get_or_fail(session, OwnSheet, sheet_id, "una ficha")
    if not can_publish(sheet, now):
        raise ConflictError(
            "Esta ficha ya está publicada"
            if sheet.sent_at is not None
            else "El precio se miró hace más de un día. Compruébalo y haz otra ficha"
        )
    _publish(session, channel, sheet, OwnSheet.sent_at, sheet_message(sheet, zone), now)


def publish_result(
    session: Session,
    channel: Notifier,
    sheet_id: int,
    zone: ZoneInfo,
    now: datetime | None = None,
) -> None:
    """Publica el resultado de una ficha revisada, una sola vez. Hace ``commit``."""
    now = now or datetime.now(UTC)
    sheet = get_or_fail(session, OwnSheet, sheet_id, "una ficha")
    if not can_publish_result(sheet):
        raise ConflictError("Falta revisar la ficha o su resultado ya está publicado")
    text = review_message(sheet, record(list_sheets(session), now), zone)
    _publish(session, channel, sheet, OwnSheet.result_sent_at, text, now)


def _publish(
    session: Session,
    channel: Notifier,
    sheet: OwnSheet,
    column: InstrumentedAttribute[datetime | None],
    text: str,
    now: datetime,
) -> None:
    # Se reserva antes de enviar: dos pulsaciones no publican dos veces.
    claimed = session.execute(
        update(OwnSheet).where(OwnSheet.id == sheet.id, column.is_(None)).values({column: now})
    )
    session.commit()
    session.refresh(sheet)
    if claimed.rowcount != 1:
        raise ConflictError("Ya está publicado")
    try:
        channel.send(text)
    except NotificationError as exc:
        session.execute(update(OwnSheet).where(OwnSheet.id == sheet.id).values({column: None}))
        session.commit()
        session.refresh(sheet)
        raise RuleViolation(
            f"{exc}. Comprueba que el bot es administrador del canal y mira si el mensaje ha "
            "llegado antes de repetir"
        ) from exc
