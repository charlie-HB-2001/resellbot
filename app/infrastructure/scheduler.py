"""Programador APScheduler: decide cuándo; ``run_task`` decide si se puede y cómo.

Cada tarea es un único trabajo con su clave como identificador. Al terminar se vuelve
a programar para la fecha guardada en la base, que incluye los reintentos.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session, sessionmaker

from app.application.task_runner import TaskDefinition, list_states, run_task
from app.domain.models import TaskStatus
from app.infrastructure.database.models import TaskState

logger = logging.getLogger(__name__)

STARTUP_DELAY = timedelta(seconds=5)
BUSY_DELAY = timedelta(minutes=1)


class TaskScheduler:
    def __init__(
        self, sessions: sessionmaker[Session], definitions: dict[str, TaskDefinition]
    ) -> None:
        self._sessions = sessions
        self._definitions = definitions
        self._scheduler = BackgroundScheduler(timezone=UTC)

    def start(self) -> None:
        """Programa las tareas; las que quedaron pendientes se ejecutan enseguida."""
        now = datetime.now(UTC)
        with self._sessions() as session:
            states = list_states(session, self._definitions)
            for state in states:
                definition = self._definitions[state.key]
                # Una tarea diaria nueva espera a su hora; las demás empiezan ya.
                first = definition.next_after(now) if definition.daily_at else now
                # Si se acortó el intervalo, no se espera a la fecha antigua.
                planned = min(state.next_run_at or first, definition.next_after(now))
                state.next_run_at = max(planned, now + STARTUP_DELAY)
                self._schedule(state.key, state.next_run_at)
            session.commit()
        self._scheduler.start()

    def stop(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=True)

    def job_ids(self) -> set[str]:
        return {job.id for job in self._scheduler.get_jobs()}

    def _schedule(self, key: str, when: datetime) -> None:
        self._scheduler.add_job(
            self._fire,
            "date",
            run_date=when,
            args=[key],
            id=key,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=None,  # tras una suspensión del equipo, se ejecuta al volver
            replace_existing=True,
        )

    def _fire(self, key: str) -> None:
        definition = self._definitions[key]
        following = datetime.now(UTC) + BUSY_DELAY
        try:
            following = self._run_if_due(definition)
        except Exception as exc:  # p. ej. base de datos ocupada: se reintenta, no se pierde
            logger.error("No se pudo ejecutar la tarea", exc_info=exc, extra={"task_id": key})
        finally:
            if self._scheduler.running:
                self._schedule(key, following)

    def _run_if_due(self, definition: TaskDefinition) -> datetime:
        now = datetime.now(UTC)
        planned = self._next_run(definition.key)
        if planned is not None and planned > now:
            return planned  # ya se ejecutó a mano desde el panel o la API
        outcome = run_task(self._sessions, definition)
        planned = self._next_run(definition.key)
        now = datetime.now(UTC)
        if planned is None or planned <= now:
            busy = outcome.status is TaskStatus.SKIPPED
            return now + BUSY_DELAY if busy else definition.next_after(now)
        return planned

    def _next_run(self, key: str) -> datetime | None:
        with self._sessions() as session:
            return session.get(TaskState, key).next_run_at
