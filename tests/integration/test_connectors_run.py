from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.connectors import RunStatus, run_connector, run_connectors
from app.infrastructure.connectors.base import ConnectorError
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.models import MarketObservation, Source

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


class Failing(DemoConnector):
    def __init__(self, error: Exception) -> None:
        super().__init__(clock=lambda: NOW)
        self.error = error

    @property
    def info(self):
        return replace(super().info, key="failing", source_name="DEMO rota")

    def fetch(self, scope):
        raise self.error


class Unverified(DemoConnector):
    @property
    def info(self):
        return replace(super().info, permission_verified=False)


def _count(session: Session) -> int:
    return session.scalar(select(func.count(MarketObservation.id)))


def test_demo_run_is_marked_and_rate_limited(session: Session) -> None:
    connector = DemoConnector(clock=lambda: NOW)
    run = run_connector(session, connector, now=NOW)
    assert run.status is RunStatus.OK and run.report.imported == _count(session) > 0
    source = session.scalar(select(Source))
    assert (source.source_type, source.last_success_at) == ("demo", NOW)
    again = run_connector(session, connector, now=NOW + timedelta(days=29))
    assert again.status is RunStatus.SKIPPED and "frecuencia" in again.message
    assert _count(session) == run.report.imported


def test_failure_is_recorded_and_does_not_stop_others(session: Session) -> None:
    runs = run_connectors(
        session,
        [Failing(RuntimeError("clave-secreta")), DemoConnector(clock=lambda: NOW)],
        now=NOW,
    )
    assert [r.status for r in runs] == [RunStatus.FAILED, RunStatus.OK]
    assert "clave-secreta" not in runs[0].message
    broken = session.scalar(select(Source).where(Source.name == "DEMO rota"))
    assert broken.last_error_at == NOW and broken.last_success_at is None
    saved = _count(session)
    assert saved > 0
    run = run_connector(session, Failing(ConnectorError("sin red")), now=NOW)
    assert run.message == "sin red" and _count(session) == saved


def test_unverified_or_disabled_sources_do_not_run(session: Session) -> None:
    run = run_connector(session, Unverified(), now=NOW)
    assert run.status is RunStatus.SKIPPED and _count(session) == 0
    assert "CSV" in run.message
    assert session.scalar(select(Source)).enabled is False
    run = run_connector(session, DemoConnector(), now=NOW)
    assert (run.status, run.message) == (RunStatus.SKIPPED, "Fuente desactivada")
