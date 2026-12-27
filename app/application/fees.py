"""Tabla de tarifas por marketplace y región. El llamador hace ``commit``.

Las escribe el usuario desde su fuente. ``KNOWN_FEES`` trae las de tres plataformas, leídas en su
página oficial: solo se guardan si el usuario lo pide, y con la fecha en que se miraron.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.deal_sheets import FEE_BASIS_POINTS, FEE_URL, USD_TO_EUR
from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_url,
    get_or_fail,
    require_amounts,
    require_not_future,
    require_text,
)
from app.domain.money import BASE_CURRENCY, Money, convert
from app.domain.pricing import BASIS_POINTS, normalize_region
from app.infrastructure.database.models import FeeSchedule

KNOWN_FEES_AT = datetime(2026, 12, 26, 12, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class KnownFee:
    marketplace: str
    fee_basis_points: int
    fixed_fee_minor: int
    source_url: str
    detail: str
    # Por debajo de este precio de venta la plataforma cobra un mínimo que la cuenta no incluye
    minimum_below_minor: int = 0


KNOWN_FEES = (
    KnownFee(
        "StockX",
        FEE_BASIS_POINTS,
        0,
        FEE_URL,
        "Vendedor nuevo: 9 % de comisión y 3 % de cobro. Tiene un mínimo de 5 €, que esta cuenta "
        "no aplica: en ventas baratas cobra más.",
        minimum_below_minor=5_556,  # 5 € son el 9 % de 55,56 €
    ),
    KnownFee(
        "GOAT (alias)",
        1_240,
        convert(Money(800, "USD"), USD_TO_EUR).converted.amount_minor,
        "https://www.alias.org/fees",
        "9,5 % de comisión, 2,9 % al retirar el dinero y 8 $ fijos desde España, pasados a euros. "
        "Fuera de EE. UU. no admite a todo el mundo.",
    ),
    KnownFee(
        "Vinted",
        0,
        0,
        "https://vinted.es/our-platform",
        "Vender es gratis: la tasa la paga quien compra.",
    ),
)
KNOWN_REGION = "ES"


def create_fee_schedule(
    session: Session,
    *,
    marketplace: str,
    region: str,
    fee_basis_points: int,
    fixed_fee_minor: int = 0,
    verified_at: datetime | None = None,
    source_url: str | None = None,
) -> FeeSchedule:
    """Añade una tarifa en EUR. Sustituye a la anterior, que se conserva."""
    require_amounts(fee_basis_points=fee_basis_points, fixed_fee_minor=fixed_fee_minor)
    if fee_basis_points > BASIS_POINTS:
        raise RuleViolation("La comisión no puede superar el 100 %")
    require_not_future("La fecha de verificación", verified_at)
    check_url(source_url)
    fee = FeeSchedule(
        marketplace=require_text(marketplace, "El marketplace"),
        region=normalize_region(require_text(region, "La región")),
        fee_basis_points=fee_basis_points,
        fixed_fee_minor=fixed_fee_minor,
        currency=BASE_CURRENCY,
        verified_at=verified_at,
        source_url=source_url,
    )
    session.add(fee)
    session.flush()
    return fee


def list_fee_schedules(session: Session) -> list[FeeSchedule]:
    """La tarifa vigente (la última guardada) de cada marketplace y región, si no se retiró."""
    current = select(func.max(FeeSchedule.id)).group_by(
        func.lower(FeeSchedule.marketplace), FeeSchedule.region
    )
    return list(
        session.scalars(
            select(FeeSchedule)
            .where(FeeSchedule.id.in_(current), FeeSchedule.retired_at.is_(None))
            .order_by(func.lower(FeeSchedule.marketplace), FeeSchedule.region)
        )
    )


def missing_known_fees(session: Session) -> list[KnownFee]:
    """Las de plataformas que el usuario no ha guardado nunca, ni siquiera para retirarlas."""
    used = {name.casefold() for name in session.scalars(select(FeeSchedule.marketplace))}
    return [
        fee
        for fee in KNOWN_FEES
        if not {fee.marketplace.casefold(), fee.marketplace.split()[0].casefold()} & used
    ]


def charges_minimum(marketplace: str, sale_price_minor: int) -> bool:
    """Si con ese precio de venta se cobra más que la comisión, por su importe mínimo."""
    return any(
        fee.marketplace.casefold() == marketplace.casefold()
        and sale_price_minor < fee.minimum_below_minor
        for fee in KNOWN_FEES
    )


def add_known_fees(session: Session) -> int:
    """Guarda las que faltan, con su página y su fecha. Devuelve cuántas."""
    missing = missing_known_fees(session)
    for fee in missing:
        create_fee_schedule(
            session,
            marketplace=fee.marketplace,
            region=KNOWN_REGION,
            fee_basis_points=fee.fee_basis_points,
            fixed_fee_minor=fee.fixed_fee_minor,
            verified_at=KNOWN_FEES_AT,
            source_url=fee.source_url,
        )
    return len(missing)


def retire_fee_schedule(
    session: Session, fee_schedule_id: int, now: datetime | None = None
) -> FeeSchedule:
    """Deja de usar una tarifa vigente. No se borra: guardarla de nuevo la recupera."""
    fee = get_current_fee(session, fee_schedule_id)
    fee.retired_at = now or datetime.now(UTC)
    session.flush()
    return fee


def get_current_fee(session: Session, fee_schedule_id: int) -> FeeSchedule:
    fee = get_or_fail(session, FeeSchedule, fee_schedule_id, "una tarifa")
    if fee.retired_at is not None:
        raise ConflictError("Esa tarifa se retiró. Elige otra o vuelve a guardarla")
    if fee.id not in {current.id for current in list_fee_schedules(session)}:
        raise ConflictError("Hay una tarifa más reciente para ese marketplace y región")
    return fee
