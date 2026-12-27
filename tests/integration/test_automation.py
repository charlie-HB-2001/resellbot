"""Tareas, comandos de Telegram y modo simulación (documento 05, §9)."""

import json
import logging
import socket
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.application import (
    decisions,
    flags,
    inventory,
    opportunities,
    products,
    public_bot,
    task_runner,
)
from app.application.alerts import AlertOutcome, AlertPolicy, alert_opportunity
from app.application.bot import handle_command, parse_update
from app.application.capital import capital_status
from app.application.connectors import run_connector
from app.application.drops import create_drop, create_source
from app.application.errors import ConflictError
from app.application.fees import create_fee_schedule
from app.application.market_data import add_manual_observation
from app.application.notifications import NotificationError
from app.application.summary import estimated_stock_profit
from app.application.task_runner import TaskContext, TaskDefinition, run_task
from app.application.tasks import TaskServices, build_tasks, daily_summary_text
from app.config import Settings
from app.domain.capital import CapitalLimits
from app.domain.errors import ErrorKind
from app.domain.models import (
    Condition,
    HypotheticalDecision,
    ObservationType,
    OpportunityStatus,
    PurchaseStatus,
    ReleaseStatus,
    SaleStatus,
    SourceType,
    TaskStatus,
)
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.connectors.base import ConnectorError
from app.infrastructure.connectors.example_source import DemoConnector
from app.infrastructure.database.backup import list_daily_backups
from app.infrastructure.database.models import (
    MarketObservation,
    Notification,
    Opportunity,
    Source,
    TaskRun,
    TaskState,
    Variant,
)
from app.infrastructure.database.session import create_session_factory
from app.infrastructure.scheduler import TaskScheduler
from app.infrastructure.telegram.client import TelegramClient
from app.infrastructure.telegram.polling import poll_once
from app.worker import Worker, WorkerAlreadyRunning

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
BUY, SELL = AcquisitionCosts(10000), SellingCosts(1000, 500)
OK = TaskStatus.OK


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.fail = False

    def send(self, text: str, buttons=()) -> None:
        if self.fail:
            raise NotificationError("sin red")
        self.sent.append(text)


class RealSource(DemoConnector):
    """Conector con aspecto de fuente real, sin red."""

    error: Exception | None = None

    @property
    def info(self):
        return replace(
            super().info,
            key="real",
            source_name="Fuente real",
            source_type=SourceType.MARKETPLACE,
            min_interval=timedelta(hours=1),
        )

    def fetch(self, scope):
        if self.error:
            raise self.error
        return super().fetch(scope)


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


def _settings(**changes) -> Settings:
    values = dict(simulation_mode=False, telegram_bot_token="123:abc", telegram_chat_id="42")
    return Settings(**(values | changes))


def _tasks(notifier, now=NOW, connectors=None, **settings) -> dict[str, TaskDefinition]:
    services = TaskServices(_settings(**settings), notifier, connectors or {}, lambda: now)
    return build_tasks(services)


def _variant(session: Session) -> Variant:
    product = products.create_product(session, brand="Marca", name="Modelo")
    variant = products.create_variant(session, product.id, size="EU 42")
    session.commit()
    return variant


def _sold(session: Session, variant: Variant, days: float, price: int = 18000) -> None:
    add_manual_observation(
        session,
        variant_id=variant.id,
        source="Fuente",
        observed_at=NOW - timedelta(days=days),
        price_minor=price,
        observation_type=ObservationType.COMPLETED_SALE,
        condition=Condition.NEW,
    )
    session.commit()


def _opportunity(session: Session) -> Opportunity:
    variant = _variant(session)
    for days in range(1, 11):
        _sold(session, variant, days)
    found = opportunities.calculate_opportunity(session, variant.id, BUY, SELL, now=NOW)
    session.commit()
    return found


