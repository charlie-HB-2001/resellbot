"""Lectura de comandos de Telegram por consulta periódica, sin abrir ningún puerto."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from app.application import flags
from app.application.bot import handle_command, is_public, parse_update
from app.application.notifications import NotificationError
from app.application.public_bot import RateLimiter
from app.config import Settings
from app.domain.errors import ErrorKind
from app.domain.sanitizing import sanitize
from app.infrastructure.telegram.client import TelegramClient

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 300
BLOCKED_WAIT_SECONDS = 30


def poll_once(
    client: TelegramClient,
    sessions: sessionmaker[Session],
    settings: Settings,
    limiter: RateLimiter | None = None,
) -> int:
    """Atiende los mensajes pendientes y devuelve cuántos había.

    El avance se guarda antes de atender cada mensaje: un reinicio no lo repite.
    """
    limiter = limiter or RateLimiter()
    with sessions() as session:
        stored = flags.get_flag(session, flags.TELEGRAM_OFFSET)
    updates = client.get_updates(int(stored) if stored else None)
    for update in updates:
        with sessions() as session:
            flags.set_flag(session, flags.TELEGRAM_OFFSET, str(update["update_id"] + 1))
            session.commit()
            command = parse_update(update)
            if command is None:
                continue
            # El límite es solo para los de fuera: no pueden dejar sin respuesta al dueño.
            if is_public(command, settings) and not limiter.allow(
                command.chat_id, datetime.now(UTC)
            ):
                continue
            try:
                reply = handle_command(session, settings, command)
                if reply is not None:
                    client.send_message(command.chat_id, reply)
            except NotificationError as exc:
                logger.warning("Respuesta no enviada", extra={"error": sanitize(exc)})
            except Exception as exc:  # un comando que falla no detiene el bot
                logger.error("Comando fallido", exc_info=exc)
    return len(updates)


def _is_blocked(sessions: sessionmaker[Session]) -> bool:
    with sessions() as session:
        return flags.telegram_block(session) is not None


def _block(sessions: sessionmaker[Session], reason: str) -> None:
    with sessions() as session:
        flags.block_telegram(session, reason)
        session.commit()


def poll_forever(
    client: TelegramClient,
    sessions: sessionmaker[Session],
    settings: Settings,
    stop: threading.Event,
) -> None:
    """Atiende comandos hasta que se active ``stop``, con esperas crecientes si falla.

    Si Telegram rechaza la credencial deja de llamarlo hasta que el usuario lo reactive.
    """
    wait = 5
    limiter = RateLimiter()
    while not stop.is_set():
        try:
            if _is_blocked(sessions):
                stop.wait(BLOCKED_WAIT_SECONDS)
                continue
            poll_once(client, sessions, settings, limiter)
            wait = 5
        except Exception as exc:
            expected = isinstance(exc, NotificationError)
            logger.warning(
                "No se pueden leer los comandos",
                extra={"error": sanitize(exc) if expected else type(exc).__name__},
            )
            if expected and exc.kind is ErrorKind.PERMISSION:
                _block(sessions, sanitize(exc))
                continue
            stop.wait(wait)
            wait = min(wait * 2, MAX_WAIT_SECONDS)
