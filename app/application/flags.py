"""Valores compartidos entre procesos: pausa general y señal de vida del programador."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.infrastructure.database.models import SystemFlag

PAUSED = "paused"
WORKER = "worker"
TELEGRAM_OFFSET = "telegram_offset"
TELEGRAM_BLOCKED = "telegram_blocked"
KEY_LENGTH, VALUE_LENGTH = 50, 200
# El programador da señal cada 20 s; pasado este tiempo se considera detenido.
WORKER_TIMEOUT = timedelta(seconds=60)


def get_flag(session: Session, key: str) -> str | None:
    flag = session.get(SystemFlag, key, populate_existing=True)
    return flag.value if flag else None


def set_flag(session: Session, key: str, value: str | None, now: datetime | None = None) -> None:
    """Guarda un valor; ``None`` lo borra. El llamador hace ``commit``."""
    flag = session.get(SystemFlag, key, populate_existing=True)
    if value is None:
        if flag is not None:
            session.delete(flag)
    elif flag is None:
        session.add(SystemFlag(key=key, value=value, updated_at=now or datetime.now(UTC)))
    else:
        flag.value, flag.updated_at = value, now or datetime.now(UTC)
    session.flush()


def is_paused(session: Session) -> bool:
    return get_flag(session, PAUSED) == "1"


def set_paused(session: Session, paused: bool) -> None:
    """Pausa o reanuda todas las tareas no críticas. El llamador hace ``commit``."""
    set_flag(session, PAUSED, "1" if paused else None)


def telegram_block(session: Session) -> str | None:
    """Por qué Telegram rechaza la credencial, o ``None`` si se puede usar."""
    return get_flag(session, TELEGRAM_BLOCKED)


def block_telegram(session: Session, reason: str) -> None:
    """Deja de llamar a Telegram hasta ``unblock_telegram``. El llamador hace ``commit``."""
    set_flag(session, TELEGRAM_BLOCKED, reason[:VALUE_LENGTH])


def unblock_telegram(session: Session) -> None:
    set_flag(session, TELEGRAM_BLOCKED, None)


def forget_telegram(session: Session) -> None:
    """Olvida lo guardado del bot anterior, al cambiar de token. El llamador hace ``commit``."""
    unblock_telegram(session)
    set_flag(session, TELEGRAM_OFFSET, None)


def active_worker(session: Session, now: datetime | None = None) -> str | None:
    """Identificador del programador en marcha, o ``None`` si no hay ninguno."""
    flag = session.get(SystemFlag, WORKER, populate_existing=True)
    if flag is None or flag.updated_at < (now or datetime.now(UTC)) - WORKER_TIMEOUT:
        return None
    return flag.value
