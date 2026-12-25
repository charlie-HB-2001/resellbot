"""Resumen: capital, beneficio realizado y, aparte, el estimado; lo pendiente y los datos."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import streamlit as st

from app.application import drops, flags, inventory, opportunities, products
from app.application.attention import attention_items
from app.application.capital import capital_status
from app.application.inventory import CurrencySummary
from app.application.market_data import price_ages
from app.application.summary import (
    estimated_stock_profit,
    pending_sales_profit,
    upcoming_drops,
)
from app.dashboard.cards import show_cards, variant_card
from app.dashboard.common import Page, open_form
from app.dashboard.components import page_link
from app.dashboard.first_steps import show_next_step
from app.dashboard.formatting import local_time, money
from app.dashboard.views import product
from app.domain.models import OpportunityStatus, ReleaseStatus, SourceType, is_confirmed_release
from app.domain.money import BASE_CURRENCY

MAX_ROWS = 5
# Un nombre largo no debe empujar fuera de la vista las demás columnas.
NARROW_PRODUCT = {"Producto": st.column_config.Column(width=180)}


def render(page: Page) -> None:
    totals = inventory.inventory_summary(page.session, simulation=page.settings.simulation_mode)
    if page.simple:
        _simple(page, totals)
        return
    _account(page, totals)
    _attention(page)
    _quick_actions(page)
    _results(page, totals)
    left, right = st.columns(2, gap="medium")
    with left:
        _opportunities_to_review(page)
    with right:
        _confirmed_drops(page)
    _data_quality(page)


def _simple(page: Page, totals: list[CurrencySummary]) -> None:
    show_next_step(page)
    _attention(page)
    _account(page, totals)
    _pending(page)
    _quick_actions(page)
    _opportunities_to_review(page)


def _units(count: int) -> str:
    return "1 unidad" if count == 1 else f"{count} unidades"


def _account(page: Page, totals: list[CurrencySummary]) -> None:
    status = capital_status(
        page.session, page.settings.capital, simulation=page.settings.simulation_mode
    )
    if status.integrity_error:
        st.error(status.integrity_error)
    available = status.available_minor
    # Dos filas de dos: con cuatro en una fila, una pantalla de portátil corta los importes.
    columns = (*st.columns(2), *st.columns(2))
    cards = [
        column.container(border=True, height="stretch", key=f"card_{number}")
        for number, column in enumerate(columns)
    ]
    with cards[0]:
        st.metric(
            "Puedes gastar" if page.simple else "Capital disponible",
            "Sin definir" if available is None else money(available, BASE_CURRENCY),
        )
        st.caption(
            (
                "Sin presupuesto."
                if page.simple
                else "Configura CAPITAL__TOTAL_BUDGET_MINOR para calcularlo."
            )
            if available is None
            else "Presupuesto menos lo comprometido y la reserva."
        )
    with cards[1]:
        st.metric(
            "Tienes invertido" if page.simple else "Capital comprometido",
            money(status.committed_minor, BASE_CURRENCY),
        )
        st.caption("Pedidos en camino, stock y ventas sin cobrar, a precio de coste.")
        if status.other_currencies:
            st.caption(f"No incluye lo comprometido en {', '.join(status.other_currencies)}.")
    with cards[2]:
        name = "Has ganado" if page.simple else "Beneficio realizado"
        if not totals:
            st.metric(name, "Sin ventas")
        for total in totals:
            st.metric(
                name if len(totals) == 1 else f"{name} ({total.currency})",
                money(total.realized_profit_minor, total.currency),
            )
        st.caption("Solo ventas completadas y cobradas.")
    with cards[3]:
        st.metric("Unidades en stock", sum(t.units_in_stock for t in totals))
        st.caption("Recibidas y sin vender.")


def _attention(page: Page) -> None:
    """Solo aparece si hay algo parado que depende del usuario."""
    items = attention_items(page.session, page.settings, datetime.now(UTC))
    if not items:
        return
    with st.container(border=True):
        st.markdown("**Pendiente de ti**")
        for item in items:
            st.write(f"- {item.text}")
        for title in dict.fromkeys(item.page for item in items):
            page_link(page, title)


def _quick_actions(page: Page) -> None:
    catalog = products.list_products(page.session)
    has_variants = any(p.variants for p in catalog)
    st.subheader("Acciones rápidas")
    row = st.container(horizontal=True, key="quick_actions")
    if row.button("Añadir producto", icon=":material/add:", key="go_product"):
        st.session_state[product.TABS] = product.ADD_DATA
        open_form(
            page,
            "Producto",
            "product_expander",
            "El formulario ya está abierto en la pestaña «Añadir datos».",
        )
    if not page.simple and row.button("Importar CSV", icon=":material/upload_file:", key="go_csv"):
        st.session_state[product.TABS] = product.ADD_DATA
        open_form(
            page,
            "Producto",
            "csv_expander",
            "Sube el archivo en la pestaña «Añadir datos», en «Importar un CSV».",
        )
    if row.button(
        "Registrar compra",
        icon=":material/receipt_long:",
        key="go_purchase",
        disabled=not has_variants,
    ):
        open_form(page, "Operaciones", "purchase_expander")
    if not page.simple and row.button(
        "Añadir lanzamiento", icon=":material/event:", key="go_drop", disabled=not catalog
    ):
        # Un lanzamiento necesita una fuente: sin ninguna, se empieza por crearla.
        has_sources = bool(drops.list_sources(page.session))
        open_form(page, "Lanzamientos", "drop_expander" if has_sources else "source_expander")
    if not catalog:
        st.caption("Empieza por añadir un producto: lo demás lo necesita.")
    elif not has_variants:
        st.caption("Para registrar una compra, añade antes un producto con su talla en «Producto».")


def _results(page: Page, totals: list[CurrencySummary]) -> None:
    st.subheader("Resultado financiero")
    simulation = page.settings.simulation_mode
    left, right = st.columns(2, gap="medium")
    with left.container(border=True, height="stretch"):
        _realized(totals, simulation=simulation)
    with right.container(border=True, height="stretch"):
        _estimated(page)
    _pending(page)


def _pending(page: Page) -> None:
    pending = pending_sales_profit(page.session, simulation=page.settings.simulation_mode)
    if pending:
        with st.container(border=True):
            st.markdown("**Vendido, pendiente de cobro**")
            for currency, profit in pending.items():
                st.write(f"Beneficio cuando se cobre: {money(profit, currency)}")
            st.caption("No está sumado en lo realizado.")


def _realized(totals: list[CurrencySummary], *, simulation: bool) -> None:
    st.markdown("**Realizado**")
    if not totals:
        st.write("Todavía no hay ventas cobradas.")
        return
    st.badge(
        "COBRADO (SIMULADO)" if simulation else "COBRADO", icon=":material/check:", color="green"
    )
    for total in totals:
        row = st.container(horizontal=True, gap="medium")
        row.metric(
            f"Beneficio ({total.currency})",
            money(total.realized_profit_minor, total.currency),
            width="content",
        )
        row.metric(
            f"Ingresos netos ({total.currency})",
            money(total.realized_revenue_minor, total.currency),
            width="content",
        )


def _estimated(page: Page) -> None:
    estimated = estimated_stock_profit(page.session, simulation=page.settings.simulation_mode)
    st.markdown("**Estimado**")
    st.badge("NO REALIZADO", icon=":material/hourglass_empty:", color="yellow")
    if estimated.units:
        # Sin st.metric a propósito: no debe parecerse al dinero cobrado.
        st.write(
            f"Beneficio estimado de {_units(estimated.units)}: "
            f"{money(estimated.profit_minor, BASE_CURRENCY)}"
        )
        st.caption(
            "Cálculo más antiguo usado: "
            + local_time(estimated.oldest_calculation, page.settings.timezone)
        )
    else:
        st.write("No hay unidades en stock con una estimación calculada.")
    if estimated.units_without_estimate:
        st.caption(f"Sin estimación, no incluidas: {_units(estimated.units_without_estimate)}.")
    if estimated.uses_demo_data:
        st.warning("Incluye DATOS FICTICIOS de demostración.")
    st.caption("Es una previsión sobre el stock sin vender: puede no cumplirse.")


def _opportunities_to_review(page: Page) -> None:
    st.subheader("Oportunidades por revisar")
    open_ones = opportunities.list_opportunities(page.session)
    found = [o for o in open_ones if o.status == OpportunityStatus.REVIEW]
    if found and page.simple:
        show_cards(
            "to_review",
            [
                variant_card(
                    o.id,
                    o.variant,
                    ("Revisar", "green"),
                    [("Beneficio estimado", money(o.estimated_profit_minor, o.currency))],
                    is_demo=o.uses_demo_data,
                )
                for o in found[:MAX_ROWS]
            ],
        )
    elif found:
        st.dataframe(
            [
                {
                    "Producto": products.variant_label(o.variant),
                    "Datos": "FICTICIOS" if o.uses_demo_data else "Reales",
                    "Beneficio estimado": money(o.estimated_profit_minor, o.currency),
                    "Puntuación": o.score,
                }
                for o in found[:MAX_ROWS]
            ],
            hide_index=True,
            column_config=NARROW_PRODUCT,
        )
    else:
        st.info("Ninguna oportunidad pide revisión ahora.")
    notes = []
    if len(found) > MAX_ROWS:
        notes.append(f"Se muestran las {MAX_ROWS} con más puntuación, de {len(found)}.")
    if watching := len(open_ones) - len(found):
        notes.append(f"En seguimiento: {watching}.")
    if notes:
        st.caption(" ".join(notes))
    page_link(page, "Oportunidades")


def _confirmed_drops(page: Page) -> None:
    st.subheader("Próximos lanzamientos")
    upcoming = upcoming_drops(page.session)
    found = [d for d in upcoming if is_confirmed_release(ReleaseStatus(d.release_status))]
    if found:
        st.dataframe(
            [
                {
                    "Producto": f"{d.product.brand} {d.product.name}",
                    "Fecha": drops.release_text(d, page.settings.timezone),
                    "Precio oficial": money(d.retail_price_minor, d.currency),
                }
                for d in found[:MAX_ROWS]
            ],
            hide_index=True,
            column_config=NARROW_PRODUCT,
        )
    else:
        st.info("No hay lanzamientos confirmados con fecha.")
    notes = []
    if len(found) > MAX_ROWS:
        notes.append(f"Se muestran los {MAX_ROWS} más próximos, de {len(found)}.")
    if unconfirmed := len(upcoming) - len(found):
        notes.append(f"Con fecha pero sin confirmar: {unconfirmed}.")
    if notes:
        st.caption(" ".join(notes))
    page_link(page, "Lanzamientos")


def _data_quality(page: Page) -> None:
    session, settings = page.session, page.settings
    days = settings.analysis.sales_window_days
    ages = price_ages(session, datetime.now(UTC) - timedelta(days=days))
    sources = drops.list_sources(session)
    disabled = [s.name for s in sources if not s.enabled]
    # Cargar los datos DEMO también cuenta como consulta, pero no dice nada de los reales.
    consulted = [s for s in sources if s.last_success_at and s.source_type != SourceType.DEMO]
    last_success = max((s.last_success_at for s in consulted), default=None)
    st.subheader("Calidad de los datos")
    with st.container(border=True):
        left, right = st.columns(2, gap="medium")
        with left:
            if ages.recent or ages.older:
                prices = f"{ages.recent} de los últimos {days} días y {ages.older} más antiguos."
            else:
                prices = "ninguno todavía."
            st.markdown(f"**Precios reales:** {prices}")
            if ages.demo:
                st.markdown(f"**Precios DEMO:** {ages.demo}, ficticios. No sirven para decidir.")
            else:
                st.markdown("**Precios DEMO:** ninguno.")
        with right:
            st.markdown(
                f"**Fuentes:** {len(sources) - len(disabled)} activas y "
                f"{len(disabled)} desactivadas."
            )
            if disabled:
                st.text(f"Desactivadas: {', '.join(disabled)}")
            st.markdown(
                "**Última consulta correcta a una fuente real:** "
                + (local_time(last_success, settings.timezone) if last_success else "ninguna.")
            )
            st.markdown(
                "**Tareas automáticas:** en marcha."
                if flags.active_worker(session)
                else "**Tareas automáticas:** detenidas. Puedes ejecutarlas a mano."
            )
        page_link(page, "Fuentes y sistema")