def _task(run, **changes) -> TaskDefinition:
    values = dict(key="prueba", title="Prueba", run=run, interval=timedelta(hours=1))
    return TaskDefinition(**(values | changes))


# --- Ejecución de tareas ---------------------------------------------------


def test_run_is_recorded_with_next_attempt(session: Session, sessions) -> None:
    assert run_task(sessions, _task(lambda ctx: "hecho"), NOW).message == "hecho"
    state, run = session.get(TaskState, "prueba"), session.scalar(select(TaskRun))
    assert (state.last_status, state.last_started_at) == ("ok", NOW)
    assert state.next_run_at == state.last_finished_at + timedelta(hours=1)
    assert state.lease_until is None
    assert (run.status, run.message, run.started_at) == ("ok", "hecho", NOW)
    assert run.finished_at is not None


def test_retries_are_limited(session: Session, sessions) -> None:
    def broken(ctx: TaskContext) -> str:
        raise ConnectorError("sin red")

    waits, now = [], NOW
    for _ in range(5):
        run_task(sessions, _task(broken), now)
        session.expire_all()
        state = session.get(TaskState, "prueba")
        waits.append(round((state.next_run_at - state.last_finished_at).total_seconds() / 60))
        now = state.next_run_at
    assert waits == [1, 5, 15, 60, 1]


def test_unexpected_error_hides_its_detail(session: Session, sessions) -> None:
    def broken(ctx: TaskContext) -> str:
        raise RuntimeError("clave-secreta")

    outcome = run_task(sessions, _task(broken), NOW)
    assert outcome.status is TaskStatus.FAILED and "clave-secreta" not in outcome.message
    assert "clave-secreta" not in session.scalar(select(TaskRun.message))


def test_timeout_cancels_and_blocks_until_the_thread_ends(session: Session, sessions) -> None:
    release, stopped = threading.Event(), threading.Event()

    def slow(ctx: TaskContext) -> str:
        release.wait(10)
        try:
            ctx.check()
        finally:
            stopped.set()
        return "no debería llegar"

    task = _task(slow, timeout=timedelta(milliseconds=100))
    assert run_task(sessions, task).status is TaskStatus.TIMEOUT
    # El hilo sigue vivo: la reserva impide una segunda ejecución simultánea.
    assert run_task(sessions, task).status is TaskStatus.SKIPPED
    release.set()
    assert stopped.wait(5)
    for _ in range(100):
        session.expire_all()
        if session.get(TaskState, "prueba").lease_until is None:
            break
        time.sleep(0.05)
    assert run_task(sessions, _task(lambda ctx: "hecho")).status is OK
    assert session.scalar(select(func.count(TaskRun.id))) == 2


def test_simultaneous_runs_execute_once(sessions) -> None:
    started, release, count = threading.Event(), threading.Event(), []

    def work(ctx: TaskContext) -> str:
        count.append(1)
        started.set()
        release.wait(10)
        return "hecho"

    first = threading.Thread(target=run_task, args=(sessions, _task(work)))
    first.start()
    assert started.wait(5)
    assert run_task(sessions, _task(work)).status is TaskStatus.SKIPPED
    release.set()
    first.join(5)
    assert len(count) == 1


def test_daily_task_follows_local_time_across_dst() -> None:
    task = _task(
        lambda ctx: "",
        interval=None,
        daily_at=clock_time(9),
        timezone=ZoneInfo("Europe/Madrid"),
    )
    assert task.next_after(datetime(2026, 3, 28, 7, tzinfo=UTC)).hour == 8
    assert task.next_after(datetime(2026, 3, 28, 8, tzinfo=UTC)) == datetime(
        2026, 3, 29, 7, tzinfo=UTC
    )


