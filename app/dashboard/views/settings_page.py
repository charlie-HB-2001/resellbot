"""«Ajustes»: claves, avisos y presupuesto sin editar el archivo .env."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from secrets import token_urlsafe

import streamlit as st
from pydantic import SecretStr
from streamlit.delta_generator import DeltaGenerator

from app.application import flags
from app.application.connectors import (
    check_connector,
    resume_if_suspended,
    source_named,
    suspended_source,
)
from app.application.notifications import NotificationError
from app.application.settings_editor import save_settings
from app.application.telegram_setup import find_private_chat
from app.application.usage import queries_this_month
from app.dashboard.access import settings_locked
from app.dashboard.backups import show_backups
from app.dashboard.common import Page, submit
from app.dashboard.formatting import amount, editable_amount, local_time
from app.dashboard.telegram_test import send_test_button
from app.dashboard.updates import show_version
from app.domain.money import BASE_CURRENCY
from app.domain.sources import PACKET_STOCKX
from app.infrastructure.connectors.packet import FREE_CREDITS_PER_MONTH, estimated_credits
from app.infrastructure.connectors.stockx import (
    SOURCE_NAME,
    StockXAuth,
    authorization_code,
    build_auth,
)
from app.infrastructure.telegram.client import TelegramClient

READY, INCOMPLETE, EMPTY = "Lista", "Falta un paso", "Sin configurar"
STATE_COLORS = {READY: "green", INCOMPLETE: "orange", EMPTY: "gray"}
SAVES = "settings_saves"
PACKET_KEY = "packet_stockx"
SAVED_HINT = "Guardada. Escribe otra solo si quieres cambiarla"


@dataclass(frozen=True, slots=True)
class Field:
    variable: str
    label: str
    secret: bool = True


@dataclass(frozen=True, slots=True)
class Service:
    key: str  # la del conector
    source: str  # el nombre de su fuente en la base de datos
    name: str
    gives: str
    where: str
    fields: tuple[Field, ...]
    terms: str
    terms_label: str
    guide: str


DOCS = "https://github.com/charlie-HB-2001/resellbot/blob/main/docs"
SERVICES = (
    Service(
        PACKET_KEY,
        PACKET_STOCKX,
        "Packet",
        "El precio pedido más bajo de StockX en EE. UU. Es un servicio ajeno a StockX.",
        "Crea la clave en [pckt.sh](https://pckt.sh), dentro de tu cuenta.",
        (Field("PACKET_API_KEY", "Clave de API"),),
        "PACKET_TERMS_ACCEPTED",
        "He leído las condiciones de Packet y me permiten guardar sus datos",
        "PACKET.md",
    ),
    Service(
        "goat",
        "GOAT",
        "GOAT",
        "Las ventas recientes de cada talla, con la API de alias.",
        "El token te lo da el equipo de alias.",
        (Field("GOAT_API_TOKEN", "Token"),),
        "GOAT_TERMS_ACCEPTED",
        "alias me ha confirmado que puedo usar y guardar sus precios",
        "GOAT.md",
    ),
    Service(
        "stockx",
        SOURCE_NAME,
        "StockX",
        "Lo que piden y lo que ofrecen por cada talla, con su API oficial.",
        "Los cuatro datos salen de tu aplicación en "
        "[developer.stockx.com](https://developer.stockx.com). Se guardan juntos.",
        (
            Field("STOCKX_API_KEY", "Clave de API"),
            Field("STOCKX_CLIENT_ID", "Client ID", secret=False),
            Field("STOCKX_CLIENT_SECRET", "Client Secret"),
            Field("STOCKX_REDIRECT_URI", "Dirección de retorno", secret=False),
        ),
        "STOCKX_TERMS_ACCEPTED",
        "StockX ha aprobado mi acceso y sus condiciones permiten este uso",
        "STOCKX.md",
    ),
)


def render(page: Page) -> None:
    if reason := settings_locked(page.settings):
        st.info(reason, icon=":material/lock:")
        return
    st.caption(
        "Se guarda en este equipo. Las tareas automáticas usan los cambios en menos de un minuto."
    )
    _mode(page)
    st.subheader("Precios automáticos")
    for service in SERVICES:
        _service(page, service)
    st.subheader("Avisos")
    _telegram(page)
    if page.settings.telegram_enabled:
        _channel(page)
        _public_calculator(page)
    _alerts(page)
    st.subheader("Presupuesto")
    _budget(page)
    st.subheader("Copias de seguridad")
    show_backups(page)
    st.subheader("Versión")
    show_version(page.settings)


def _key(name: str) -> str:
    """Clave del campo ``name``. Cambia al guardar: lo escrito no se queda en la pantalla."""
    return f"{name}_{st.session_state.get(SAVES, 0)}"


def _save(
    page: Page,
    changes: Mapping[str, str],
    message: str,
    after: Callable[[], None] | None = None,
) -> None:
    def action() -> str:
        save_settings(changes)
        if after is not None:
            after()
        st.session_state[SAVES] = st.session_state.get(SAVES, 0) + 1
        return message

    submit(page.session, action)


# --- Simulación o real ------------------------------------------------------------------


def _mode(page: Page) -> None:
    simulation = page.settings.simulation_mode
    st.subheader("Práctica o real")
    with st.container(border=True):
        st.markdown(
            "Ahora estás en **simulación**: lo que apuntas es de práctica."
            if simulation
            else "Ahora estás en **modo real**: apuntas compras y ventas de verdad."
        )
        st.caption(
            "Lo simulado y lo real se guardan aparte y no se mezclan: al cambiar, solo ves lo de "
            "ese modo. ResellBot no compra ni vende en ninguno."
        )
        confirmed = not simulation or st.checkbox(
            "Quiero apuntar operaciones de verdad", key=_key("confirm_real")
        )
        if st.button(
            "Pasar a modo real" if simulation else "Volver a simulación",
            key="switch_simulation",
            disabled=not confirmed,
        ):
            _save(
                page,
                {"SIMULATION_MODE": "false" if simulation else "true"},
                "Modo real activado." if simulation else "Has vuelto a simulación.",
            )


# --- Fuentes de precios -----------------------------------------------------------------


def _stored(page: Page, variable: str) -> str:
    """Valor guardado de algo que no es secreto; de una clave, solo si la hay."""
    value = getattr(page.settings, variable.lower())
    if isinstance(value, SecretStr):
        return SAVED_HINT
    return value or ""


def _state(filled: bool, accepted: bool) -> str:
    return EMPTY if not filled else READY if accepted else INCOMPLETE


def _service(page: Page, service: Service) -> None:
    filled = all(_stored(page, f.variable) for f in service.fields)
    accepted = getattr(page.settings, service.terms.lower())
    auth = build_auth(page.settings) if service.key == "stockx" else None
    state = _state(filled, accepted and (auth is None or auth.connected))
    with st.expander(f"{service.name}: {state.lower()}", key=f"service_{service.key}"):
        st.badge(state, color=STATE_COLORS[state])
        st.write(service.gives)
        st.caption(f"{service.where} [Más información]({DOCS}/{service.guide})")
        with st.form(f"form_{service.key}", border=False):
            written = {f.variable: _input(page, f) for f in service.fields}
            agreed = st.checkbox(service.terms_label, accepted, key=_key(f"terms_{service.key}"))
            submitted = st.form_submit_button("Guardar", type="primary")
        if submitted:
            changes = {name: text for name, text in written.items() if text.strip()}
            changes[service.terms] = "true" if agreed else "false"
            renewed = any(
                field.secret or changes[field.variable] != _stored(page, field.variable)
                for field in service.fields
                if field.variable in changes
            )
            _save(
                page,
                changes,
                f"{service.name}: guardado.",
                (lambda: _start_over(page, service, auth)) if renewed else None,
            )
        if filled:
            if auth is not None and (
                not auth.connected or suspended_source(page.session, SOURCE_NAME)
            ):
                _authorize(page, auth)
            _service_actions(page, service, auth, ready=state == READY)
            _last_query(page, service)


def _start_over(page: Page, service: Service, auth: StockXAuth | None) -> None:
    """Lo que dejó la clave anterior no vale para la nueva: ni su permiso ni su suspensión."""
    if auth is not None:
        try:
            auth.forget()
        except OSError as exc:
            raise ValueError(
                f"Claves guardadas, pero no se pudo borrar el permiso anterior de "
                f"{service.name} ({type(exc).__name__}). Vuelve a intentarlo"
            ) from exc
    source = suspended_source(page.session, service.source)
    if source is not None and source.suspended_until is None:  # si pidió esperar, se espera
        resume_if_suspended(page.session, service.source)


def _last_query(page: Page, service: Service) -> None:
    connector = page.services().connectors.get(service.key)
    source = connector and source_named(page.session, connector.info.source_name)
    if source and source.last_attempt_at:
        when = local_time(source.last_attempt_at, page.settings.timezone)
        failed = source.last_success_at is None or source.last_success_at < source.last_attempt_at
        st.caption(f"Última carga de precios: {when}{', con error' if failed else ''}.")
        if failed and source.last_error_message:
            st.caption(source.last_error_message)
    else:
        st.caption("Todavía no se han cargado precios de aquí.")
    if service.key == PACKET_KEY:
        now = datetime.now(UTC)
        queries = queries_this_month(page.session, service.key, now)
        live = queries_this_month(page.session, service.key, now, live=True)
        st.caption(
            f"Consultas de este mes: {queries}{f' y {live} en directo' if live else ''}. "
            f"Son unos {estimated_credits(queries, live)} créditos de "
            f"los {FREE_CREDITS_PER_MONTH} del plan gratuito. Es una estimación: el dato exacto "
            "está en tu cuenta de Packet."
        )


def _input(page: Page, field: Field) -> str:
    stored = _stored(page, field.variable)
    if field.secret:
        return st.text_input(
            field.label,
            type="password",
            key=_key(field.variable),
            placeholder=stored,
            autocomplete="off",
        )
    return st.text_input(field.label, stored, key=_key(field.variable))


def _authorize(page: Page, auth: StockXAuth) -> None:
    """El permiso de StockX: se entra en su página y se vuelve con una dirección."""
    state = st.session_state.setdefault("stockx_state", token_urlsafe(24))
    st.markdown(
        "**Renovar el permiso de StockX**" if auth.connected else "**Falta dar permiso en StockX**"
    )
    st.link_button("1. Entrar en StockX", auth.authorize_url(state), icon=":material/open_in_new:")
    address = st.text_input(
        "2. Copia aquí la dirección completa a la que te lleva, aunque la página no cargue",
        type="password",
        key=_key("stockx_address"),
        autocomplete="off",
    )
    if not st.button("3. Conectar StockX", key="connect_stockx", disabled=not address.strip()):
        return

    def connect() -> str:
        auth.connect(authorization_code(address, state))
        del st.session_state["stockx_state"]
        resume_if_suspended(page.session, SOURCE_NAME)
        return "StockX conectado."

    submit(page.session, connect)


def _service_actions(page: Page, service: Service, auth: StockXAuth | None, *, ready: bool) -> None:
    connector = page.services().connectors.get(service.key)
    row = st.container(horizontal=True)
    if row.button(
        "Probar",
        icon=":material/wifi_tethering:",
        key=f"check_{service.key}",
        disabled=not ready,
        help="Hace una consulta de prueba. En Packet gasta créditos como cualquier otra.",
    ):
        submit(page.session, lambda: check_connector(page.session, connector))
    _remove_button(
        page,
        service.name,
        [f.variable for f in service.fields],
        service.terms,
        row,
        lambda: _start_over(page, service, auth),
    )


def _remove_button(
    page: Page,
    name: str,
    variables: Sequence[str],
    terms: str | None,
    row: DeltaGenerator,
    after: Callable[[], None] | None = None,
) -> None:
    with row.popover("Quitar", icon=":material/delete:"):
        st.write(
            f"Se borra de este equipo la conexión con {name}. Los precios guardados se quedan."
        )
        if st.button("Sí, quitarla", key=f"remove_{name}"):
            changes = dict.fromkeys(variables, "")
            if terms is not None:
                changes[terms] = "false"
            _save(page, changes, f"{name}: conexión quitada.", after)


# --- Avisos -----------------------------------------------------------------------------


def _telegram(page: Page) -> None:
    settings = page.settings
    state = READY if settings.telegram_enabled else EMPTY
    with st.expander(f"Telegram: {state.lower()}", key="service_telegram"):
        st.badge(state, color=STATE_COLORS[state])
        if reason := flags.telegram_block(page.session):
            st.error(f"{reason}. Revisa el token y el chat, y vuelve a guardar.")
        st.write("Te llegan los avisos al móvil. ResellBot solo informa: no compra desde ahí.")
        st.markdown(
            "1. En Telegram, abre **@BotFather**, escribe `/newbot` y copia el token que te da.\n"
            "2. Pégalo aquí.\n"
            "3. Escribe cualquier cosa a tu bot nuevo y pulsa «Buscar mi chat»."
        )
        token = st.text_input(
            "Token del bot",
            type="password",
            key=_key("TELEGRAM_BOT_TOKEN"),
            placeholder=_stored(page, "TELEGRAM_BOT_TOKEN"),
            autocomplete="off",
        ).strip()
        if found := st.session_state.pop("found_chat", None):
            st.session_state[_key("TELEGRAM_CHAT_ID")] = found
        st.session_state.setdefault(_key("TELEGRAM_CHAT_ID"), settings.telegram_chat_id or "")
        chat = st.text_input("Chat ID", key=_key("TELEGRAM_CHAT_ID"))
        row = st.container(horizontal=True)
        if row.button("Buscar mi chat", key="find_chat", disabled=not token):
            _find_chat(token)
        if row.button("Guardar", key="save_telegram", type="primary"):
            _save_telegram(page, token, chat)
        if settings.telegram_enabled:
            send_test_button(page, row)
            names = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_CHANNEL_ID")
            _remove_button(page, "Telegram", names, None, row)


def _channel(page: Page) -> None:
    saved = page.settings.telegram_channel_id or ""
    state = READY if saved else EMPTY
    with st.expander(f"Canal para publicar fichas: {state.lower()}", key="service_channel"):
        st.badge(state, color=STATE_COLORS[state])
        st.write(
            "Pon un botón en «Fichas > Tus fichas» para publicarlas en tu canal de Telegram. "
            "Nada se publica solo: siempre lo confirmas tú. Tus avisos siguen llegando a tu chat."
        )
        st.markdown(
            "1. Crea el canal en Telegram.\n"
            "2. Añade tu bot como administrador, con permiso para publicar.\n"
            "3. Escribe aquí su nombre público, como `@micanal`. Si es privado, su número, que "
            "empieza por `-100`."
        )
        channel = st.text_input("Canal", saved, key=_key("TELEGRAM_CHANNEL_ID"))
        if st.button("Guardar canal", key="save_channel"):
            _save(page, {"TELEGRAM_CHANNEL_ID": channel}, "Canal guardado.")


def _public_calculator(page: Page) -> None:
    active = page.settings.telegram_public_calculator
    state = "Activada" if active else "Apagada"
    with st.expander(f"Calculadora para tus seguidores: {state.lower()}", key="service_public"):
        st.badge(state, color="green" if active else "gray")
        st.write(
            "Cualquiera que escriba a tu bot en privado puede hacer cuentas: pone «120 180» y le "
            "dice cuánto queda en StockX, GOAT y Vinted, y lo máximo que pagar."
        )
        st.markdown(
            "- No ve nada tuyo: ni compras, ni precios guardados, ni tus tarifas.\n"
            "- No se guarda lo que escriben, y hay un límite de mensajes por minuto.\n"
            "- Contesta mientras tu equipo esté encendido con el programador en marcha.\n"
            "- Para que lo usen, pon en tu canal el enlace del bot: `t.me/` y su nombre."
        )
        wanted = st.checkbox(
            "Dejar que cualquiera use la calculadora del bot", active, key=_key("public_calculator")
        )
        if st.button("Guardar calculadora", key="save_public"):
            _save(
                page,
                {"TELEGRAM_PUBLIC_CALCULATOR": "true" if wanted else "false"},
                "Calculadora abierta a tus seguidores." if wanted else "Calculadora cerrada.",
            )


def _telegram_call[T](action: Callable[[], T]) -> T | None:
    try:
        return action()
    except NotificationError as exc:
        st.error(f"{exc}. Comprueba que has copiado el token entero.")
        return None


def _find_chat(token: str) -> None:
    client = TelegramClient(token)
    name = _telegram_call(client.bot_name)
    if name is None:
        return
    found = _telegram_call(lambda: find_private_chat(client.get_updates(None, wait_seconds=0)))
    if found is None:
        st.warning(f"Escribe un mensaje a @{name} en Telegram y vuelve a pulsar «Buscar mi chat».")
        return
    st.session_state["found_chat"] = found.chat_id
    st.session_state["flash"] = f"Encontrado el chat de {found.name} con @{name}. Falta guardar."
    st.rerun()


def _save_telegram(page: Page, token: str, chat: str) -> None:
    changes = {"TELEGRAM_CHAT_ID": chat}
    if token:
        changes["TELEGRAM_BOT_TOKEN"] = token
        # Cada bot numera sus mensajes por su cuenta.
        flags.forget_telegram(page.session)
    flags.unblock_telegram(page.session)
    _save(page, changes, "Telegram: guardado. Envía el mensaje de prueba.")


def _alerts(page: Page) -> None:
    settings = page.settings
    with st.form("alerts"):
        left, right = st.columns(2)
        score = left.number_input(
            "Avisar desde esta puntuación",
            0,
            100,
            settings.alert_min_score,
            step=5,
            key="set_score",
            help="De 0 a 100. Más alta: menos avisos, y de mejores oportunidades.",
        )
        summary = right.time_input(
            "Hora del resumen diario", settings.daily_summary_time, key="set_summary"
        )
        if st.form_submit_button("Guardar avisos"):
            hour: time = summary or settings.daily_summary_time
            changes = {
                "ALERT_MIN_SCORE": str(int(score)),
                "DAILY_SUMMARY_TIME": f"{hour:%H:%M}",
            }
            _save(page, changes, "Avisos guardados.")


# --- Presupuesto ------------------------------------------------------------------------


def _budget(page: Page) -> None:
    limits = page.settings.capital

    def shown(value: int | None) -> str:
        return "" if value is None else editable_amount(value, BASE_CURRENCY)

    with st.form("budget"):
        columns = st.columns(3)
        total = columns[0].text_input(
            "Dinero para revender (EUR)", shown(limits.total_budget_minor), key="set_total"
        )
        reserve = columns[1].text_input(
            "De ahí, no tocar (EUR)", shown(limits.reserve_minor), key="set_reserve"
        )
        each = columns[2].text_input(
            "Máximo por compra (EUR)",
            shown(limits.max_per_operation_minor),
            key="set_each",
            help="Vacío: sin máximo.",
        )
        st.caption("ResellBot avisa si una compra se pasa. No mueve dinero.")
        if not st.form_submit_button("Guardar presupuesto"):
            return
    try:
        changes = {
            "CAPITAL__TOTAL_BUDGET_MINOR": str(amount(total, "Dinero para revender")),
            "CAPITAL__RESERVE_MINOR": str(amount(reserve, "No tocar")),
            "CAPITAL__MAX_PER_OPERATION_MINOR": str(amount(each, "Máximo por compra"))
            if each.strip()
            else "",
        }
    except ValueError as exc:
        st.error(str(exc))
        return
    _save(page, changes, "Presupuesto guardado.")
