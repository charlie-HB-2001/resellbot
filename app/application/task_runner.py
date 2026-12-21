"""Ejecución controlada de tareas: reserva, tiempo máximo, reintentos y registro.

La reserva se guarda en la base de datos, así que el programador, la API y el panel
no pueden ejecutar la misma tarea a la vez aunque sean procesos distintos.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.connectors import elapsed_ms
from app.application.errors import ApplicationError, NotFoundError, classify_error
from app.application.flags import is_paused
from app.application.notifications import NotificationError
from app.domain.errors import ErrorKind
from app.domain.models import TaskStatus
from app.domain.sanitizing import sanitize
from app.infrastructure.connectors.base import ConnectorError
from app.infrastructure.database.models import TaskRun, TaskState

logger = logging.getLogger(__name__)

# Espera antes de cada reintento. Agotados, se vuelve al horario normal.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
KEEP_RUNS = timedelta(days=30)
# Margen de la reserva sobre el tiempo máximo, por si el proceso se corta sin liberarla.
LEASE_MARGIN = timedelta(minutes=5)
SAFE_ERRORS = (ApplicationError, ConnectorError, NotificationError)


class TaskCancelled(RuntimeError):
    """La tarea superó su tiempo máximo y debe detenerse."""


class TaskFailed(ApplicationError):
    """La tarea terminó con un problema que conviene mostrar."""

    kind = ErrorKind.UNEXPECTED

    def __init__(self, message: str, *, kind: ErrorKind | None = None) -> None:
        super().__init__(message)
        if kind is not None:
            self.kind = kind


class TaskContext:
    """Lo que recibe una tarea. Debe llamar a ``check`` entre paso y paso."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.cancelled = threading.Event()

    def check(self) -> None:
        if self.cancelled.is_set():
            raise TaskCancelled


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    key: str
    title: str
    run: Callable[[TaskContext], str]
    interval: timedelta | None = None  # cada cuánto...
    daily_at: time | None = None  # ...o a qué hora local, una vez al día
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    timeout: timedelta = timedelta(minutes=2)
    critical: bool = False  # la pausa general no la detiene

    def __post_init__(self) -> None:
        if (self.interval is None) == (self.daily_at is None):
            raise ValueError("Una tarea necesita un intervalo o una hora, no ambos")

    def next_after(self, now: datetime) -> datetime:
        if self.interval is not None:
            return now + self.interval
        local = now.astimezone(self.timezone)
        candidate = datetime.combine(local.date(), self.daily_at, tzinfo=self.timezone)
        if candidate <= local:
            candidate = datetime.combine(
                local.date() + timedelta(days=1), self.daily_at, tzinfo=self.timezone
            )
        return candidate.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    status: TaskStatus
    message: str
    error_kind: ErrorKind | None = None


def ensure_states(session: Session, definitions: dict[str, TaskDefinition]) -> None:
    """Crea el registro de las tareas nuevas. Hace ``commit``."""
    known = set(session.scalars(select(TaskState.key)))
    missing = [key for key in definitions if key not in known]
    if not missing:
        return
    session.add_all(TaskState(key=key, consecutive_failures=0) for key in missing)
    try:
        session.commit()
    except IntegrityError:  # otro proceso las creó a la vez
        session.rollback()


def set_task_paused(session: Session, key: str, paused: bool) -> None:
    """Pausa o reanuda una tarea concreta, también las críticas. Hace ``commit``."""
    session.execute(update(TaskState).where(TaskState.key == key).values(paused=paused))
    session.commit()


