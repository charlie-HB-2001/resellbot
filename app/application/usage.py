"""Consultas hechas a una fuente que cobra por ellas, contadas en este equipo."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.application import flags


def _key(connector_key: str) -> str:
    return f"usage:{connector_key}"


def _month(now: datetime) -> str:
    return f"{now.astimezone(UTC):%Y-%m}"


def queries_this_month(session: Session, connector_key: str, now: datetime) -> int:
    month, _, count = (flags.get_flag(session, _key(connector_key)) or "").partition(":")
    return int(count) if month == _month(now) and count.isdigit() else 0


def add_queries(session: Session, connector_key: str, count: int, now: datetime) -> None:
    """Suma consultas a las del mes. El llamador hace ``commit``."""
    if count:
        total = queries_this_month(session, connector_key, now) + count
        flags.set_flag(session, _key(connector_key), f"{_month(now)}:{total}", now)