def test_pause_stops_the_non_critical_tasks(
    session: Session, sessions, notifier, db_url: str
) -> None:
    opportunity = _opportunity(session)
    tasks = _tasks(notifier, database_url=db_url)
    flags.set_paused(session, True)
    session.commit()
    outcomes = {key: run_task(sessions, task).status for key, task in tasks.items()}
    assert outcomes.pop("stale_orders") is outcomes.pop("backup") is OK
    assert set(outcomes.values()) == {TaskStatus.SKIPPED}
    assert notifier.sent == [] and opportunity.alerted_at is None
    flags.set_paused(session, False)
    session.commit()
    task_runner.set_task_paused(session, "stale_orders", True)
    assert run_task(sessions, tasks["stale_orders"]).status is TaskStatus.SKIPPED
    assert run_task(sessions, tasks["send_alerts"]).status is OK


# --- Tareas ----------------------------------------------------------------


def test_daily_backup_keeps_the_newest_and_leaves_out_unarchivable_prices(
    session: Session, sessions, db_url: str, tmp_path: Path
) -> None:
    day = timedelta(days=1)
    variant = _variant(session)
    _sold(session, variant, 1)
    kept = session.scalars(select(MarketObservation)).one()
    other = create_source(session, name="No archivable", source_type=SourceType.MARKETPLACE)
    _sold(session, variant, 2, price=77777)
    query = select(MarketObservation).where(MarketObservation.price_minor == 77777)
    session.scalars(query).one().source_id = other.id
    session.commit()
    info = replace(DemoConnector().info, source_name="No archivable", max_retention=day)
    by_hand = tmp_path / "backups" / "test-20200101T000000Z.db"
    by_hand.parent.mkdir()
    by_hand.touch()
    for days in range(4):
        tasks = _tasks(
            None,
            now=NOW + days * day,
            connectors={"x": SimpleNamespace(info=info)},
            database_url=db_url,
            backup_keep=2,
        )
        outcome = run_task(sessions, tasks["backup"])
        assert outcome.status is OK, outcome.message
    copies = list_daily_backups(tmp_path / "test.db")
    names = [f"test-{NOW + days * day:%Y%m%dT%H%M%SZ}.db" for days in (3, 2)]
    assert [c.name for c in copies] == names
    assert by_hand.exists()  # las copias que no hizo la tarea no se borran
    copy = sqlite3.connect(copies[0])
    assert copy.execute("SELECT id FROM market_observations").fetchall() == [(kept.id,)]
    copy.close()
    assert session.scalar(select(func.count()).select_from(MarketObservation)) == 2


def test_each_backup_also_goes_to_the_chosen_folder(
    session: Session, sessions, db_url: str, tmp_path: Path
) -> None:
    folder = tmp_path / "OneDrive"

    def back_up(days: int) -> str:
        now = NOW + timedelta(days=days)
        tasks = _tasks(None, now=now, database_url=db_url, backup_keep=2, backup_folder=str(folder))
        outcome = run_task(sessions, tasks["backup"])
        assert outcome.status is OK
        return outcome.message

    assert "Solo aquí: No existe la carpeta" in back_up(0)
    folder.mkdir()
    others = {"notas.db", "otra-20200101T000000Z.db", "test-copia.db"}
    for name in others:
        (folder / name).touch()
    for days in (1, 2, 3):
        assert "Solo aquí" not in back_up(days)
    here = {p.name for p in list_daily_backups(tmp_path / "test.db")}
    assert {p.name for p in folder.iterdir()} == here | others and len(here) == 2


def test_failed_backup_is_reported(sessions, tmp_path: Path) -> None:
    missing = f"sqlite:///{tmp_path / 'no-existe.db'}"
    outcome = run_task(sessions, _tasks(None, database_url=missing)["backup"])
    assert outcome.status is TaskStatus.FAILED and outcome.error_kind is ErrorKind.PERSISTENCE


