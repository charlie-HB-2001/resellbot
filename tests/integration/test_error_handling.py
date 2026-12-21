"""Clasificación de errores, suspensión de fuentes y bloqueo de Telegram (documento 06, §4)."""

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.application import flags
from app.application.connectors import RunStatus, resume_source, run_connector
from app.application.errors import ConflictError, classify_error
from app.application.notifications import DeliveryOutcome, notify
from app.application.task_runner import TaskDefinition, TaskFailed, run_task
from app.domain.errors import ERROR_LABELS, ErrorKind
from app.domain.models import SourceType, TaskStatus
from app.infrastructure.connectors.base import (
    ConnectorError,
    PermissionDeniedError,
    RateLimitError,
)
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.models import Notification, Source, TaskRun, TaskState
from app.infrastructure.database.session import create_session_factory
from app.infrastructure.telegram import polling
from app.infrastructure.telegram.client import TelegramClient, TelegramNotifier

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)


class RealSource(DemoConnector):
    """Conector con aspecto de fuente real, sin red."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__(clock=lambda: NOW)
        self.error, self.calls = error, 0

    @property
    def info(self):
        return replace(
            super().info,
            key="real",
            source_name="Fuente real",
            source_type=SourceType.MARKETPLACE,
            min_interval=HOUR,
        )

    def fetch(self, scope):
        self.calls += 1
        if self.error:
            raise self.error
        return super().fetch(scope)


def _source(session: Session) -> Source:
    return session.scalar(select(Source).execution_options(populate_existing=True))


def test_every_kind_has_a_label_and_unknown_errors_are_not_guessed() -> None:
    assert set(ERROR_LABELS) == set(ErrorKind)
    assert classify_error(PermissionDeniedError("x")) is ErrorKind.PERMISSION
    assert classify_error(OperationalError("x", {}, Exception())) is ErrorKind.PERSISTENCE
    assert classify_error(TimeoutError()) is ErrorKind.CONNECTION
    assert classify_error(KeyError("x")) is ErrorKind.UNEXPECTED


def test_repeated_failures_suspend_the_source_temporarily(session: Session) -> None:
    connector = RealSource(ConnectorError("HTTP 503"))
    for hours in range(3):
        run = run_connector(session, connector, now=NOW + hours * HOUR)
        assert (run.status, run.error_kind) == (RunStatus.FAILED, ErrorKind.CONNECTION)
    source = _source(session)
    suspended_until = NOW + 2 * HOUR + timedelta(hours=24)
    assert (source.consecutive_failures, source.suspended_until) == (3, suspended_until)

    skipped = run_connector(session, connector, now=NOW + 10 * HOUR)
    assert skipped.status is RunStatus.SKIPPED and connector.calls == 3
    assert "suspendida hasta" in skipped.message and "HTTP 503" in skipped.message

    # Al vencer se prueba una sola vez: si falla, vuelve a descansar.
    assert run_connector(session, connector, now=suspended_until).status is RunStatus.FAILED
    assert _source(session).suspended_until == suspended_until + timedelta(hours=24)
    connector.error = None
    ok = run_connector(session, connector, now=suspended_until + timedelta(hours=24))
    source = _source(session)
    assert ok.status is RunStatus.OK
    assert (source.consecutive_failures, source.suspended_at) == (0, None)


def test_permission_errors_are_never_retried_alone(session: Session) -> None:
    connector = RealSource(PermissionDeniedError("HTTP 403"))
    assert run_connector(session, connector, now=NOW).error_kind is ErrorKind.PERMISSION
    later = run_connector(session, connector, now=NOW + timedelta(days=365))
    assert later.status is RunStatus.SKIPPED and connector.calls == 1
    assert "hasta que la reactives" in later.message and "HTTP 403" in later.message

    connector.error = None
    resume_source(session, _source(session).id)
    session.commit()
    assert run_connector(session, connector, now=NOW + timedelta(days=366)).status is RunStatus.OK
    with pytest.raises(ConflictError):
        resume_source(session, _source(session).id)


def test_rate_limit_waits_what_the_source_asks(session: Session) -> None:
    connector = RealSource(RateLimitError("HTTP 429", retry_after=timedelta(hours=5)))
    run_connector(session, connector, now=NOW)
    source = _source(session)
    assert (source.suspended_until, source.consecutive_failures) == (NOW + 5 * HOUR, 0)
    assert run_connector(session, connector, now=NOW + 4 * HOUR).status is RunStatus.SKIPPED
    assert connector.calls == 1


def test_own_database_failure_does_not_blame_the_source(session: Session) -> None:
    connector = RealSource(OperationalError("SELECT secreto", {}, Exception("bloqueada")))
    for hours in range(4):
        run = run_connector(session, connector, now=NOW + hours * HOUR)
        assert run.error_kind is ErrorKind.PERSISTENCE and "secreto" not in run.message
    assert _source(session).suspended_at is None


def test_task_with_permission_error_waits_for_its_schedule(session: Session, engine) -> None:
    def fail(_ctx) -> str:
        raise TaskFailed("rechazado", kind=ErrorKind.PERMISSION)

    task = TaskDefinition(key="prueba", title="Prueba", run=fail, interval=6 * HOUR)
    outcome = run_task(create_session_factory(engine), task, NOW)
    assert outcome.status is TaskStatus.FAILED
    assert session.scalar(select(TaskRun)).error_kind == "permission"
    assert session.get(TaskState, "prueba").next_run_at >= NOW + 6 * HOUR


class FakeTelegram:
    """Bot API simulada: cuenta las llamadas y responde con ``status``."""

    def __init__(self, status: int) -> None:
        self.status, self.calls = status, 0
        self.called = threading.Event()

    def __call__(self, _request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.called.set()
        return httpx.Response(self.status, json={"ok": self.status == 200, "result": []})


def _notify(session: Session, notifier, key: str = "aviso", now: datetime = NOW):
    return notify(
        session, notifier, key=key, text="Hola", max_per_hour=10, simulation=False, now=now
    )


@pytest.mark.parametrize("status", [401, 403, 404])
def test_rejected_credential_stops_telegram_without_losing_the_message(
    session: Session, status: int
) -> None:
    api = FakeTelegram(status)
    notifier = TelegramNotifier("123:abc", "42", httpx.MockTransport(api))
    assert _notify(session, notifier) is DeliveryOutcome.BLOCKED
    for number in range(10):
        assert _notify(session, notifier, f"otro {number}") is DeliveryOutcome.BLOCKED
    assert api.calls == 1 and str(status) in flags.telegram_block(session)
    assert session.scalar(select(Notification)).attempts == 0

    api.status = 200
    flags.unblock_telegram(session)
    session.commit()
    assert _notify(session, notifier) is DeliveryOutcome.SENT


def test_temporary_telegram_errors_do_not_block(session: Session) -> None:
    for status in (429, 500):
        notifier = TelegramNotifier("123:abc", "42", httpx.MockTransport(FakeTelegram(status)))
        assert _notify(session, notifier, str(status)) is DeliveryOutcome.FAILED
    assert flags.telegram_block(session) is None


def test_polling_stops_calling_until_reactivated(
    session: Session, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import Settings

    monkeypatch.setattr(polling, "BLOCKED_WAIT_SECONDS", 0.02)
    api, stop = FakeTelegram(401), threading.Event()
    client = TelegramClient("123:abc", httpx.MockTransport(api))
    sessions = create_session_factory(engine)
    thread = threading.Thread(
        target=polling.poll_forever, args=(client, sessions, Settings(), stop), daemon=True
    )
    thread.start()
    try:
        assert api.called.wait(5)
        stop.wait(0.3)
        assert api.calls == 1
        api.called.clear()
        flags.unblock_telegram(session)
        session.commit()
        assert api.called.wait(5)
    finally:
        stop.set()
        thread.join(5)
    assert not thread.is_alive()


def test_api_hides_database_errors_and_resumes_sources(
    db_url: str, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    from app.main import create_app

    run_connector(session, RealSource(PermissionDeniedError("HTTP 403")), now=NOW)
    flags.block_telegram(session, "Telegram rechazó el mensaje (HTTP 401)")
    session.commit()
    with TestClient(create_app()) as client:
        (source,) = client.get("/sources").json()
        assert (source["last_error_kind"], source["suspended_until"]) == ("permission", None)
        resumed = client.post(f"/sources/{source['id']}/resume")
        assert resumed.status_code == 200 and resumed.json()["suspended_at"] is None
        assert client.post(f"/sources/{source['id']}/resume").status_code == 409
        assert "401" in client.get("/system").json()["telegram_blocked"]
        client.post("/system/telegram/resume")
        assert client.get("/system").json()["telegram_blocked"] is None

        def broken(*_args, **_kwargs):
            raise OperationalError("INSERT secreto", {}, Exception("disco lleno"))

        monkeypatch.setattr("app.application.drops.list_sources", broken)
        response = client.get("/sources")
        assert response.status_code == 503 and "secreto" not in response.text
