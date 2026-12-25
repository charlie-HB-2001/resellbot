"""Botón que envía un mensaje de prueba a Telegram."""

from __future__ import annotations

from uuid import uuid4

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from app.application.notifications import DeliveryOutcome, notify
from app.dashboard.common import Page


def send_test_button(page: Page, row: DeltaGenerator | None = None) -> None:
    if (st if row is None else row).button(
        "Enviar mensaje de prueba",
        icon=":material/send:",
        key="test_telegram",
        help="Envía ahora un mensaje real a tu chat. Cuenta para el máximo de avisos por hora.",
    ):
        _send_test(page)


def _send_test(page: Page) -> None:
    settings = page.settings
    outcome = notify(
        page.session,
        page.services().notifier,
        key=f"test:{uuid4().hex}",
        text="Mensaje de prueba de ResellBot. Telegram funciona.",
        max_per_hour=settings.alert_max_per_hour,
        simulation=settings.simulation_mode,
    )
    if outcome is DeliveryOutcome.SENT:
        st.session_state["flash"] = "Telegram ha aceptado el mensaje. Comprueba que te ha llegado."
        st.rerun()
    if outcome is DeliveryOutcome.BLOCKED:
        st.rerun()  # el motivo y cómo seguir salen en la página
    st.error(
        "No se ha enviado: ya se alcanzó el máximo de avisos por hora."
        if outcome is DeliveryOutcome.RATE_LIMITED
        else "No se ha podido enviar. Comprueba tu conexión y vuelve a probar."
    )