def test_repeated_tasks_do_not_repeat_alerts(session: Session, sessions, notifier) -> None:
    opportunity = _opportunity(session)
    source = create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    ids = dict(product_id=opportunity.variant.product_id, source_id=source.id)
    for status, hours in (
        (ReleaseStatus.CONFIRMED, 5),
        (ReleaseStatus.RUMOR, 6),
        (ReleaseStatus.CONFIRMED, 48),
    ):
        create_drop(session, release_status=status, release_at=NOW + timedelta(hours=hours), **ids)
    inventory.create_purchase(
        session,
        variant_id=opportunity.variant_id,
        quantity=1,
        unit_purchase_price_minor=100,
        status=PurchaseStatus.ORDERED,
        purchase_at=NOW - timedelta(days=11),
        simulation=False,
    )
    session.commit()
    tasks = _tasks(notifier)
    for _ in range(3):
        for key in ("check_drops", "send_alerts", "stale_orders", "daily_summary"):
            assert run_task(sessions, tasks[key]).status is OK
    starts = [text.split(":")[0].split("\n")[0] for text in notifier.sent]
    assert starts == [
        "Lanzamiento próximo",
        "Revisar",
        "Pedido sin novedades desde hace 11 días",
        "Resumen del 01/12/2026",
    ]
    summary = notifier.sent[-1]
    assert "Beneficio realizado" in summary and "estimado del stock, no realizado" in summary


def test_concurrent_senders_alert_once(session: Session, sessions, notifier) -> None:
    _opportunity(session)
    tasks = _tasks(notifier)
    services = [tasks["send_alerts"].run] * 4

    def send(run) -> None:
        with sessions() as own:
            run(TaskContext(own))

    threads = [threading.Thread(target=send, args=(run,)) for run in services]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(notifier.sent) == 1
    assert session.scalar(select(func.count(Notification.id))) == 1


def test_alert_sent_by_another_process_after_loading_it(
    session: Session, sessions, notifier
) -> None:
    loaded = _opportunity(session)
    policy = AlertPolicy(min_score=0, max_per_hour=10, simulation=False)
    assert loaded.alerted_at is None
    with sessions() as own:
        own.get(Opportunity, loaded.id).alerted_at = NOW
        own.commit()
    assert alert_opportunity(session, loaded, notifier, policy, NOW) is AlertOutcome.COOLDOWN
    assert notifier.sent == []


def test_failed_notification_is_retried_later(session: Session, sessions, notifier) -> None:
    _opportunity(session)
    tasks, notifier.fail = _tasks(notifier), True
    assert run_task(sessions, tasks["send_alerts"]).status is TaskStatus.FAILED
    notifier.fail = False
    assert run_task(sessions, tasks["send_alerts"]).status is OK
    assert len(notifier.sent) == 1


def test_recalculation_only_saves_real_changes(session: Session, sessions, notifier) -> None:
    first = _opportunity(session)
    tasks = _tasks(notifier)
    assert "0 con cambios" in run_task(sessions, tasks["recalculate"]).message
    assert session.scalar(select(func.count(Opportunity.id))) == 1
    for extra in range(12):
        _sold(session, first.variant, 0.5, price=20000 + extra)
    assert "1 con cambios" in run_task(sessions, tasks["recalculate"]).message
    session.expire_all()
    (current,) = opportunities.list_opportunities(session)
    assert first.status == "expired" and current.id != first.id
    assert current.estimated_acquisition_cost_minor == 10000
    assert "0 con cambios" in run_task(sessions, tasks["recalculate"]).message


def test_what_the_engine_discarded_comes_back_when_prices_rise(
    session: Session, sessions, notifier
) -> None:
    variant = _opportunity(session).variant
    costly = opportunities.calculate_opportunity(
        session, variant.id, AcquisitionCosts(19000), SellingCosts(1000, 700), now=NOW
    )
    session.commit()
    assert (costly.recommendation, costly.status) == ("discard", "dismissed")
    tasks = _tasks(notifier)
    count = select(func.count(Opportunity.id))
    before = session.scalar(count)
    # Un cambio que no lo salva no llena el historial de descartes.
    for extra in range(12):
        _sold(session, variant, 0.5, price=20500 + extra)
    assert "1 oportunidades revisadas, 0" in run_task(sessions, tasks["recalculate"]).message
    assert session.scalar(count) == before
    for extra in range(40):
        _sold(session, variant, 0.4, price=32000 + extra)
    assert "1 con cambios" in run_task(sessions, tasks["recalculate"]).message
    session.expire_all()
    (current,) = opportunities.list_opportunities(session)
    assert current.id > costly.id and current.recommendation != "discard"


