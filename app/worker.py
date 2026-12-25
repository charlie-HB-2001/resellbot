"""Proceso de automatización: programador de tareas y comandos de Telegram.

Debe haber uno solo por base de datos; un segundo se niega a arrancar.
"""

from __future__ import annotations

import logging
import signal
import threading
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.application import flags
from app.application.settings_editor import SettingsWatch
from app.application.tasks import TaskServices, build_tasks
from app.config import Settings
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.scheduler import TaskScheduler
from app.infrastructure.telegram.client import (
    POLL_SECONDS,
    TIMEOUT_SECONDS,
    TelegramClient,
    build_client,
    build_notifier,
)
from app.infrastructure.telegram.polling import poll_forever

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 20


class WorkerAlreadyRunning(RuntimeError):
    """Ya hay un programador en marcha con esta base de datos."""


class Worker:
    def __init__(
        self,
        settings: Settings,
        sessions: sessionmaker[Session],
        client: TelegramClient | None = None,
        watch: SettingsWatch | None = None,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._client = client or build_client(settings)
        self._id = uuid4().hex
        services = TaskServices(settings, build_notifier(settings), build_connectors(settings))
        self.scheduler = TaskScheduler(sessions, build_tasks(services))
        self.stop_event = threading.Event()
        self._watch = SettingsWatch() if watch is None else watch
        self.reload_requested = False

    def _beat(self) -> None:
        with self._sessions() as session:
            other = flags.active_worker(session)
            if other not in (None, self._id):
                raise WorkerAlreadyRunning(
                    "Ya hay un programador en marcha con esta base de datos. Si se cerró de "
                    "golpe, espera un minuto y vuelve a intentarlo."
                )
            flags.set_flag(session, flags.WORKER, self._id, datetime.now(UTC))
            session.commit()

    def run(self) -> None:
        """Bloquea hasta que se active ``stop_event`` o cambie la configuración.

        En ese caso ``reload_requested`` queda activo: hay que crear otro ``Worker``.
        """
        self._beat()
        with self._sessions() as session:
            # Al arrancar puede haber cambiado el token: se le da otra oportunidad.
            flags.unblock_telegram(session)
            session.commit()
        polling: threading.Thread | None = None
        try:
            self.scheduler.start()
            logger.info("Programador en marcha", extra={"result": "ok"})
            if self._client is None:
                logger.info("Telegram desactivado: falta TELEGRAM_BOT_TOKEN")
            else:
                polling = threading.Thread(
                    target=poll_forever,
                    args=(self._client, self._sessions, self._settings, self.stop_event),
                    name="telegram",
                    daemon=True,
                )
                polling.start()
            while not self.stop_event.wait(HEARTBEAT_SECONDS):
                try:
                    self._beat()
                except WorkerAlreadyRunning:
                    raise
                except Exception as exc:
                    logger.error("No se pudo guardar la señal de vida", exc_info=exc)
                if self._watch.changed():
                    self.reload_requested = True
                    logger.info("La configuración ha cambiado: se vuelve a cargar")
                    break
        finally:
            self.stop_event.set()
            self.scheduler.stop()
            if self.reload_requested and polling is not None:
                # Telegram no admite dos lecturas a la vez del mismo bot.
                polling.join(POLL_SECONDS + TIMEOUT_SECONDS)
            self._forget()
            logger.info("Programador detenido")

    def _forget(self) -> None:
        with self._sessions() as session:
            if flags.get_flag(session, flags.WORKER) == self._id:
                flags.set_flag(session, flags.WORKER, None)
                session.commit()

    def handle_signals(self) -> None:
        for name in (signal.SIGINT, signal.SIGTERM):
            signal.signal(name, lambda *_: self.stop_event.set())
