"""Acceso al panel: contraseña opcional y aviso si está expuesto a internet."""

from __future__ import annotations

import hmac
import time
from urllib.parse import urlsplit

import streamlit as st

from app.config import Settings
from app.dashboard.style import LOGO

CLOUD_DOMAIN = ".streamlit.app"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
FAILURE_DELAY_SECONDS = 1.0


def is_local_host(host: str | None) -> bool:
    """``host`` es la cabecera Host; sin ella (pruebas) se considera local."""
    if not host:
        return True
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in LOCAL_HOSTS


def is_cloud_address(address: str | None) -> bool:
    """``address`` es una cabecera Host o una URL completa."""
    if not address:
        return False
    host = urlsplit(address if "://" in address else f"//{address}").hostname
    return (host or "").endswith(CLOUD_DOMAIN)


def on_community_cloud() -> bool:
    """La base de datos de Streamlit Community Cloud se borra al reiniciar la aplicación."""
    return is_cloud_address(st.context.headers.get("Host")) or is_cloud_address(st.context.url)


def is_allowed(settings: Settings) -> bool:
    """Decide si se muestra el panel; si no, explica qué falta."""
    if settings.dashboard_password is not None:
        return _ask_password(settings.dashboard_password.get_secret_value())
    if is_local_host(st.context.headers.get("Host")):
        return True
    message = (
        "Este panel se está abriendo desde fuera de tu equipo y no pide contraseña. "
        "Define DASHBOARD_PASSWORD (ver docs/SEGURIDAD.md)."
    )
    if settings.simulation_mode:
        st.warning(message)
        return True
    st.error(f"{message} En modo real no se muestra nada hasta que lo hagas.")
    return False


def _ask_password(expected: str) -> bool:
    if st.session_state.get("authenticated"):
        return True
    art, entry = st.columns(2, gap="large", vertical_alignment="center")
    art.html('<div class="login-art"></div>')
    entry.image(LOGO)
    with entry.form("login"):
        written = st.text_input("Contraseña", type="password", key="password")
        submitted = st.form_submit_button("Entrar", type="primary")
    if submitted:
        if hmac.compare_digest(written.encode(), expected.encode()):
            st.session_state["authenticated"] = True
            st.rerun()
        time.sleep(FAILURE_DELAY_SECONDS)
        entry.error("Contraseña incorrecta.")
    return False
