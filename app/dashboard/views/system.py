"""Estado de la aplicación: worker, Telegram, tareas, fuentes, errores y capital."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import streamlit as st

from app.application import drops, flags, task_runner
from app.application.capital import capital_status
from app.application.connectors import (
    UNVERIFIED_MESSAGE,
    effective_interval,
    next_allowed_run,
    resume_source,
    suspension_reason,
)
from app.application.notifications import DeliveryOutcome, delivery_history, notify
from app.application.task_runner import TaskDefinition
from app.application.tasks import TaskServices, build_tasks
from app.dashboard.access import on_community_cloud
from app.dashboard.common import Page, submit
from app.dashboard.components import state_column
from app.dashboard.formatting import label, local_time, money
from app.domain.capital import PROJECT_BUDGET, CapitalStatus
from app.domain.errors import ErrorKind, error_label
from app.domain.models import SourceType, TaskStatus
from app.domain.money import BASE_CURRENCY
from app.infrastructure.connectors.base import ConnectorInfo
from app.infrastructure.database.backup import BackupError, list_daily_backups, sqlite_path_from_url
from app.infrastructure.database.models import Source, TaskState
from app.version import RELEASED, VERSION

TASK_STATUS_LABELS = {
    TaskStatus.RUNNING: "En marcha",
    TaskStatus.OK: "Correcta",
    TaskStatus.FAILED: "Fallida",
    TaskStatus.TIMEOUT: "Tiempo agotado",
    TaskStatus.SKIPPED: "Omitida",
}
TASK_EFFECTS = {
    "check_drops": "Avisa por Telegram de los lanzamientos próximos que no son rumores.",
    "refresh_observations": "Consulta los conectores automáticos y guarda los precios nuevos.",
    "recalculate": "Vuelve a calcular las oportunidades con los últimos precios.",
    "send_alerts": "Envía por Telegram las alertas de oportunidades que estén pendientes.",
    "stale_orders": "Avisa por Telegram de los pedidos que llevan días sin novedades.",
    "backup": "Copia la base de datos en este equipo y borra las copias más antiguas.",
    "daily_summary": "Envía por Telegram el resumen del día.",
}
ERROR_ADVICE = {
    ErrorKind.CONFIGURATION: "Revisa el archivo .env",
    ErrorKind.CONNECTION: "Comprueba la conexión y vuelve a probar",
    ErrorKind.PERMISSION: "Revisa el permiso o la credencial",
    ErrorKind.RATE_LIMIT: "Espera antes de volver a probar",
    ErrorKind.INVALID_DATA: "Revisa los datos de origen",
    ErrorKind.PRODUCT_MISMATCH: "Revisa a qué producto corresponden los datos",
    ErrorKind.PERSISTENCE: "Comprueba el disco y la base de datos",
    ErrorKind.NOTIFICATION: "Comprueba Telegram en esta página",
}
NEWS_URL = "https://github.com/charlie-HB-2001/resellbot/blob/main/docs/NOVEDADES.md"
# El color acompaña al texto, nunca lo sustituye.
ACTIVE, MANUAL, PAUSED = "Activa", "Solo a mano", "En pausa"
TASK_COLORS = {ACTIVE: "green", MANUAL: "gray", PAUSED: "orange"}
OK, FAILING, SUSPENDED = "Correcta", "Con errores", "Suspendida"
DISABLED, UNUSED, MANUAL_ENTRY = "Desactivada", "Sin usar", "Entrada manual"
SOURCE_COLORS = {
    OK: "green",
    FAILING: "red",
    SUSPENDED: "red",
    DISABLED: "gray",
    UNUSED: "gray",
    MANUAL_ENTRY: "blue",
}
STILL_FAILING, RECOVERED, UNKNOWN = "Sigue fallando", "Después funcionó", "Sin repetir"
ERROR_COLORS = {STILL_FAILING: "red", RECOVERED: "green", UNKNOWN: "gray"}
MAX_ERRORS = 200
FAILED_STATUSES = (TaskStatus.FAILED.value, TaskStatus.TIMEOUT.value)


@dataclass(frozen=True, slots=True)
class SourceState:
    """Una fuente guardada, un conector que aún no se ha usado, o las dos cosas."""

    name: str
    source: Source | None
    info: ConnectorInfo | None
    interval: timedelta | None
    suspended: str | None
    failing: bool

    @property
    def verified(self) -> bool:
        return self.info is None or self.info.permission_verified

    @property
    def situation(self) -> str:
        if not self.verified or (self.source is not None and not self.source.enabled):
            return DISABLED
        if self.suspended:
            return SUSPENDED
        if self.failing:
            return FAILING
        if self.info is None:
            return MANUAL_ENTRY
        if self.source is None or self.source.last_success_at is None:
            return UNUSED
        return OK


def _status_label(value: str | None) -> str:
    return "Nunca ejecutada" if value is None else TASK_STATUS_LABELS[TaskStatus(value)]


def _interval_text(interval: timedelta) -> str:
    minutes = int(interval.total_seconds() // 60)
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "1 día" if days == 1 else f"{days} días"
    return f"{minutes // 60} h" if minutes % 60 == 0 else f"{minutes} min"


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    services = page.services()
    running = flags.active_worker(session) is not None
    paused = flags.is_paused(session)
    sources = _source_states(page, services)
    capital = capital_status(session, settings.capital, simulation=settings.simulation_mode)
    try:
        definitions = build_tasks(services)
    except ValueError as exc:
        definitions = {}
        st.error(str(exc))
    states = {s.key: s for s in task_runner.list_states(session, definitions)}

    _attention(page, sources, capital)
    _general(page, services, definitions, running, paused)
    tasks, connectors, errors, limits, copies = st.tabs(
        ["Tareas", "Fuentes", "Errores", "Capital y límites", "Copias"], key="system_tabs"
    )
    with tasks:
        _tasks(page, definitions, states, running, paused)
    with connectors:
        _sources(page, sources)
    with errors:
        _errors(page, definitions, states, sources)
    with limits:
        _capital(page, capital)
    with copies:
        _backups(page)
    st.caption(
        f"ResellBot {VERSION}, del {RELEASED:%d/%m/%Y}. Si [las novedades]({NEWS_URL}) hablan de "
        "una versión posterior, actualiza este equipo."
    )


# --- Estado general -------------------------------------------------------------------


def _attention(page: Page, sources: list[SourceState], capital: CapitalStatus) -> None:
    """Lo que necesita una acción, antes que nada y sin tener que abrir una pestaña."""
    if reason := flags.telegram_block(page.session):
        st.error(
            f"{reason}. No se enviarán avisos ni se leerán comandos. Revisa el token, el chat y "
            "que no hayas bloqueado al bot."
        )
        if st.button("Volver a usar Telegram", key="resume_telegram"):

            def resume() -> str:
                flags.unblock_telegram(page.session)
                return "Telegram reactivado: se probará en el próximo envío."

            submit(page.session, resume)
    for state in sources:
        if state.suspended:
            _suspended(page, state)
        elif state.failing:
            st.error(f"{state.name}: {state.source.last_error_message}")
    if capital.integrity_error:
        st.error(capital.integrity_error)


def _suspended(page: Page, state: SourceState) -> None:
    st.error(f"{state.name}. {state.suspended}")
    if not state.verified:
        st.caption("No se puede reactivar desde aquí: su permiso de acceso no está verificado.")
        return
    if st.button(f"Reactivar {state.name}", key=f"resume_source_{state.source.id}"):

        def resume() -> str:
            resume_source(page.session, state.source.id)
            text = f"{state.name}: reactivada."
            return text if state.info is None else f"{text} Se consultará cuando le toque."

        submit(page.session, resume)


def _general(
    page: Page,
    services: TaskServices,
    definitions: dict[str, TaskDefinition],
    running: bool,
    paused: bool,
) -> None:
    st.subheader("Estado general")
    # Dos filas de dos: con cuatro en una fila, una pantalla de portátil corta los textos.
    columns = (*st.columns(2), *st.columns(2))
    cards = [column.container(border=True, height="stretch") for column in columns]
    with cards[0]:
        st.metric("Modo", "Simulación" if page.settings.simulation_mode else "Real")
        st.caption("Se cambia en el archivo .env con SIMULATION_MODE.")
    with cards[1]:
        st.metric("Worker", "Activo" if running else "Detenido")
        if running:
            st.caption("Ejecuta las tareas a su hora y lee los comandos de Telegram.")
        elif on_community_cloud():
            st.caption(
                "En la app publicada no puede funcionar: ninguna tarea se ejecuta sola. Puedes "
                "ejecutarlas a mano."
            )
        else:
            st.caption(
                "Worker detenido: ninguna tarea se ejecuta sola. Arráncalo en tu equipo con "
                "python scripts/run_worker.py. Mientras tanto, puedes ejecutarlas a mano."
            )
    with cards[2]:
        _telegram(page, services)
    with cards[3]:
        _pause_all(page, definitions, paused)


def _telegram(page: Page, services: TaskServices) -> None:
    session, settings = page.session, page.settings
    if services.notifier is None:
        st.metric("Telegram", "Sin configurar")
        st.caption("Para recibir avisos, define TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID.")
        return
    if flags.telegram_block(session):
        st.metric("Telegram", "Bloqueado")
        st.caption("Está configurado, pero Telegram rechazó el último envío o consulta.")
        return
    history = delivery_history(session)
    if history.failing:
        value = "Último envío fallido"
        text = f"Falló el {local_time(history.last_failed_at, settings.timezone)}."
        if history.last_sent_at:
            text += (
                f" El último correcto fue el {local_time(history.last_sent_at, settings.timezone)}."
            )
    elif history.last_sent_at:
        value = "Probado"
        text = (
            f"Último aviso enviado el {local_time(history.last_sent_at, settings.timezone)}. Si "
            "has cambiado el token o el chat después, vuelve a probarlo."
        )
    else:
        value = "Sin probar"
        text = "Está configurado, pero todavía no se ha enviado ningún aviso."
    st.metric("Telegram", value)
    st.caption(text)
    if st.button(
        "Enviar mensaje de prueba",
        icon=":material/send:",
        key="test_telegram",
        help="Envía ahora un mensaje real a tu chat. Cuenta para el máximo de avisos por hora.",
    ):
        _send_test(page, services)


def _send_test(page: Page, services: TaskServices) -> None:
    settings = page.settings
    outcome = notify(
        page.session,
        services.notifier,
        key=f"test:{uuid4().hex}",
        text="Mensaje de prueba de ResellBot. Telegram funciona.",
        max_per_hour=settings.alert_max_per_hour,
        simulation=settings.simulation_mode,
    )
    if outcome is DeliveryOutcome.SENT:
        st.session_state["flash"] = "Telegram ha aceptado el mensaje. Comprueba que te ha llegado."
        st.rerun()
    if outcome is DeliveryOutcome.BLOCKED:
        st.rerun()  # el motivo y cómo seguir salen arriba
    st.error(
        "No se ha enviado: ya se alcanzó el máximo de avisos por hora."
        if outcome is DeliveryOutcome.RATE_LIMITED
        else "No se ha podido enviar. Comprueba tu conexión y vuelve a probar."
    )


def _pause_all(page: Page, definitions: dict[str, TaskDefinition], paused: bool) -> None:
    critical = ", ".join(f"«{d.title}»" for d in definitions.values() if d.critical)
    st.metric("Tareas no críticas", "En pausa" if paused else "Sin pausa")
    st.caption(
        ("No se ejecutan ni a mano hasta que las reanudes." if paused else "La pausa las detiene.")
        + f" No afecta a las críticas: {critical}."
    )
    if st.button(
        "Reanudar las tareas no críticas" if paused else "Pausar las tareas no críticas",
        icon=":material/play_arrow:" if paused else ":material/pause:",
        key="pause_all",
    ):

        def toggle_all() -> str:
            flags.set_paused(page.session, not paused)
            return "Tareas no críticas reanudadas." if paused else "Tareas no críticas en pausa."

        submit(page.session, toggle_all)


# --- Tareas ---------------------------------------------------------------------------


def _tasks(
    page: Page,
    definitions: dict[str, TaskDefinition],
    states: dict[str, TaskState],
    running: bool,
    paused: bool,
) -> None:
    if not definitions:
        st.info("Corrige la configuración para ver las tareas.")
        return
    timezone = page.settings.timezone

    def situation(key: str) -> str:
        if states[key].paused or (paused and not definitions[key].critical):
            return PAUSED
        return ACTIVE if running else MANUAL

    def following(key: str) -> str:
        if situation(key) == PAUSED:
            return "Ninguno, en pausa"
        if not running:
            return "Ninguno, worker detenido"
        planned = states[key].next_run_at
        return local_time(planned, timezone) if planned else "Sin programar"

    st.dataframe(
        [
            {
                "Tarea": definition.title,
                "Situación": [situation(key)],
                "Resultado": _status_label(states[key].last_status),
                "Última ejecución": local_time(states[key].last_started_at, timezone)
                if states[key].last_started_at
                else "Nunca",
                "Próximo intento": following(key),
                "Frecuencia": f"Cada {_interval_text(definition.interval)}"
                if definition.interval
                else f"A las {definition.daily_at:%H:%M}",
                "Crítica": "Sí" if definition.critical else "No",
                "Detalle": states[key].last_message or "—",
            }
            for key, definition in definitions.items()
        ],
        hide_index=True,
        column_config={"Situación": state_column("Situación", TASK_COLORS)},
    )
    with st.container(border=True):
        key = st.selectbox(
            "Tarea", list(definitions), format_func=lambda k: definitions[k].title, key="task"
        )
        _task_controls(page, definitions[key], states[key], situation(key))


def _task_controls(
    page: Page, definition: TaskDefinition, state: TaskState, situation: str
) -> None:
    session, key, own_pause = page.session, definition.key, state.paused
    if effect := TASK_EFFECTS.get(key):
        st.text(effect)
    if situation == PAUSED:
        st.caption(
            "Está en pausa: no se ejecuta sola ni a mano."
            if own_pause
            else "La detiene la pausa de las tareas no críticas, en «Estado general»."
        )
    confirmed = True
    if definition.critical and not own_pause:
        # La clave cambia tras cada acción: hay que confirmar cada vez.
        confirmed = st.checkbox(
            "Es una tarea crítica, vigila pedidos ya pagados. Confirmo que quiero ejecutarla o "
            "pausarla",
            key=f"confirm_{key}_{state.last_started_at}",
        )
    row = st.container(horizontal=True)
    if row.button(
        "Ejecutar ahora",
        icon=":material/play_circle:",
        key="run_task",
        disabled=situation == PAUSED or not confirmed,
        help="La ejecuta una vez, ahora, aunque el worker esté detenido.",
    ):
        with st.spinner("Ejecutando..."):
            outcome = task_runner.run_task(page.sessions, definition)
        # Algunos mensajes ya empiezan por el título de la tarea.
        text = f"{definition.title}: {outcome.message.removeprefix(f'{definition.title}: ')}"
        if outcome.status in (TaskStatus.OK, TaskStatus.SKIPPED):
            st.session_state["flash"] = text
            st.rerun()
        st.error(text)
    if row.button(
        "Reanudar esta tarea" if own_pause else "Pausar esta tarea",
        icon=":material/play_arrow:" if own_pause else ":material/pause:",
        key="pause_task",
        disabled=not confirmed,
        help="Vuelve a su horario normal."
        if own_pause
        else "No se ejecutará, ni a su hora ni a mano, hasta que la reanudes.",
    ):

        def toggle_task() -> str:
            task_runner.set_task_paused(session, key, not own_pause)
            return f"{definition.title}: {'reanudada' if own_pause else 'en pausa'}."

        submit(session, toggle_task)


# --- Fuentes --------------------------------------------------------------------------


def _source_states(page: Page, services: TaskServices) -> list[SourceState]:
    minutes, now = page.settings.connector_intervals_minutes, datetime.now(UTC)
    connectors = {c.info.source_name.lower(): c.info for c in services.connectors.values()}

    def state(name: str, source: Source | None, info: ConnectorInfo | None) -> SourceState:
        interval = None
        if info is not None:
            configured = minutes.get(info.key)
            interval = effective_interval(
                info, timedelta(minutes=configured) if configured else None
            )
        failing = (
            source is not None
            and source.last_error_at is not None
            and (source.last_success_at is None or source.last_error_at > source.last_success_at)
        )
        suspended = suspension_reason(source, now) if source is not None else None
        return SourceState(name, source, info, interval, suspended, failing)

    saved = [
        state(source.name, source, connectors.pop(source.name.lower(), None))
        for source in drops.list_sources(page.session)
    ]
    return saved + [state(info.source_name, None, info) for info in connectors.values()]


def _sources(page: Page, sources: list[SourceState]) -> None:
    st.markdown("**Conectores**")
    st.caption("Fuentes que ResellBot puede consultar. Nunca usa una sin su permiso verificado.")
    connectors = [s for s in sources if s.info is not None]
    for state in connectors:
        _connector(page, state)
    if all(s.info.source_type is SourceType.DEMO for s in connectors):
        st.info("No hay ninguna fuente externa conectada. Los precios reales los añades tú.")
    st.markdown("**Otras fuentes**")
    others = [s for s in sources if s.info is None]
    if not others:
        st.write("Ninguna. Aparecerán al añadir precios a mano o con un CSV en «Producto».")
        return
    timezone = page.settings.timezone
    st.dataframe(
        [
            {
                "Fuente": s.name,
                "Estado": [s.situation],
                "Tipo": label(s.source.source_type),
                "Último error": s.source.last_error_message or "Ninguno",
                "Fecha del error": local_time(s.source.last_error_at, timezone)
                if s.source.last_error_at
                else "—",
            }
            for s in others
        ],
        hide_index=True,
        column_config={"Estado": state_column("Estado", SOURCE_COLORS)},
    )


def _connector(page: Page, state: SourceState) -> None:
    info, source, timezone = state.info, state.source, page.settings.timezone

    def moment(value: datetime | None, empty: str) -> str:
        return local_time(value, timezone) if value else empty

    demo = info.source_type is SourceType.DEMO
    attempts = [source.last_attempt_at, source.last_success_at] if source else []
    following = next_allowed_run(source, state.interval) if source else None
    if state.situation in (DISABLED, SUSPENDED):
        allowed = "No se consulta"
    elif following is None or following <= datetime.now(UTC):
        allowed = "Ahora"
    else:
        allowed = local_time(following, timezone)
    with st.container(border=True):
        st.text(info.source_name)
        badges = st.container(horizontal=True)
        badges.badge(state.situation, color=SOURCE_COLORS[state.situation])
        if state.verified:
            badges.badge("Permiso verificado", icon=":material/verified_user:", color="green")
        else:
            badges.badge("Permiso sin verificar", icon=":material/gpp_maybe:", color="orange")
            st.warning(UNVERIFIED_MESSAGE)
        left, right = st.columns(2)
        left.text(
            f"Permiso: {info.permission_note}\n"
            f"Tipo de acceso: {info.access_method}\n"
            f"Frecuencia mínima: {_interval_text(state.interval)}"
        )
        right.text(
            f"Última consulta: {moment(max(filter(None, attempts), default=None), 'nunca')}\n"
            f"Última correcta: {moment(source.last_success_at if source else None, 'nunca')}\n"
            f"Se puede consultar desde: {allowed}"
        )
        if source is not None and source.last_error_message:
            st.text(
                f"Último error, {moment(source.last_error_at, 'sin fecha')}: "
                f"{error_label(source.last_error_kind)}. {source.last_error_message}"
            )
        if state.suspended:
            st.text(f"Motivo de la suspensión: {state.suspended}")
        if demo:
            st.caption("Los datos de demostración solo se cargan a mano, en «Producto».")


# --- Errores --------------------------------------------------------------------------


def _errors(
    page: Page,
    definitions: dict[str, TaskDefinition],
    states: dict[str, TaskState],
    sources: list[SourceState],
) -> None:
    timezone = page.settings.timezone

    def row(
        origin: str, situation: str, times: int, last: datetime, kind: str | None, message: str
    ) -> dict[str, object]:
        advice = ERROR_ADVICE.get(ErrorKind(kind)) if kind else None
        return {
            "Origen": origin,
            "Situación": [situation],
            "Error": message,
            "Qué hacer": advice or "Si se repite, mira el registro de la aplicación",
            "Veces": times,
            "Último": local_time(last, timezone),
            "Tipo": error_label(kind),
        }

    def task_situation(key: str) -> str:
        status = states[key].last_status if key in states else None
        if status in FAILED_STATUSES:
            return STILL_FAILING
        return RECOVERED if status == TaskStatus.OK.value else UNKNOWN

    runs = task_runner.recent_errors(page.session, MAX_ERRORS)
    groups: dict[tuple[str, str | None, str], list[datetime]] = {}
    for run in runs:  # de la más reciente a la más antigua
        message = run.message or _status_label(run.status)
        groups.setdefault((run.task_key, run.error_kind, message), []).append(run.started_at)
    titles = {key: definition.title for key, definition in definitions.items()}
    rows = [
        row(
            f"Tarea: {titles.get(key, key)}",
            task_situation(key),
            len(times),
            times[0],
            kind,
            message,
        )
        for (key, kind, message), times in groups.items()
    ]
    # De cada fuente solo se guarda su último error y cuántas veces seguidas ha fallado.
    rows += [
        row(
            f"Fuente: {s.name}",
            STILL_FAILING if s.failing else RECOVERED,
            max(s.source.consecutive_failures, 1),
            s.source.last_error_at,
            s.source.last_error_kind,
            s.source.last_error_message,
        )
        for s in sources
        if s.source is not None and s.source.last_error_at and s.source.last_error_message
    ]
    if not rows:
        st.write("Ninguno en los últimos 30 días.")
        return
    st.caption("Últimos 30 días. Los errores iguales de un mismo origen van en una sola fila.")
    if len(runs) == MAX_ERRORS:
        st.caption(f"Solo se cuentan los {MAX_ERRORS} errores de tareas más recientes.")
    st.dataframe(
        rows,
        hide_index=True,
        column_config={
            "Origen": st.column_config.Column(width=210),
            "Situación": state_column("Situación", ERROR_COLORS),
            "Error": st.column_config.Column(width=230),
            "Qué hacer": st.column_config.Column(width=270),
        },
    )


# --- Capital --------------------------------------------------------------------------


def _capital(page: Page, status: CapitalStatus) -> None:
    limits = status.limits

    def shown(minor: int | None, empty: str = "Sin límite") -> str:
        return empty if minor is None else money(minor, BASE_CURRENCY)

    with st.container(border=True):
        row = st.container(horizontal=True, gap="large")
        for name, value in (
            ("Presupuesto", shown(limits.total_budget_minor, "Sin definir")),
            ("Reserva", shown(limits.reserve_minor)),
            ("Comprometido", shown(status.committed_minor)),
            ("Disponible", shown(status.available_minor, "Sin definir")),
        ):
            row.metric(name, value, width="content")
        st.caption(
            "Disponible es el presupuesto menos lo comprometido y la reserva. "
            + (
                "Cuenta solo las compras simuladas."
                if page.settings.simulation_mode
                else "Cuenta solo las compras reales."
            )
        )
        if status.other_currencies:
            st.caption(f"No incluye lo comprometido en {', '.join(status.other_currencies)}.")
    units = limits.max_units_per_product
    rows = {
        "Máximo por operación": shown(limits.max_per_operation_minor),
        "Máximo comprometido": shown(limits.max_committed_minor),
        "Máximo de unidades por producto": "Sin límite" if units is None else str(units),
        "Beneficio mínimo por unidad (solo avisa)": shown(limits.min_profit_minor),
        "Confianza mínima (solo avisa)": label(limits.min_confidence)
        if limits.min_confidence
        else "Sin límite",
    }
    st.dataframe([{"Límite": k, "Valor": v} for k, v in rows.items()], hide_index=True)
    if (limits.total_budget_minor, limits.reserve_minor) == (
        PROJECT_BUDGET.total_budget_minor,
        PROJECT_BUDGET.reserve_minor,
    ):
        st.caption(
            "Reparto del plan del proyecto. La reserva reúne 80 € de desarrollo, 70 € de reserva "
            "y 50 € sin comprometer: quedan 300 € para compras."
        )
    st.caption("Se cambian en el archivo .env con las variables CAPITAL__*.")


# --- Copias de seguridad --------------------------------------------------------------


def _backups(page: Page) -> None:
    if on_community_cloud():
        st.write("En la app publicada no se guardan copias: sus datos se pierden al reiniciarse.")
        return
    try:
        path = sqlite_path_from_url(page.settings.database_url)
    except BackupError as exc:
        st.info(str(exc))
        return
    found = list_daily_backups(path)
    st.write(
        f"El worker hace una copia al día y conserva las {page.settings.backup_keep} últimas. "
        "También puedes hacerla ahora con la tarea «Copia de seguridad»."
    )
    if not found:
        st.info("Todavía no hay ninguna copia automática.")
        return
    st.dataframe(
        [
            {
                "Copia": copy.name,
                "Fecha": local_time(
                    datetime.fromtimestamp(stat.st_mtime, UTC), page.settings.timezone
                ),
                "Tamaño (KB)": stat.st_size // 1024,
            }
            for copy in found
            for stat in (copy.stat(),)
        ],
        hide_index=True,
    )
    st.caption(
        f"Están en {found[0].parent}. Si el disco se estropea se pierden también: descarga una de "
        "vez en cuando y guárdala en otro sitio. No llevan los precios de StockX, porque sus "
        "condiciones no permiten archivarlos."
    )
    st.download_button(
        "Descargar la última copia",
        found[0].read_bytes,  # se lee al pulsar, no en cada visita
        found[0].name,
        "application/vnd.sqlite3",
        icon=":material/download:",
        on_click="ignore",
        key="download_backup",
    )
    st.caption("Para restaurarla, sigue los pasos de «Copias de seguridad» del README.")