def test_what_the_user_discarded_stays_discarded(session: Session, sessions, notifier) -> None:
    opportunity = _opportunity(session)
    opportunities.set_opportunity_status(session, opportunity.id, OpportunityStatus.DISMISSED)
    session.commit()
    for extra in range(12):
        _sold(session, opportunity.variant, 0.5, price=32000 + extra)
    message = run_task(sessions, _tasks(notifier)["recalculate"]).message
    assert message.startswith("0 oportunidades revisadas")
    assert opportunities.list_opportunities(session) == []


def test_connectors_respect_frequency_and_never_repeat_events(
    session: Session, sessions, notifier
) -> None:
    def refresh(now: datetime, **settings):
        connectors = {"real": RealSource(clock=lambda: NOW), "demo": DemoConnector()}
        tasks = _tasks(notifier, now, connectors, **settings)
        return run_task(sessions, tasks["refresh_observations"], now)

    def count() -> int:
        return session.scalar(select(func.count(MarketObservation.id)))

    assert refresh(NOW).status is OK
    saved = count()
    assert saved > 0
    # Los datos ficticios no se cargan solos.
    assert session.scalars(select(Source.source_type)).all() == ["marketplace"]
    assert "Límite de frecuencia" in refresh(NOW + timedelta(minutes=59)).message
    # Se puede consultar menos, pero nunca más de lo que permite la fuente.
    later, faster, slower = NOW + timedelta(minutes=70), {"real": 5}, {"real": 120}
    assert "Límite" in refresh(later, connector_intervals_minutes=slower).message
    assert "0 observaciones" in refresh(later, connector_intervals_minutes=faster).message
    soon = later + timedelta(minutes=10)
    assert "Límite" in refresh(soon, connector_intervals_minutes=faster).message
    assert count() == saved


def test_failed_query_also_counts_for_the_limit(session: Session) -> None:
    connector = RealSource(clock=lambda: NOW)
    connector.error = ConnectorError("HTTP 503")
    assert run_connector(session, connector, now=NOW).status == "failed"
    connector.error = None
    assert run_connector(session, connector, now=NOW + timedelta(minutes=5)).status == "skipped"
    assert run_connector(session, connector, now=NOW + timedelta(hours=1)).status == "ok"


def test_unknown_task_or_connector_in_settings_is_an_error(notifier) -> None:
    with pytest.raises(ValueError, match="nada"):
        _tasks(notifier, task_intervals_minutes={"nada": 5})
    with pytest.raises(ValueError, match="nada"):
        _tasks(notifier, connector_intervals_minutes={"nada": 5})
    tasks = _tasks(notifier, task_intervals_minutes={"send_alerts": 5})
    assert tasks["send_alerts"].interval == timedelta(minutes=5)


# --- Comandos --------------------------------------------------------------


def _update(text: str, chat: int = 42, user: int = 42, kind: str = "private", number: int = 1):
    message = {"chat": {"id": chat, "type": kind}, "from": {"id": user}, "text": text}
    return {"update_id": number, "message": message}


def _ask(session: Session, text: str, settings: Settings | None = None, **who) -> str | None:
    return handle_command(session, settings or _settings(), parse_update(_update(text, **who)), NOW)


@pytest.mark.parametrize(
    "who",
    [
        {"chat": 7, "user": 7},
        {"chat": 7, "user": 42, "kind": "group"},
        {"chat": 42, "user": 7, "kind": "group"},
    ],
)
def test_unknown_users_get_nothing(session: Session, who: dict) -> None:
    _opportunity(session)
    for text in ("/start", "/capital", "/opportunities", "/pause"):
        assert _ask(session, text, **who) is None
    assert not flags.is_paused(session)


