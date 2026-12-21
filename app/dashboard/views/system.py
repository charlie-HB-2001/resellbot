"""Conectores, tareas programadas, errores, límites y modo de la aplicación."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import streamlit as st

from app.application import drops, flags, task_runner
from app.application.connectors import (
    effective_interval,
    next_allowed_run,
    resume_source,
    suspension_reason,
)
from app.application.tasks import build_tasks
from app.dashboard.common import Page, submit
from app.dashboard.formatting import label, local_time, money
from app.domain.capital import PROJECT_BUDGET
from app.domain.errors import error_label
from app.domain.models import TaskStatus
from app.domain.money import BASE_CURRENCY
from app.infrastructure.database.models import Source

TASK_STATUS_LABELS = {
    TaskStatus.RUNNING: "En marcha",
    TaskStatus.OK: "Correcta",
    TaskStatus.FAILED: "Fallida",
    TaskStatus.TIMEOUT: "Tiempo agotado",
    TaskStatus.SKIPPED: "Omitida",
}


def _status_label(value: str | None) -> str:
    return "Nunca ejecutada" if value is None else TASK_STATUS_LABELS[TaskStatus(value)]


def _interval_text(interval: timedelta) -> str:
    minutes = int(interval.total_seconds() // 60)
    if minutes % 1440 == 0:
        return f"{minutes // 1440} días"
    return f"{minutes // 60} h" if minutes % 60 == 0 else f"{minutes} min"


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    running = flags.active_worker(session) is not None
    paused = flags.is_paused(session)
    columns = st.columns(4)
    columns[0].metric("Modo", "Simulación" if settings.simulation_mode else "Real")
    columns[1].metric("Programador", "En marcha" if running else "Detenido")
    columns[2].metric("Tareas no críticas", "En pausa" if paused else "Activas")
    columns[3].metric("Telegram", "Configurado" if settings.telegram_enabled else "Desactivado")
    if not running:
        st.info(
            "Las tareas no se ejecutan solas mientras el programador está detenido. Arráncalo en "
            "tu equipo con: python scripts/run_worker.py. Aquí puedes ejecutarlas a mano."
        )
    _telegram_block(page)
    _tasks(page, paused)
    _sources(page)
    _errors(page)
    _limits(page)


def _telegram_block(page: Page) -> None:
    reason = flags.telegram_block(page.session)
    if reason is None:
        return
    st.error(
        f"{reason}. No se enviarán avisos ni se leerán comandos. Revisa el token, el chat y que "
        "no hayas bloqueado al bot."
    )
    if st.button("Volver a usar Telegram", key="resume_telegram"):

        def resume() -> str:
            flags.unblock_telegram(page.session)
            return "Telegram reactivado: se probará en el próximo envío."

        submit(page.session, resume)


def _tasks(page: Page, paused: bool) -> None:
    st.subheader("Tareas")
    session, timezone = page.session, page.settings.timezone
    try:
        definitions = build_tasks(page.services())
    except ValueError as exc:
        st.error(str(exc))
        return
    states = {s.key: s for s in task_runner.list_states(session, definitions)}
    st.dataframe(
        [
            {
                "Tarea": definition.title,
                "Frecuencia": _interval_text(definition.interval)
                if definition.interval
                else f"A las {definition.daily_at:%H:%M}",
                "Situación": "En pausa"
                if states[key].paused or (paused and not definition.critical)
                else "Activa",
                "Crítica": "Sí" if definition.critical else "No",
                "Última ejecución": local_time(states[key].last_started_at, timezone)
                if states[key].last_started_at
                else "Nunca",
                "Resultado": _status_label(states[key].last_status),
                "Detalle": states[key].last_message or "",
                "Próximo intento": local_time(states[key].next_run_at, timezone)
                if states[key].next_run_at
                else "Sin programar",
            }
            for key, definition in definitions.items()
        ],
        hide_index=True,
    )
    left, right = st.columns([3, 1], vertical_alignment="bottom")
    key = left.selectbox(
        "Tarea", list(definitions), format_func=lambda k: definitions[k].title, key="task"
    )
    if right.button("Ejecutar ahora", key="run_task"):
        with st.spinner("Ejecutando..."):
            outcome = task_runner.run_task(page.sessions, definitions[key])
        text = f"{definitions[key].title}: {outcome.message}"
        if outcome.status in (TaskStatus.OK, TaskStatus.SKIPPED):
            st.session_state["flash"] = text
            st.rerun()
        st.error(text)
    one, everything = st.columns(2)
    task_paused = states[key].paused
    if one.button("Reanudar esta tarea" if task_paused else "Pausar esta tarea", key="pause_task"):

        def toggle_task() -> str:
            task_runner.set_task_paused(session, key, not task_paused)
            return f"{definitions[key].title}: {'reanudada' if task_paused else 'en pausa'}."

        submit(session, toggle_task)
    if everything.button(
        "Reanudar las tareas no críticas" if paused else "Pausar las tareas no críticas",
        key="pause_all",
    ):

        def toggle_all() -> str:
            flags.set_paused(session, not paused)
            return "Tareas reanudadas." if paused else "Tareas no críticas en pausa."

        submit(session, toggle_all)


def _sources(page: Page) -> None:
    st.subheader("Fuentes y conectores")
    timezone = page.settings.timezone
    connectors = {c.info.source_name.lower(): c.info for c in page.services().connectors.values()}
    minutes = page.settings.connector_intervals_minutes
    rows, now = [], datetime.now(UTC)
    for source in drops.list_sources(page.session):
        info = connectors.pop(source.name.lower(), None)
        interval = following = None
        if info is not None:
            configured = minutes.get(info.key)
            interval = effective_interval(
                info, timedelta(minutes=configured) if configured else None
            )
            following = next_allowed_run(source, interval)
        failing = source.last_error_at is not None and (
            source.last_success_at is None or source.last_error_at > source.last_success_at
        )
        suspended = suspension_reason(source, now)
        rows.append(
            {
                "Fuente": source.name,
                "Tipo": label(source.source_type),
                "Estado": "Desactivada"
                if not source.enabled
                else "Suspendida"
                if suspended
                else "Con errores"
                if failing
                else "Correcta"
                if info
                else "Entrada manual",
                "Última consulta correcta": local_time(source.last_success_at, timezone)
                if source.last_success_at
                else "Nunca",
                "Frecuencia mínima": _interval_text(interval) if interval else "—",
                "Se puede consultar desde": local_time(following, timezone) if following else "—",
                "Último error": source.last_error_message or "Ninguno",
                "Tipo de error": error_label(source.last_error_kind)
                if source.last_error_message
                else "—",
                "Fecha del error": local_time(source.last_error_at, timezone)
                if source.last_error_at
                else "—",
            }
        )
        if suspended:
            _suspended(page, source, suspended)
        elif failing:
            st.error(f"{source.name}: {source.last_error_message}")
    rows += [
        {
            "Fuente": info.source_name,
            "Tipo": label(info.source_type.value),
            "Estado": "Sin usar",
            "Última consulta correcta": "Nunca",
            "Frecuencia mínima": _interval_text(info.min_interval),
            "Se puede consultar desde": "Ahora",
            "Último error": "Ninguno",
            "Tipo de error": "—",
            "Fecha del error": "—",
        }
        for info in connectors.values()
    ]
    st.dataframe(rows, hide_index=True)
    st.caption("Los datos de demostración solo se cargan a mano, en «Producto».")


def _suspended(page: Page, source: Source, reason: str) -> None:
    st.error(f"{source.name}. {reason}")
    if st.button(f"Reactivar {source.name}", key=f"resume_source_{source.id}"):

        def resume() -> str:
            resume_source(page.session, source.id)
            return f"{source.name}: reactivada."

        submit(page.session, resume)


def _errors(page: Page) -> None:
    st.subheader("Errores recientes de las tareas")
    errors = task_runner.recent_errors(page.session)
    if not errors:
        st.write("Ninguno en los últimos 30 días.")
        return
    st.dataframe(
        [
            {
                "Fecha": local_time(run.started_at, page.settings.timezone),
                "Tarea": run.task_key,
                "Resultado": _status_label(run.status),
                "Tipo": error_label(run.error_kind),
                "Error": run.message,
            }
            for run in errors
        ],
        hide_index=True,
    )


def _limits(page: Page) -> None:
    st.subheader("Límites de capital")
    limits = page.settings.capital

    def shown(minor: int | None) -> str:
        return "Sin límite" if minor is None else money(minor, BASE_CURRENCY)

    units = limits.max_units_per_product
    rows = {
        "Presupuesto total": "Sin configurar"
        if limits.total_budget_minor is None
        else money(limits.total_budget_minor, BASE_CURRENCY),
        "Reserva intocable": money(limits.reserve_minor, BASE_CURRENCY),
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
