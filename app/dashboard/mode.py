"""Modo sencillo o Pro: cambia cuánto se enseña, nunca los cálculos ni los datos."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from streamlit.navigation.page import StreamlitPage

from app.application.flags import get_flag, set_flag
from app.dashboard.guide_content import GUIDE, PAGES, show_page_guide

FLAG = "panel_mode"
SWITCH = "mode_switch"


class Mode(StrEnum):
    SIMPLE = "simple"
    PRO = "pro"


LABELS = {Mode.SIMPLE: "Sencillo", Mode.PRO: "Pro"}


def current_mode(sessions: sessionmaker[Session]) -> Mode:
    """El último elegido. La primera vez, el sencillo."""
    if FLAG not in st.session_state:
        try:
            with sessions() as session:
                saved = get_flag(session, FLAG)
        except SQLAlchemyError:  # base sin actualizar: la página lo explica después
            return Mode.SIMPLE
        st.session_state[FLAG] = Mode.PRO.value if saved == Mode.PRO else Mode.SIMPLE.value
    return Mode(st.session_state[FLAG])


def _change(sessions: sessionmaker[Session]) -> None:
    chosen = Mode(st.session_state[SWITCH])
    st.session_state[FLAG] = chosen.value
    try:
        with sessions() as session:
            set_flag(session, FLAG, chosen.value)
            session.commit()
    except SQLAlchemyError:
        # Sin poder guardarlo, el modo vale mientras la página siga abierta.
        return


def show_switch(
    sessions: sessionmaker[Session],
    section: str,
    title: str,
    pages: Mapping[str, StreamlitPage],
) -> None:
    """La fila de arriba: dónde estás, la ayuda de esta página y el modo."""
    row = st.container(horizontal=True, vertical_alignment="center")
    row.container(key="breadcrumb").caption(f"ResellBot / {section}")
    simple = current_mode(sessions) is Mode.SIMPLE
    if title in PAGES:
        with row.popover("Ayuda", icon=":material/help:", key="page_help"):
            show_page_guide(title, simple=simple)
            st.page_link(pages[GUIDE], label=f"Abrir «{GUIDE}»", icon=":material/menu_book:")
    st.session_state[SWITCH] = current_mode(sessions).value
    row.segmented_control(
        "Modo",
        [mode.value for mode in Mode],
        format_func=lambda value: LABELS[Mode(value)],
        required=True,
        key=SWITCH,
        on_change=_change,
        args=(sessions,),
        label_visibility="collapsed",
        help="Sencillo enseña lo esencial. Pro, todo el detalle. Los datos son los mismos.",
    )
