"""Tarifas por marketplace y región."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import streamlit as st

from app.application import fees
from app.config import Settings
from app.dashboard.common import Page, submit
from app.dashboard.formatting import amount, local_to_utc, money, percent_to_basis_points
from app.domain.scoring import percent


def _verification_time(day: date | None, settings: Settings) -> datetime | None:
    """Mediodía local, para que sea el mismo día en UTC; nunca en el futuro."""
    noon = local_to_utc(day, time(12), settings.timezone)
    if noon is None or day != datetime.now(settings.timezone).date():
        return noon
    return min(noon, datetime.now(UTC))


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    st.caption(
        "ResellBot no trae ninguna tarifa. Cópialas de la página oficial de cada marketplace "
        "y anota cuándo lo comprobaste."
    )
    current = fees.list_fee_schedules(session)
    if current:
        st.dataframe(
            [
                {
                    "Marketplace": f.marketplace,
                    "Región": f.region,
                    "Comisión": percent(f.fee_basis_points),
                    "Fijo": money(f.fixed_fee_minor, f.currency),
                    "Verificada": f"{f.verified_at.astimezone(settings.timezone):%d/%m/%Y}"
                    if f.verified_at
                    else "Sin verificar",
                    "Fuente": f.source_url,
                }
                for f in current
            ],
            hide_index=True,
            column_config={"Fuente": st.column_config.LinkColumn()},
        )
    else:
        st.info("No hay tarifas guardadas.")
    with st.form("fee"):
        marketplace = st.text_input("Marketplace", key="fee_marketplace")
        region = st.text_input("Región (p. ej. ES)", key="fee_region")
        rate = st.text_input("Comisión (%)", key="fee_rate")
        fixed = st.text_input("Comisión fija (EUR)", "0", key="fee_fixed")
        verified = st.date_input("Comprobada el (vacía si no)", value=None, key="fee_verified")
        url = st.text_input("Página de la tarifa", key="fee_url")
        if st.form_submit_button("Guardar tarifa"):

            def save_fee() -> str:
                fees.create_fee_schedule(
                    session,
                    marketplace=marketplace,
                    region=region,
                    fee_basis_points=percent_to_basis_points(rate, "Comisión"),
                    fixed_fee_minor=amount(fixed, "Comisión fija"),
                    verified_at=_verification_time(verified, settings),
                    source_url=url.strip() or None,
                )
                return "Tarifa guardada. Sustituye a la anterior de ese marketplace y región."

            submit(session, save_fee)
