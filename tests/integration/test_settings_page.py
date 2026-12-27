"""«Ajustes»: guardar claves y ajustes, probar conexiones y no poder hacerlo desde fuera."""

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.application import flags
from app.application.connectors import check_connector
from app.application.settings_editor import save_settings
from app.application.telegram_setup import find_private_chat
from app.application.usage import queries_this_month
from app.config import get_settings
from app.dashboard import access
from app.dashboard.views import settings_page
from app.domain.models import SourceType
from app.domain.sources import PACKET_STOCKX
from app.infrastructure.connectors.base import ConnectorError, RateLimitError
from app.infrastructure.connectors.goat import GoatConnector
from app.infrastructure.connectors.packet import PacketConnector, estimated_credits
from app.infrastructure.connectors.stockx import StockXAuth
from app.infrastructure.database.models import Product, Source
from app.infrastructure.database.session import create_session_factory
from app.infrastructure.updates import UpdateWatch
from app.worker import Worker

SCRIPT = Path(__file__).resolve().parents[2] / "app" / "dashboard" / "streamlit_app.py"
NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


@pytest.fixture
def panel(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    monkeypatch.setenv("DATABASE_URL", db_url)
    found = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    pages = found._registered_pages.items()
    found._page_hash = next(key for key, info in pages if info["page_name"] == "Ajustes")
    return found.run()


def _field(panel: AppTest, name: str):
    return next(w for w in panel.text_input if w.key.startswith(f"{name}_"))


def _press(panel: AppTest, key: str) -> None:
    panel.button(key=key).click().run()
    assert not panel.exception


def _submit(panel: AppTest, form: str) -> None:
    next(b for b in panel.button if b.form_id == form).click().run()
    assert not panel.exception


def test_save_a_key_without_showing_it_again(panel: AppTest) -> None:
    _field(panel, "PACKET_API_KEY").input("clave-secreta")
    next(c for c in panel.checkbox if "Packet" in c.label).check()
    _submit(panel, "form_packet_stockx")
    assert panel.success[0].value == "Packet: guardado."
    assert get_settings().packet_api_key.get_secret_value() == "clave-secreta"
    assert get_settings().packet_terms_accepted
    field = _field(panel, "PACKET_API_KEY")
    assert field.value == "" and "Guardada" in field.placeholder
    # Guardar otra vez sin escribir nada conserva la clave.
    _submit(panel, "form_packet_stockx")
    assert get_settings().packet_api_key.get_secret_value() == "clave-secreta"
    _press(panel, "remove_Packet")
    assert get_settings().packet_api_key is None
    assert not get_settings().packet_terms_accepted


def test_incomplete_service_explains_what_is_missing(panel: AppTest) -> None:
    _field(panel, "STOCKX_API_KEY").input("clave")
    _submit(panel, "form_stockx")
    assert "falta STOCKX_CLIENT_ID" in panel.error[0].value
    assert not Path(".env").exists()


def test_real_mode_needs_confirmation(panel: AppTest) -> None:
    assert panel.button(key="switch_simulation").disabled
    next(c for c in panel.checkbox if "de verdad" in c.label).check().run()
    _press(panel, "switch_simulation")
    assert not get_settings().simulation_mode
    assert not panel.sidebar.warning
    _press(panel, "switch_simulation")
    assert get_settings().simulation_mode


def test_budget_and_alerts(panel: AppTest) -> None:
    panel.text_input(key="set_total").input("1.200,50")
    panel.text_input(key="set_each").input("150")
    _submit(panel, "budget")
    limits = get_settings().capital
    assert (limits.total_budget_minor, limits.reserve_minor) == (120050, 20000)
    assert limits.max_per_operation_minor == 15000
    panel.text_input(key="set_each").input("")
    _submit(panel, "budget")
    assert get_settings().capital.max_per_operation_minor is None
    panel.text_input(key="set_reserve").input("5000")
    _submit(panel, "budget")
    assert "reserva no puede superar" in panel.error[0].value
    panel.number_input(key="set_score").set_value(75)
    _submit(panel, "alerts")
    assert get_settings().alert_min_score == 75


@pytest.mark.parametrize(
    ("host", "password", "locked"),
    [
        ("localhost:8501", None, False),
        ("192.168.1.20:8501", None, True),
        ("192.168.1.20:8501", "una frase muy larga", False),
        ("resellbot.streamlit.app", "una frase muy larga", True),
    ],
)
def test_only_where_it_is_installed(
    monkeypatch: pytest.MonkeyPatch, host: str, password: str | None, locked: bool
) -> None:
    class Context:
        headers = {"Host": host}
        url = f"http://{host}/"

    monkeypatch.setattr(access.st, "context", Context())
    if password:
        monkeypatch.setenv("DASHBOARD_PASSWORD", password)
    assert (access.settings_locked(get_settings()) is not None) == locked


def test_locked_page_has_no_fields(
    engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_page, "settings_locked", lambda _: "Aquí no")
    monkeypatch.setenv("DATABASE_URL", db_url)
    panel = AppTest.from_file(str(SCRIPT), default_timeout=30).run()
    pages = panel._registered_pages.items()
    panel._page_hash = next(key for key, info in pages if info["page_name"] == "Ajustes")
    panel.run()
    assert "Aquí no" in [i.value for i in panel.info]
    assert not panel.text_input and not panel.number_input


# --- Probar una conexión --------------------------------------------------------------


def _packet(handler) -> PacketConnector:
    return PacketConnector(
        "clave",
        terms_accepted=True,
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
        sleep=lambda _: None,
    )


def test_check_resumes_a_suspended_source(session: Session) -> None:
    calls: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": []})

    with pytest.raises(ConnectorError, match="rechaza la clave"):
        check_connector(session, _packet(lambda _: httpx.Response(401)), NOW)
    session.rollback()
    assert "acepta la clave" in check_connector(session, _packet(answer), NOW)
    source = session.scalar(select(Source))
    source.suspended_at, source.last_error_kind = NOW, "permission"
    check_connector(session, _packet(answer), NOW)
    assert source.suspended_at is None
    assert len(calls) == 2


def test_check_respects_a_source_that_asks_to_wait(session: Session) -> None:
    busy = _packet(lambda _: httpx.Response(429, headers={"Retry-After": "600"}))
    with pytest.raises(RateLimitError):
        check_connector(session, busy, NOW)

    def never(_: httpx.Request) -> httpx.Response:
        raise AssertionError("no debe consultar")

    with pytest.raises(RateLimitError, match="suspendida"):
        check_connector(session, _packet(never), NOW + timedelta(minutes=5))


def test_check_needs_the_terms(session: Session) -> None:
    with pytest.raises(ConnectorError, match="GOAT_TERMS_ACCEPTED"):
        check_connector(session, GoatConnector("t", terms_accepted=False), NOW)


def test_private_chat_is_found_and_groups_are_ignored() -> None:
    def said(chat: dict) -> dict:
        return {"update_id": 1, "message": {"chat": chat, "text": "hola"}}

    group = said({"id": -5, "type": "group", "title": "Grupo"})
    person = said({"id": 7, "type": "private", "first_name": "Ana"})
    assert find_private_chat([group, {"update_id": 2}]) is None
    assert find_private_chat([person, group]).chat_id == "7"


# --- El programador usa los cambios ---------------------------------------------------


def test_worker_asks_to_reload_when_settings_change(
    engine: Engine, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.worker.HEARTBEAT_SECONDS", 0.05)
    save_settings({"ALERT_MIN_SCORE": "70"})
    worker = Worker(get_settings(), create_session_factory(engine))
    thread = threading.Thread(target=worker.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while flags.active_worker(session) is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not worker.reload_requested
        save_settings({"ALERT_MIN_SCORE": "75"})
        thread.join(15)
        assert not thread.is_alive() and worker.reload_requested
    finally:
        worker.stop_event.set()
        thread.join(15)
    assert flags.active_worker(session) is None


# --- Permiso de StockX ----------------------------------------------------------------


def test_stockx_permission_from_the_panel(
    panel: AppTest, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes: list[str] = []

    def token(self: StockXAuth, data: dict[str, str]) -> dict[str, str]:
        codes.append(data["code"])
        return {"access_token": "a", "refresh_token": "r"}

    monkeypatch.setattr(StockXAuth, "_token", token)
    save_settings(
        {
            "STOCKX_API_KEY": "k",
            "STOCKX_CLIENT_ID": "id",
            "STOCKX_CLIENT_SECRET": "s",
            "STOCKX_REDIRECT_URI": "https://e.test/vuelta",
            "STOCKX_TERMS_ACCEPTED": "true",
        }
    )
    session.add(Source(name="StockX", source_type=SourceType.MARKETPLACE, suspended_at=NOW))
    session.commit()
    panel.run()
    assert panel.button(key="check_stockx").disabled
    state = panel.session_state["stockx_state"]

    _field(panel, "stockx_address").input("https://e.test/vuelta?code=c&state=otro").run()
    _press(panel, "connect_stockx")
    assert panel.error and not codes

    _field(panel, "stockx_address").input(f"https://e.test/vuelta?code=c&state={state}").run()
    _press(panel, "connect_stockx")
    assert panel.success[0].value == "StockX conectado."
    assert codes == ["c"]
    session.expire_all()
    assert session.scalar(select(Source)).suspended_at is None
    assert not panel.button(key="check_stockx").disabled
    assert "stockx_state" not in panel.session_state

    # El permiso es de la aplicación con la que se dio: no vale con otra ni al quitarla.
    permission = Path(get_settings().stockx_token_file)
    _submit(panel, "form_stockx")
    assert permission.exists()
    _field(panel, "STOCKX_CLIENT_ID").input("otra")
    _submit(panel, "form_stockx")
    assert not permission.exists()
    permission.write_text('{"refresh_token": "r"}', encoding="utf-8")
    panel.run()
    _press(panel, "remove_StockX")
    assert not permission.exists()


def test_a_new_key_resumes_a_suspended_source(panel: AppTest, session: Session) -> None:
    source = Source(name=PACKET_STOCKX, source_type=SourceType.MARKETPLACE, suspended_at=NOW)
    session.add(source)
    session.commit()
    _submit(panel, "form_packet_stockx")  # sin escribir ninguna clave
    session.refresh(source)
    assert source.suspended_at is not None
    _field(panel, "PACKET_API_KEY").input("nueva")
    _submit(panel, "form_packet_stockx")
    session.refresh(source)
    assert source.suspended_at is None


# --- Versión nueva --------------------------------------------------------------------


@pytest.fixture
def newer(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    from app.dashboard import updates

    started: list[bool] = []
    monkeypatch.setenv("UPDATE_CHECK", "true")
    monkeypatch.setattr(updates, "update_watch", lambda: UpdateWatch(ask=lambda: "99.0.0"))
    monkeypatch.setattr(updates, "can_update", lambda: True)
    monkeypatch.setattr(updates, "start_update", lambda: started.append(True))
    return started


def test_new_version_is_announced_and_installed(newer: list[bool], panel: AppTest) -> None:
    assert not panel.sidebar.info  # en «Ajustes» ya está el botón
    assert any("99.0.0" in i.value for i in panel.main.info)
    _press(panel, "update")
    assert newer == [True]
    pages = panel._registered_pages.items()
    panel._page_hash = next(k for k, info in pages if info["page_name"] == "Inventario")
    panel.run()
    assert "99.0.0" in panel.sidebar.info[0].value


def test_published_app_does_not_look_for_versions(
    newer: list[bool], panel: AppTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.dashboard import updates

    monkeypatch.setattr(updates, "settings_locked", lambda _: "Aquí no")
    pages = panel._registered_pages.items()
    panel._page_hash = next(k for k, info in pages if info["page_name"] == "Inventario")
    panel.run()
    assert not panel.sidebar.info


# --- Copias ---------------------------------------------------------------------------


def test_choose_another_folder_for_the_backups(panel: AppTest, tmp_path: Path) -> None:
    folder = tmp_path / "Mis copias"
    panel.text_input(key="set_backup_folder").input(str(folder))
    _submit(panel, "backup_folder")
    assert "No existe la carpeta" in panel.error[0].value
    folder.mkdir()
    _submit(panel, "backup_folder")
    assert get_settings().backup_folder == str(folder)
    _press(panel, "backup_now")
    assert len(list(folder.iterdir())) == 1
    assert any("En esa carpeta, la última es" in c.value for c in panel.caption)
    # La que hizo el programador sin poder llevarla la termina el panel, sin repetirlo sin parar.
    (copy,) = folder.iterdir()
    copy.unlink()
    panel.run()
    assert not copy.exists()
    del panel.session_state["backup_folder_next"]
    panel.run()
    assert copy.exists()


def test_back_up_and_restore_from_the_panel(panel: AppTest, session: Session, db_url: str) -> None:
    config = Config(str(SCRIPT.parents[2] / "alembic.ini"))
    config.attributes.update({"db_url": db_url, "configure_logger": False})
    command.stamp(config, "head")
    session.add(Product(brand="Marca", name="De antes"))
    session.commit()
    _press(panel, "backup_now")
    assert panel.success[0].value == "Copia hecha y comprobada."
    session.add(Product(brand="Marca", name="De después"))
    session.commit()
    assert panel.button(key="restore").disabled
    copies = panel.selectbox(key="restore_copy_0")
    copies.select_index(0).run()
    panel.checkbox(key="restore_sure_0").check().run()
    _press(panel, "restore")
    assert not panel.error, panel.error[0].value
    assert panel.success[0].value.startswith("Copia restaurada")
    assert session.scalars(select(Product.name)).all() == ["De antes"]
    session.close()
    # Lo de antes de restaurar queda en la lista, y se puede volver a ello.
    assert len(panel.selectbox(key="restore_copy_1").options) == 2


# --- Consultas gastadas ---------------------------------------------------------------


def test_queries_are_counted_even_if_they_fail(session: Session) -> None:
    def used(now: datetime = NOW) -> int:
        return queries_this_month(session, "packet_stockx", now)

    check_connector(session, _packet(lambda _: httpx.Response(200, json={"data": []})), NOW)
    assert used() == 1
    check_connector(session, _packet(lambda _: httpx.Response(404)), NOW)
    assert used() == 2
    with pytest.raises(ConnectorError):
        check_connector(session, _packet(lambda _: httpx.Response(500)), NOW)
    session.rollback()
    assert used() == 3
    with pytest.raises(ConnectorError):  # sin permiso no hay consulta que cobrar
        check_connector(session, _packet(lambda _: httpx.Response(401)), NOW)
    assert used() == 3
    assert used(NOW + timedelta(days=31)) == 0  # cada mes empieza de cero


def test_estimated_credits() -> None:
    assert [estimated_credits(n) for n in (0, 1, 5, 248)] == [0, 1, 3, 149]
    assert estimated_credits(1, live=2) == 3


def test_packet_usage_is_shown(panel: AppTest) -> None:
    save_settings({"PACKET_API_KEY": "clave", "PACKET_TERMS_ACCEPTED": "true"})
    panel.run()
    captions = " ".join(c.value for c in panel.caption)
    assert (
        "Todavía no se han cargado precios" in captions and "Consultas de este mes: 0" in captions
    )


def test_public_calculator_is_off_until_the_user_opens_it(panel: AppTest) -> None:
    save_settings({"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "42"})
    panel.run()
    assert not get_settings().telegram_public_calculator
    next(c for c in panel.checkbox if c.key.startswith("public_calculator")).check()
    _press(panel, "save_public")
    assert not panel.exception and get_settings().telegram_public_calculator
    assert get_settings().telegram_chat_id == "42"


def test_the_channel_is_saved_apart_from_the_private_chat(panel: AppTest) -> None:
    assert not [w for w in panel.text_input if w.key.startswith("TELEGRAM_CHANNEL_ID")]
    save_settings({"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "42"})
    panel.run()
    _field(panel, "TELEGRAM_CHANNEL_ID").input("mi canal")
    _press(panel, "save_channel")
    assert "El canal se escribe como" in panel.error[0].value
    _field(panel, "TELEGRAM_CHANNEL_ID").input("@mi_canal")
    _press(panel, "save_channel")
    assert get_settings().telegram_channel_id == "@mi_canal"
    assert get_settings().telegram_chat_id == "42"
