"""Envío de avisos informativos sin repeticiones y con un máximo por hora.

Cada aviso tiene una ``dedupe_key`` única. Se reserva en la base antes de enviarlo,
de modo que dos procesos no pueden mandar el mismo.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.application import flags
from app.domain.errors import ErrorKind
from app.domain.models import NotificationStatus
from app.domain.sanitizing import sanitize
from app.infrastructure.database.models import Notification

logger = logging.getLogger(__name__)

SIMULATION_TAG = "[SIMULACIÓN]"
MAX_ATTEMPTS = 5
# Un aviso que lleva tanto tiempo "enviándose" quedó a medias por un corte.
STUCK_AFTER = timedelta(minutes=10)


class NotificationError(RuntimeError):
    """No se pudo enviar el mensaje. El texto nunca contiene credenciales."""

    kind = ErrorKind.NOTIFICATION

    def __init__(self, message: str = "", *, kind: ErrorKind | None = None) -> None:
        super().__init__(message)
        if kind is not None:
            self.kind = kind


@dataclass(frozen=True, slots=True)
class LinkButton:
    """Botón que solo abre una página web; no puede ejecutar ninguna acción."""

    label: str
    url: str


class Notifier(Protocol):
    def send(self, text: str, buttons: Sequence[LinkButton] = ()) -> None:
        """Envía un texto o lanza ``NotificationError``."""


class DeliveryOutcome(StrEnum):
    SENT = "sent"
    DISABLED = "disabled"
    DUPLICATE = "duplicate"
    RATE_LIMITED = "rate_limited"
    FAILED = "failed"
    BLOCKED = "blocked"  # Telegram rechazó la credencial: no se reintenta solo


def tag_simulation(text: str, *, simulation: bool) -> str:
    return f"{SIMULATION_TAG}\n{text}" if simulation else text


@dataclass(frozen=True, slots=True)
class DeliveryHistory:
    """Últimos envíos guardados: lo único que demuestra si Telegram funciona."""

    last_sent_at: datetime | None
    last_failed_at: datetime | None

    @property
    def failing(self) -> bool:
        if self.last_failed_at is None:
            return False
        return self.last_sent_at is None or self.last_failed_at > self.last_sent_at


def delivery_history(session: Session) -> DeliveryHistory:
    failed = Notification.status == NotificationStatus.FAILED.value
    return DeliveryHistory(
        session.scalar(
            select(Notification.sent_at)
            .where(Notification.sent_at.is_not(None))
            .order_by(Notification.sent_at.desc())
            .limit(1)
        ),
        session.scalar(
            select(Notification.last_attempt_at)
            .where(failed)
            .order_by(Notification.last_attempt_at.desc())
            .limit(1)
        ),
    )


def _rate_limited(session: Session, max_per_hour: int, now: datetime) -> bool:
    recent = session.scalar(
        select(func.count(Notification.id)).where(Notification.sent_at > now - timedelta(hours=1))
    )
    return recent >= max_per_hour


def _claim(session: Session, key: str, now: datetime) -> Notification | None:
    """Reserva el aviso. ``None`` si ya se envió, se está enviando o agotó sus intentos."""
    existing = session.scalar(select(Notification).where(Notification.dedupe_key == key))
    if existing is None:
        record = Notification(
            dedupe_key=key, status=NotificationStatus.SENDING.value, attempts=1, last_attempt_at=now
        )
        session.add(record)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        return record
    stuck = (
        existing.status == NotificationStatus.SENDING.value
        and existing.last_attempt_at < now - STUCK_AFTER
    )
    if existing.attempts >= MAX_ATTEMPTS or not (
        stuck or existing.status == NotificationStatus.FAILED.value
    ):
        return None
    claimed = session.execute(
        update(Notification)
        .where(
            Notification.id == existing.id,
            Notification.status == existing.status,
            Notification.attempts == existing.attempts,
        )
        .values(
            status=NotificationStatus.SENDING.value,
            attempts=existing.attempts + 1,
            last_attempt_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.refresh(existing)
    return existing if claimed.rowcount == 1 else None


def notify(
    session: Session,
    notifier: Notifier | None,
    *,
    key: str,
    text: str,
    max_per_hour: int,
    simulation: bool,
    buttons: Sequence[LinkButton] = (),
    now: datetime | None = None,
) -> DeliveryOutcome:
    """Envía un aviso una sola vez. Hace ``commit``; un fallo no se propaga."""
    now = now or datetime.now(UTC)
    if notifier is None:
        return DeliveryOutcome.DISABLED
    if flags.telegram_block(session) is not None:
        return DeliveryOutcome.BLOCKED
    if _rate_limited(session, max_per_hour, now):
        return DeliveryOutcome.RATE_LIMITED
    record = _claim(session, key, now)
    if record is None:
        return DeliveryOutcome.DUPLICATE
    try:
        notifier.send(tag_simulation(text, simulation=simulation), buttons)
    except NotificationError as exc:
        record.status = NotificationStatus.FAILED.value
        blocked = exc.kind is ErrorKind.PERMISSION
        if blocked:
            # El aviso no tiene la culpa: no gasta intento y saldrá cuando se corrija.
            record.attempts -= 1
            flags.block_telegram(session, sanitize(exc))
        session.commit()
        logger.warning(
            "Aviso no enviado",
            extra={"result": "failed", "error": sanitize(exc), "error_kind": exc.kind.value},
        )
        return DeliveryOutcome.BLOCKED if blocked else DeliveryOutcome.FAILED
    record.status, record.sent_at = NotificationStatus.SENT.value, now
    session.commit()
    return DeliveryOutcome.SENT