def test_open_calculator_answers_strangers_and_shows_nothing_else(session: Session) -> None:
    _opportunity(session)
    settings = _settings(telegram_public_calculator=True)
    stranger = {"chat": 7, "user": 7}
    assert "quedan 48,60 €" in _ask(session, "120 180 6", settings, **stranger)
    commands = ("/start", "/help", "/capital", "/inventory", "/opportunities", "/profit", "/pause")
    for text in (*commands, "DEMO-001", "Marca", "DD1391-100 120€"):
        assert _ask(session, text, settings, **stranger) == public_bot.HELP
    assert not flags.is_paused(session)
    group = {"chat": 7, "user": 7, "kind": "group"}
    assert _ask(session, "120 180", settings, **group) is None
    # El dueño conserva sus comandos y también puede hacer cuentas.
    assert "comprometido" in _ask(session, "/capital", settings)
    assert "Vinted: quedan" in _ask(session, "120 180", settings)


def test_strangers_are_limited_and_the_owner_is_not(
    sessions, caplog: pytest.LogCaptureFixture
) -> None:
    sent: list[str] = []
    updates = [_update("120 180", chat=7, user=7, number=n) for n in range(1, 21)]
    updates.append(_update("/capital", number=21))

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/sendMessage"):
            sent.append(body["chat_id"])
        return httpx.Response(200, json={"ok": True, "result": updates})

    client = TelegramClient("123:abc", httpx.MockTransport(handler))
    with caplog.at_level(logging.INFO, logger="app"):
        poll_once(client, sessions, _settings(telegram_public_calculator=True))
    assert sent == ["7"] * 6 + ["42"]
    assert "120 180" not in caplog.text


def test_nobody_is_authorized_by_default(session: Session) -> None:
    settings = Settings()
    assert _ask(session, "/capital", settings) is None


def test_commands(session: Session) -> None:
    opportunity = _opportunity(session)
    source = create_source(session, name="Tienda", source_type=SourceType.OFFICIAL)
    create_drop(
        session,
        product_id=opportunity.variant.product_id,
        source_id=source.id,
        release_at=NOW + timedelta(days=3),
    )
    purchase = inventory.create_purchase(
        session,
        variant_id=opportunity.variant_id,
        quantity=2,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.RECEIVED,
        simulation=False,
    )
    inventory.create_sale(
        session,
        inventory_lot_id=purchase.lots[0].id,
        quantity=1,
        gross_sale_minor=15000,
        status=SaleStatus.COMPLETED,
        sold_at=NOW - timedelta(days=2),
        settled_at=NOW - timedelta(days=1),
        simulation=False,
    )
    session.commit()
    settings = _settings(capital=CapitalLimits(total_budget_minor=50000, reserve_minor=5000))
    replies = {
        name: _ask(session, f"/{name}", settings)
        for name in ("start", "help", "opportunities", "drops", "inventory", "capital", "profit")
    }
    assert "no compro ni vendo" in replies["start"] and "/resume" in replies["help"]
    assert "51,60 €" in replies["opportunities"] and "no garantía" in replies["opportunities"]
    assert "rumor" in replies["drops"] and "04/12/2026" in replies["drops"]
    assert "1 unidades" in replies["inventory"]
    assert "comprometido: 100,00 €" in replies["capital"]
    assert "disponible: 350,00 €" in replies["capital"]
    realized, estimated = replies["profit"].split("ESTIMADO")
    assert "50,00 €" in realized and "51,60 €" in estimated
    assert "51.60" not in realized
    assert "No conozco" in _ask(session, "/comprar")
    assert "/help" in _ask(session, "hola")


