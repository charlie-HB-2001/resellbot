"""Aviso de versión nueva y botón para actualizar. Solo en el panel del equipo."""

from __future__ import annotations

import streamlit as st
from streamlit.navigation.page import StreamlitPage

from app.config import Settings
from app.dashboard.access import settings_locked
from app.infrastructure.updates import (
    NEWS_URL,
    UpdateWatch,
    can_update,
    is_newer,
    start_update,
)
from app.version import RELEASED, VERSION

FIRST_WAIT_SECONDS = 1.5


@st.cache_resource
def update_watch() -> UpdateWatch:
    return UpdateWatch()


def _newer_version(settings: Settings) -> str | None:
    if not settings.update_check or settings_locked(settings):
        return None
    found = update_watch().latest(FIRST_WAIT_SECONDS)
    return found if found and is_newer(found, VERSION) else None


def show_update_notice(settings: Settings, target: StreamlitPage) -> None:
    if version := _newer_version(settings):
        with st.sidebar.container(key="update_notice"):
            st.info(f"Hay una versión nueva: {version}")
            st.page_link(target, label="Ver cómo actualizar", icon=":material/upgrade:")


def show_version(settings: Settings) -> None:
    """Apartado «Versión» de «Ajustes»."""
    st.write(f"Tienes la **{VERSION}**, del {RELEASED:%d/%m/%Y}.")
    if not settings.update_check:
        st.caption("No se busca si hay versiones nuevas (UPDATE_CHECK=false).")
        return
    version = _newer_version(settings)
    if version is None:
        if update_watch().latest() is None:
            st.caption("Ahora no se puede saber si hay otra más nueva.")
        else:
            st.success("Es la última.")
        if st.button("Volver a comprobar", key="check_update"):
            update_watch().forget()
            st.rerun()
        return
    st.info(f"Hay una versión nueva: **{version}**. [Qué trae]({NEWS_URL})")
    if not can_update():
        st.caption("Para actualizar, vuelve a ejecutar el instalador, o `git pull` si usas git.")
        return
    st.caption(
        "Se abre otra ventana y Windows te pide permiso. Tarda unos minutos: el panel se cierra y "
        "vuelve a abrirse solo. Tus datos, tus claves y tus ajustes se conservan, y antes se hace "
        "una copia de seguridad."
    )
    if st.button("Actualizar", key="update", type="primary", icon=":material/upgrade:"):
        try:
            start_update()
        except OSError:
            st.error("No se ha podido abrir el instalador. Ejecútalo a mano.")
        else:
            st.info("Instalador abierto. Sigue en su ventana y acepta el permiso de Windows.")
