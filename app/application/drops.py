"""Casos de uso de fuentes y lanzamientos. El llamador hace ``commit``."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_changes,
    check_url,
    get_or_fail,
    require_amounts,
    require_not_future,
    require_text,
)
from app.application.products import get_product
from app.domain.models import ReleaseStatus, SourceType, is_confirmed_release
from app.domain.money import MoneyError, validate_currency
from app.infrastructure.database.models import Drop, Source

DROP_FIELDS = (
    "source_id",
    "release_at",
    "release_time_known",
    "release_status",
    "retail_price_minor",
    "currency",
    "official_url",
    "last_verified_at",
    "notes",
)


def create_source(
    session: Session,
    *,
    name: str,
    source_type: SourceType,
    access_method: str | None = None,
    terms_url: str | None = None,
) -> Source:
    name = require_text(name, "El nombre de la fuente")
    if SourceType(source_type) is SourceType.DEMO:
        raise RuleViolation("Las fuentes de demostración solo las crea su conector")
    check_url(terms_url)
    if session.scalar(select(Source).where(func.lower(Source.name) == name.lower())):
        raise ConflictError(f"Ya existe la fuente {name}")
    source = Source(
        name=name,
        source_type=SourceType(source_type).value,
        access_method=access_method,
        terms_url=terms_url,
        enabled=True,
    )
    session.add(source)
    session.flush()
    return source


def list_sources(session: Session) -> list[Source]:
    return list(session.scalars(select(Source).order_by(Source.name)))


def _validate(session: Session, values: dict[str, Any]) -> dict[str, Any]:
    if "source_id" in values:
        get_or_fail(session, Source, values["source_id"], "una fuente")
    if values.get("retail_price_minor") is not None:
        require_amounts(retail_price_minor=values["retail_price_minor"])
    check_url(values.get("official_url"))
    require_not_future("La fecha de verificación", values.get("last_verified_at"))
    if "currency" in values:
        try:
            values["currency"] = validate_currency(values["currency"])
        except MoneyError as exc:
            raise RuleViolation(str(exc)) from exc
    if "release_status" in values:
        values["release_status"] = ReleaseStatus(values["release_status"]).value
    return values


def create_drop(session: Session, *, product_id: int, source_id: int, **values: Any) -> Drop:
    """Registra un lanzamiento. Sin estado explícito se guarda como rumor."""
    check_changes(values, DROP_FIELDS, ("release_status", "currency", "release_time_known"))
    product = get_product(session, product_id)
    drop = Drop(product=product, **_validate(session, {"source_id": source_id, **values}))
    session.add(drop)
    session.flush()
    return drop


def update_drop(session: Session, drop_id: int, changes: dict[str, Any]) -> Drop:
    check_changes(
        changes, DROP_FIELDS, ("source_id", "release_status", "currency", "release_time_known")
    )
    if "release_at" in changes:
        # Una fecha nueva trae su hora, salvo que se diga lo contrario.
        changes = {"release_time_known": True} | changes
    drop = get_drop(session, drop_id)
    for name, value in _validate(session, dict(changes)).items():
        setattr(drop, name, value)
    session.flush()
    session.refresh(drop)
    return drop


def get_drop(session: Session, drop_id: int) -> Drop:
    return get_or_fail(session, Drop, drop_id, "un lanzamiento")


def release_text(drop: Drop, timezone: ZoneInfo) -> str:
    """Fecha local del lanzamiento, sin inventar la hora si no se conoce."""
    if drop.release_at is None:
        return "Desconocida"
    local = drop.release_at.astimezone(timezone)
    return f"{local:%d/%m/%Y %H:%M}" if drop.release_time_known else f"{local:%d/%m/%Y}, sin hora"


def list_drops(
    session: Session, *, confirmed_only: bool = False, release_from: datetime | None = None
) -> list[Drop]:
    """Lanzamientos por fecha; los que no tienen fecha conocida, al final."""
    query = select(Drop).options(joinedload(Drop.product), joinedload(Drop.source))
    if confirmed_only:
        confirmed = [s.value for s in ReleaseStatus if is_confirmed_release(s)]
        query = query.where(Drop.release_status.in_(confirmed))
    if release_from is not None:
        query = query.where(Drop.release_at >= release_from)
    return list(session.scalars(query.order_by(Drop.release_at.asc().nulls_last(), Drop.id)))