def test_inventory_and_months_commands(session: Session) -> None:
    assert "Todavía no hay" in _ask(session, "/months")
    variant_id = _opportunity(session).variant_id
    purchase = inventory.create_purchase(
        session,
        variant_id=variant_id,
        quantity=2,
        unit_purchase_price_minor=9000,
        status=PurchaseStatus.RECEIVED,
        purchase_at=NOW - timedelta(days=40),
        simulation=False,
    )
    for settled_at in (NOW - timedelta(days=35), None):
        inventory.create_sale(
            session,
            inventory_lot_id=purchase.lots[0].id,
            quantity=1,
            gross_sale_minor=15000,
            status=SaleStatus.COMPLETED if settled_at else SaleStatus.LISTED,
            settled_at=settled_at,
            simulation=False,
        )
    session.commit()
    assert "Mínimo" not in _ask(session, "/inventory")
    for name, points in (("Caro", 2000), ("Barato", 1000)):
        create_fee_schedule(session, marketplace=name, region="ES", fee_basis_points=points)
    reply = _ask(session, "/inventory")
    assert "40 días" in reply and "en Barato" in reply and "no incluye el envío" in reply
    months = _ask(session, "/months")
    assert "60,00 € (1 uds., ingresos 150,00 €)" in months


def test_demo_opportunities_do_not_count_in_real_mode(session: Session) -> None:
    _opportunity(session).uses_demo_data = True
    session.commit()
    assert "No hay oportunidades" in _ask(session, "/opportunities")
    assert "FICTICIOS" in _ask(session, "/opportunities", _settings(simulation_mode=True))
    for simulation, count in ((False, 0), (True, 1)):
        settings = _settings(simulation_mode=simulation)
        assert f"abiertas: {count}" in daily_summary_text(session, settings, NOW)


def test_pause_and_resume(session: Session) -> None:
    assert "pausa" in _ask(session, "/pause@mi_bot")
    assert flags.is_paused(session)
    assert "reanudadas" in _ask(session, "/RESUME")
    assert not flags.is_paused(session)


def test_simulation_replies_are_labelled(session: Session) -> None:
    for command in ("/capital", "/profit", "/help"):
        reply = _ask(session, command, _settings(simulation_mode=True))
        assert reply.startswith("[SIMULACIÓN]")


def test_polling_never_repeats_a_command(session: Session, sessions) -> None:
    requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        method, body = request.url.path.rsplit("/", 1)[1], json.loads(request.content)
        requests.append((method, body))
        updates = [
            _update("/pause", number=10),
            _update("/capital", chat=7, user=7, number=11),
            {"update_id": 12, "edited_message": {}},
        ]
        pending = [u for u in updates if u["update_id"] >= body.get("offset", 0)]
        return httpx.Response(200, json={"ok": True, "result": pending})

    client = TelegramClient("123:abc", httpx.MockTransport(handler))
    assert poll_once(client, sessions, _settings()) == 3
    assert poll_once(client, sessions, _settings()) == 0
    sent = [body for method, body in requests if method == "sendMessage"]
    assert [body["chat_id"] for body in sent] == ["42"]
    assert flags.is_paused(session)


# --- Simulación ------------------------------------------------------------


