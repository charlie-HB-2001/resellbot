"""Cabecera común: qué página es, en qué modo se trabaja y de dónde salen los datos."""

from __future__ import annotations

from zoneinfo import ZoneInfo

import streamlit as st
from sqlalchemy.orm import Session
from streamlit.delta_generator import DeltaGenerator

from app.application.market_data import DataOrigin, data_status
from app.dashboard.formatting import local_time

ORIGINS = (
    (DataOrigin.DEMO, "DEMO", "yellow", "Datos ficticios de demostración"),
    (DataOrigin.MANUAL, "MANUAL/CSV", "gray", "Precios escritos a mano o importados de un CSV"),
    (DataOrigin.CONNECTOR, "CONECTOR", "blue", "Precios consultados por un conector"),
)


def _shoe(layer: str, picture: str) -> str:
    return f'<div class="shoe {layer}"><img src="app/static/zapatillas/{picture}" alt=""></div>'


def show_header(
    title: str, purpose: str, picture: str, *, simulation: bool, cloud: bool, brief: bool = False
) -> DeltaGenerator:
    """Devuelve la fila de estado, que se completa cuando la base de datos está comprobada.

    ``brief`` deja solo la etiqueta del modo: es para las páginas que se abren a trabajar, donde
    lo útil debe quedar a la vista. ``picture`` es la zapatilla de la página.
    """
    with st.container(key="page_header_brief" if brief else "page_header"):
        st.html(_shoe("shoe-far", picture) + _shoe("shoe-near", picture))
        st.title(title)
        st.write(purpose)
        status = st.container(horizontal=True, vertical_alignment="center")
    st.html(_shoe("shoe-page", picture))
    if simulation:
        status.badge("**SIMULACIÓN**", icon=":material/science:", color="yellow")
    else:
        status.badge("MODO REAL", color="blue")
    if cloud:
        st.warning(
            "Esta es la app publicada: lo que guardes se pierde cuando se reinicia y no hay "
            "tareas automáticas. Úsala solo para probar, sin datos reales. Para llevar tus "
            "compras y ventas, abre ResellBot en tu equipo.",
            icon=":material/cloud_off:",
        )
    elif brief:
        pass
    elif simulation:
        st.caption(
            "Lo que registres se guarda como simulado, aparte de lo real. Para registrar "
            "operaciones reales, cámbialo en «Ajustes»."
        )
    else:
        st.caption("Anotas a mano tus compras y ventas. ResellBot nunca compra ni vende.")
    return status


def show_data_status(row: DeltaGenerator, session: Session, timezone: ZoneInfo) -> None:
    status = data_status(session)
    if not status.origins:
        row.badge("SIN DATOS", color="gray", help="Todavía no hay ningún precio guardado")
        row.caption("Precios: sin actualizar", width="content")
        return
    for origin, text, color, explanation in ORIGINS:
        if origin in status.origins:
            row.badge(text, color=color, help=explanation)
    last = status.last_recorded_at
    when = local_time(last, timezone) if last else "Desconocido"
    row.caption(f"Último precio guardado: {when}", width="content")
