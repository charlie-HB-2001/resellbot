"""Tarifas por marketplace y región: cuáles hay que volver a comprobar, y su efecto."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import streamlit as st

from app.application import fees
from app.application.alerts import is_web_url
from app.config import Settings
from app.dashboard.common import Page, form_expander, submit, texts
from app.dashboard.components import (
    filter_panel,
    list_filters,
    select_row,
    show_active_filters,
    state_column,
)
from app.dashboard.formatting import (
    amount,
    editable_amount,
    local_to_utc,
    money,
    percent_to_basis_points,
)
from app.domain.analysis import is_fee_verified
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import SellingCosts, net_sale_revenue
from app.domain.scoring import percent
from app.infrastructure.database.models import FeeSchedule

# El color acompaña al texto del estado, nunca lo sustituye.
CURRENT, OLD, UNVERIFIED = "Al día", "Antigua", "Sin verificar"
STATE_COLORS = {CURRENT: "green", OLD: "yellow", UNVERIFIED: "orange"}
FORM = "fee_expander"
# Valor de cada filtro cuando no filtra.
NO_FILTERS = {"fees_marketplace": [], "fees_region": [], "fees_currency": []}


def render(page: Page) -> None:
    st.caption(
        "Lo que se queda cada marketplace cuando vendes. Cambia de vez en cuando: compruébalo en "
        "su página oficial y anota cuándo lo hiciste."
    )
    _known(page)
    current = fees.list_fee_schedules(page.session)
    if current:
        _warnings(page, current)
        _list(page, current)
        if not page.simple:
            _preview(current)
    else:
        st.info(
            "No hay tarifas guardadas. Comprueba la comisión en la página oficial de tu "
            "marketplace y anótala aquí abajo."
        )
        st.session_state.setdefault(FORM, True)
    _form(page)


def _known(page: Page) -> None:
    """Las que ya están miradas, para no tener que buscarlas."""
    missing = fees.missing_known_fees(page.session)
    if not missing:
        return
    with st.container(border=True, key="known_fees"):
        st.subheader("Empieza con estas", anchor=False)
        st.caption(
            f"Leídas en su página oficial el {fees.KNOWN_FEES_AT:%d/%m/%Y}, para quien vende desde "
            "España."
        )
        for fee in missing:
            fixed = (
                f" más {money(fee.fixed_fee_minor, BASE_CURRENCY)}" if fee.fixed_fee_minor else ""
            )
            st.markdown(
                f"**{fee.marketplace}: {percent(fee.fee_basis_points)}{fixed}.** {fee.detail} "
                f"[Ver su página]({fee.source_url})"
            )
        if st.button("Añadir estas tarifas", type="primary", key="add_known_fees"):

            def add() -> str:
                return f"Tarifas añadidas: {fees.add_known_fees(page.session)}."

            submit(page.session, add)


def fee_state(fee: FeeSchedule, now: datetime, settings: Settings) -> str:
    """Con el mismo plazo que usa el cálculo de oportunidades."""
    if fee.verified_at is None:
        return UNVERIFIED
    return CURRENT if is_fee_verified(fee.verified_at, now, settings.analysis) else OLD


def _name(fee: FeeSchedule) -> str:
    return f"{fee.marketplace} ({fee.region})"


# --- Lista --------------------------------------------------------------------


def _warnings(page: Page, current: list[FeeSchedule]) -> None:
    now, limit = datetime.now(UTC), page.settings.analysis.fee_max_age_days
    by_state = {
        state: [_name(f) for f in current if fee_state(f, now, page.settings) == state]
        for state in STATE_COLORS
    }
    lines = []
    if old := by_state[OLD]:
        lines.append(f"Comprobadas hace más de {limit} días: {', '.join(old)}.")
    if unverified := by_state[UNVERIFIED]:
        lines.append(f"Sin fecha de comprobación: {', '.join(unverified)}.")
    if lines:
        lines.append("Compruébalas en su página oficial antes de fiarte de un cálculo.")
        with st.container(border=True):
            st.badge("Tarifas por revisar", icon=":material/warning:", color="orange")
            st.text("\n".join(lines))


def _list(page: Page, current: list[FeeSchedule]) -> None:
    now, timezone = datetime.now(UTC), page.settings.timezone
    st.subheader("Tarifas vigentes")
    found = current if page.simple else _filtered(current)
    st.caption(
        f"Se muestran {len(found)} de {len(current)}. Marca una fila para abrir su fuente o "
        "actualizarla."
    )
    if not found:
        st.info("Ninguna tarifa cumple los filtros.")
        return
    chosen = select_row(
        "fee",
        [f.id for f in found],
        [
            {
                "Marketplace": f.marketplace,
                "Región": f.region,
                "Estado": [fee_state(f, now, page.settings)],
                "Comisión": percent(f.fee_basis_points),
                "Comisión fija": money(f.fixed_fee_minor, f.currency),
                "Verificada": f"{f.verified_at.astimezone(timezone):%d/%m/%Y}"
                if f.verified_at
                else "Nunca",
                "Hace": f"{(now - f.verified_at).days} días" if f.verified_at else "—",
                "Fuente": f.source_url if is_web_url(f.source_url) else "",
            }
            for f in found
        ],
        column_config={
            "Estado": state_column("Estado", STATE_COLORS),
            "Fuente": st.column_config.LinkColumn(),
        },
    )
    if chosen is not None:
        _actions(page, next(f for f in found if f.id == chosen))


def _filtered(current: list[FeeSchedule]) -> list[FeeSchedule]:
    with filter_panel("fee_filters", NO_FILTERS):
        found, applied = list_filters(
            current,
            (
                ("fees_marketplace", "Marketplace", "Todos", lambda f: f.marketplace),
                ("fees_region", "Región", "Todas", lambda f: f.region),
                ("fees_currency", "Moneda", "Todas", lambda f: f.currency),
            ),
        )
    show_active_filters(applied)
    return found


def _actions(page: Page, fee: FeeSchedule) -> None:
    with st.container(border=True):
        st.text(_name(fee))
        row = st.container(horizontal=True)
        if is_web_url(fee.source_url):
            row.link_button("Abrir la fuente", fee.source_url, icon=":material/open_in_new:")
        row.button(
            "Actualizar esta tarifa",
            key="update_fee",
            on_click=_fill_form,
            args=(fee,),
            help="Copia sus datos al formulario de más abajo. La fecha queda vacía: ponla cuando "
            "la hayas comprobado.",
        )
        if row.button(
            "Retirar esta tarifa",
            key="retire_fee",
            help="Deja de salir en las listas y comparaciones. Los cálculos ya guardados no "
            "cambian. Para recuperarla, guárdala otra vez.",
        ):

            def retire() -> str:
                fees.retire_fee_schedule(page.session, fee.id)
                return f"Tarifa retirada: {_name(fee)}."

            submit(page.session, retire)
        if not is_web_url(fee.source_url):
            st.caption("No tiene una página de la tarifa que se pueda abrir.")


def _fill_form(fee: FeeSchedule) -> None:
    st.session_state.update(
        {
            FORM: True,
            "fee_marketplace": fee.marketplace,
            "fee_region": fee.region,
            "fee_rate": percent(fee.fee_basis_points).split()[0],
            # El formulario guarda euros: un importe en otra moneda no se copia como si lo fuera.
            "fee_fixed": editable_amount(fee.fixed_fee_minor, fee.currency)
            if fee.currency == BASE_CURRENCY
            else "",
            "fee_verified": None,
            "fee_url": fee.source_url or "",
        }
    )


# --- Venta de ejemplo -----------------------------------------------------------


def _preview(current: list[FeeSchedule]) -> None:
    by_id = {f.id: f for f in current}
    with st.container(border=True):
        st.subheader("Probar una tarifa")
        st.badge("SIMULACIÓN", icon=":material/science:", color="yellow")
        st.caption("Una venta de ejemplo. No se guarda nada ni cambia tus operaciones.")
        left, right = st.columns(2)
        fee = by_id[
            left.selectbox(
                "Tarifa (marketplace y región)",
                list(by_id),
                format_func=texts(by_id, lambda i: _name(by_id[i])),
                key="preview_fee",
            )
        ]
        # La clave lleva la moneda: un importe en euros no pasa a otra moneda.
        price_text = right.text_input(
            f"Precio de venta de ejemplo ({fee.currency})",
            "100",
            key=f"preview_price_{fee.currency}",
        )
        try:
            price = amount(price_text, "Precio de venta de ejemplo", fee.currency)
        except ValueError as exc:
            st.error(str(exc))
            return
        costs = SellingCosts(fee.fee_basis_points, 0, fee.fixed_fee_minor)
        commission = costs.fees_minor(price)
        row = st.container(horizontal=True, gap="large")
        row.metric("Precio de venta", money(price, fee.currency), width="content")
        row.metric("Comisión total", money(commission, fee.currency), width="content")
        row.metric(
            "Te quedaría",
            money(net_sale_revenue(price, commission, 0, 0, 0), fee.currency),
            width="content",
        )
        st.caption(
            f"{percent(fee.fee_basis_points)} del precio más "
            f"{money(fee.fixed_fee_minor, fee.currency)} fijos. Falta restar el envío y lo que te "
            "costó el producto: no es tu beneficio."
        )


# --- Alta -----------------------------------------------------------------------


def _verification_time(day: date | None, settings: Settings) -> datetime | None:
    """Mediodía local, para que sea el mismo día en UTC; nunca en el futuro."""
    noon = local_to_utc(day, time(12), settings.timezone)
    if noon is None or day != datetime.now(settings.timezone).date():
        return noon
    return min(noon, datetime.now(UTC))


def _form(page: Page) -> None:
    session, settings = page.session, page.settings
    with form_expander("Añadir o actualizar una tarifa", FORM), st.form("fee"):
        st.caption(
            "Si ya hay una tarifa de ese marketplace y región, la nueva la sustituye y la "
            "anterior se conserva."
        )
        st.markdown("**Plataforma**")
        left, right = st.columns(2)
        marketplace = left.text_input("Marketplace", key="fee_marketplace")
        region = right.text_input("Región (p. ej. ES)", key="fee_region")
        st.markdown("**Comisión y moneda**")
        left, middle, right = st.columns(3)
        rate = left.text_input("Comisión (%)", key="fee_rate")
        fixed = middle.text_input("Comisión fija (EUR)", "0", key="fee_fixed")
        right.text_input(
            "Moneda",
            BASE_CURRENCY,
            key="fee_currency",
            disabled=True,
            help="Por ahora las tarifas se guardan solo en euros.",
        )
        st.markdown("**Verificación**")
        left, right = st.columns(2)
        verified = left.date_input(
            "Comprobada el (vacía si no)",
            value=None,
            max_value=datetime.now(settings.timezone).date(),
            format="DD/MM/YYYY",
            key="fee_verified",
            help="El día en que lo miraste en la página oficial. Vacía, queda «Sin verificar».",
        )
        url = right.text_input("Página de la tarifa", key="fee_url")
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
                return "Tarifa guardada. Es la vigente para ese marketplace y región."

            submit(session, save_fee)
