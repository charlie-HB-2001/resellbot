"""Tabla de tarifas por marketplace y región. El llamador hace ``commit``.

ResellBot no trae ninguna tarifa: las escribe el usuario desde su fuente.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_url,
    get_or_fail,
    require_amounts,
    require_not_future,
    require_text,
)
from app.domain.money import BASE_CURRENCY
from app.domain.pricing import BASIS_POINTS, normalize_region
from app.infrastructure.database.models import FeeSchedule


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