def _claim(session: Session, definition: TaskDefinition, lease: str, now: datetime) -> bool:
    claimed = session.execute(
        update(TaskState)
        .where(
            TaskState.key == definition.key,
            or_(TaskState.lease_until.is_(None), TaskState.lease_until < now),
        )
        .values(lease_id=lease, lease_until=now + definition.timeout + LEASE_MARGIN)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    return claimed.rowcount == 1


def _is_paused(session: Session, definition: TaskDefinition) -> bool:
    state = session.get(TaskState, definition.key, populate_existing=True)
    return state.paused or (not definition.critical and is_paused(session))


def _release(sessions: sessionmaker[Session], key: str, lease: str) -> None:
    with sessions() as session:
        session.execute(
            update(TaskState)
            .where(TaskState.key == key, TaskState.lease_id == lease)
            .values(lease_id=None, lease_until=None)
        )
        session.commit()


def _execute(
    sessions: sessionmaker[Session], definition: TaskDefinition, lease: str
) -> TaskOutcome:
    """Ejecuta la tarea en un hilo aparte para poder dejar de esperarla.

    Python no permite matar un hilo: al agotarse el tiempo se le pide que pare y la
    reserva se mantiene hasta que lo haga, de modo que nunca hay dos a la vez.
    """
    result: list[TaskOutcome] = []
    context: TaskContext | None = None
    ready = threading.Event()

    def work() -> None:
        nonlocal context
        try:
            with sessions() as session:
                context = TaskContext(session)
                ready.set()
                result.append(TaskOutcome(TaskStatus.OK, sanitize(definition.run(context))))
        except TaskCancelled:
            pass
        except SAFE_ERRORS as exc:
            result.append(TaskOutcome(TaskStatus.FAILED, sanitize(exc), classify_error(exc)))
        except Exception as exc:  # el detalle puede contener secretos: solo va al log, saneado
            logger.error("Error inesperado", exc_info=exc, extra={"task_id": definition.key})
            result.append(
                TaskOutcome(
                    TaskStatus.FAILED,
                    f"Error inesperado ({type(exc).__name__})",
                    classify_error(exc),
                )
            )
        finally:
            ready.set()
            _release(sessions, definition.key, lease)

    thread = threading.Thread(target=work, name=f"task-{definition.key}", daemon=True)
    thread.start()
    thread.join(definition.timeout.total_seconds())
    if thread.is_alive():
        if context is not None:
            context.cancelled.set()
        return TaskOutcome(
            TaskStatus.TIMEOUT,
            f"Superó el máximo de {definition.timeout.total_seconds():.0f} segundos",
        )
    return result[0] if result else TaskOutcome(TaskStatus.FAILED, "Terminó sin resultado")


def run_task(
    sessions: sessionmaker[Session],
    definition: TaskDefinition,
    now: datetime | None = None,
) -> TaskOutcome:
    """Ejecuta una tarea si no está pausada ni en marcha, y guarda el resultado."""
    now = now or datetime.now(UTC)
    started, lease = monotonic(), uuid4().hex
    with sessions() as session:
        ensure_states(session, {definition.key: definition})
        if _is_paused(session, definition):
            session.execute(
                update(TaskState)
                .where(TaskState.key == definition.key)
                .values(next_run_at=definition.next_after(now))
            )
            session.commit()
            return TaskOutcome(TaskStatus.SKIPPED, "Tarea pausada")
        if not _claim(session, definition, lease, now):
            return TaskOutcome(TaskStatus.SKIPPED, "La tarea ya se está ejecutando")
        session.execute(  # ejecuciones cortadas por un cierre inesperado
            update(TaskRun)
            .where(TaskRun.task_key == definition.key, TaskRun.status == TaskStatus.RUNNING.value)
            .values(status=TaskStatus.FAILED.value, message="Interrumpida", finished_at=now)
        )
        run = TaskRun(task_key=definition.key, started_at=now, status=TaskStatus.RUNNING.value)
        session.add(run)
        session.execute(
            update(TaskState)
            .where(TaskState.key == definition.key)
            .values(last_started_at=now, last_status=TaskStatus.RUNNING.value)
        )
        session.commit()
        run_id = run.id
    logger.info("Tarea iniciada", extra={"task_id": definition.key})
    outcome = _execute(sessions, definition, lease)
    duration = elapsed_ms(started)
    _record(sessions, definition, run_id, outcome, now + timedelta(milliseconds=duration))
    failed = outcome.status is not TaskStatus.OK
    logger.log(
        logging.WARNING if failed else logging.INFO,
        "Tarea terminada",
        extra={
            "task_id": definition.key,
            "duration_ms": duration,
            "result": outcome.status.value,
            "error": outcome.message if failed else None,
            "error_kind": outcome.error_kind.value if outcome.error_kind else None,
        },
    )
    return outcome


def _record(
    sessions: sessionmaker[Session],
    definition: TaskDefinition,
    run_id: int,
    outcome: TaskOutcome,
    finished: datetime,
) -> None:
    with sessions() as session:
        run = session.get(TaskRun, run_id)
        run.finished_at, run.status, run.message = finished, outcome.status.value, outcome.message
        run.error_kind = outcome.error_kind.value if outcome.error_kind else None
        state = session.get(TaskState, definition.key)
        state.last_finished_at = finished
        state.last_status, state.last_message = outcome.status.value, outcome.message
        regular = definition.next_after(finished)
        if outcome.status is TaskStatus.OK:
            state.consecutive_failures, state.next_run_at = 0, regular
        elif outcome.error_kind is ErrorKind.PERMISSION:
            # Insistir no arregla una credencial rechazada: se espera al horario normal.
            state.next_run_at = regular
        else:
            failures = state.consecutive_failures
            retry = finished + RETRY_DELAYS[failures] if failures < len(RETRY_DELAYS) else regular
            state.consecutive_failures = failures + 1 if failures < len(RETRY_DELAYS) else 0
            state.next_run_at = min(retry, regular)
        session.execute(
            delete(TaskRun).where(
                TaskRun.task_key == definition.key, TaskRun.started_at < finished - KEEP_RUNS
            )
        )
        session.commit()


def find_task(definitions: dict[str, TaskDefinition], key: str) -> TaskDefinition:
    if key not in definitions:
        raise NotFoundError(f"No existe la tarea {key!r}")
    return definitions[key]


def recent_runs(session: Session, limit: int = 20) -> list[TaskRun]:
    return list(session.scalars(select(TaskRun).order_by(TaskRun.id.desc()).limit(limit)))


def recent_errors(session: Session, limit: int = 20) -> list[TaskRun]:
    failed = (TaskStatus.FAILED.value, TaskStatus.TIMEOUT.value)
    return list(
        session.scalars(
            select(TaskRun)
            .where(TaskRun.status.in_(failed))
            .order_by(TaskRun.id.desc())
            .limit(limit)
        )
    )


def list_states(session: Session, definitions: dict[str, TaskDefinition]) -> list[TaskState]:
    """Situación de cada tarea, en el orden de sus definiciones."""
    ensure_states(session, definitions)
    states = {s.key: s for s in session.scalars(select(TaskState)).all()}
    return [states[key] for key in definitions]