def test_simulation_performs_no_external_action(
    session: Session, sessions, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("La simulación intentó conectarse a la red")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    opportunity = _opportunity(session)
    purchase = inventory.create_purchase(
        session,
        variant_id=opportunity.variant_id,
        quantity=1,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.ORDERED,
        simulation=True,
    )
    inventory.change_purchase_status(session, purchase.id, PurchaseStatus.RECEIVED, simulation=True)
    sale = inventory.create_sale(
        session,
        inventory_lot_id=purchase.lots[0].id,
        quantity=1,
        gross_sale_minor=15000,
        simulation=True,
    )
    decisions.record_decision(session, opportunity.id, HypotheticalDecision.BUY, simulation=True)
    session.commit()
    for task in _tasks(None, simulation_mode=True, database_url=db_url).values():
        assert run_task(sessions, task).status is OK
    assert purchase.is_simulated and sale.inventory_lot.purchase.is_simulated
    assert inventory.list_purchases(session, simulation=False) == []
    assert capital_status(session, CapitalLimits(), simulation=False).committed_minor == 0


def test_hypothetical_decisions_are_measured(session: Session) -> None:
    opportunity = _opportunity(session)
    with pytest.raises(ConflictError, match="simulación"):
        decisions.record_decision(
            session, opportunity.id, HypotheticalDecision.BUY, simulation=False
        )
    buy = dict(decision=HypotheticalDecision.BUY, simulation=True, now=NOW)
    record = decisions.record_decision(session, opportunity.id, **buy)
    assert decisions.record_decision(session, opportunity.id, **buy) is record
    with pytest.raises(ConflictError, match="Ya anotaste"):
        decisions.record_decision(
            session, opportunity.id, HypotheticalDecision.SKIP, simulation=True
        )
    session.add(
        MarketObservation(
            variant_id=opportunity.variant_id,
            source_id=session.scalar(select(Source.id)),
            observed_at=NOW + timedelta(days=5),
            price_minor=9000,
            currency="EUR",
            observation_type="completed_sale",
            condition="new",
        )
    )
    session.commit()
    (early,) = decisions.evaluate_decisions(session, NOW + timedelta(days=10))
    assert early.was_right is None and early.later_sales == 1
    results = decisions.evaluate_decisions(session, NOW + timedelta(days=30))
    assert results[0].actual_profit_minor == 9000 - 900 - 500 - 270 - 10000
    assert decisions.hit_rate(results) == (0, 1)


def test_estimated_profit_uses_real_cost_and_skips_unknown(session: Session) -> None:
    opportunity = _opportunity(session)
    other = products.create_variant(session, opportunity.variant.product_id, size="EU 43")
    for variant_id in (opportunity.variant_id, other.id):
        inventory.create_purchase(
            session,
            variant_id=variant_id,
            quantity=1,
            unit_purchase_price_minor=12000,
            status=PurchaseStatus.RECEIVED,
            simulation=False,
        )
    estimated = estimated_stock_profit(session, simulation=False)
    assert (estimated.profit_minor, estimated.units) == (3160, 1)
    assert estimated.units_without_estimate == 1


# --- Proceso ---------------------------------------------------------------


def _wait(condition) -> bool:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_scheduler_runs_and_reschedules_each_task_once(
    session: Session, sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.infrastructure.scheduler.STARTUP_DELAY", timedelta(0))
    count = []
    task = _task(lambda ctx: count.append(1) or "hecho")
    scheduler = TaskScheduler(sessions, {"prueba": task})
    scheduler.start()
    try:
        assert _wait(lambda: count and scheduler.job_ids() == {"prueba"})
        time.sleep(0.3)
        assert len(count) == 1
    finally:
        scheduler.stop()
    assert session.get(TaskState, "prueba").next_run_at > datetime.now(UTC)


def test_worker_starts_without_token_and_only_once(session: Session, sessions) -> None:
    settings = Settings()
    worker = Worker(settings, sessions)
    thread = threading.Thread(target=worker.run)
    thread.start()
    try:
        assert _wait(lambda: flags.active_worker(session) is not None)
        with pytest.raises(WorkerAlreadyRunning):
            Worker(settings, sessions).run()
        assert flags.active_worker(session) is not None
    finally:
        worker.stop_event.set()
        thread.join(15)
    assert not thread.is_alive()
    session.expire_all()
    assert flags.active_worker(session) is None


def test_price_sources_get_more_time_than_the_rest(notifier) -> None:
    tasks = _tasks(notifier)
    assert tasks.pop("refresh_observations").timeout == timedelta(minutes=10)
    assert {task.timeout for task in tasks.values()} == {timedelta(minutes=2)}
