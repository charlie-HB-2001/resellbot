"""Resumen: capital, existencias, beneficio realizado y, aparte, el estimado."""

from __future__ import annotations

import streamlit as st

from app.application import inventory, opportunities, products
from app.application.capital import capital_status
from app.application.summary import (
    estimated_stock_profit,
    pending_sales_profit,
    upcoming_drops,
)
from app.dashboard.common import Page, recommendation_text
from app.dashboard.formatting import label, local_time, money
from app.domain.money import BASE_CURRENCY

RECENT = 5


def render(page: Page) -> None:
    _capital(page)
    _realized(page)
    _estimated(page)
    left, right = st.columns(2)
    with left:
        _recent_opportunities(page)
    with right:
        _next_drops(page)


def _capital(page: Page) -> None:
    status = capital_status(
        page.session, page.settings.capital, simulation=page.settings.simulation_mode
    )
    if status.integrity_error:
        st.error(status.integrity_error)
    available = status.available_minor
    totals = inventory.inventory_summary(page.session, simulation=page.settings.simulation_mode)
    columns = st.columns(3)
    columns[0].metric(
        "Capital disponible",
        "Sin presupuesto" if available is None else money(available, BASE_CURRENCY),
        help="Presupuesto total - capital comprometido - reserva",
    )
    columns[1].metric(
        "Capital comprometido",
        money(status.committed_minor, BASE_CURRENCY),
        help="Pedidos en camino, stock y ventas sin cobrar, a precio de coste",
    )
    columns[2].metric("Unidades en stock", sum(t.units_in_stock for t in totals))
    if available is None:
        st.caption("Configura CAPITAL__TOTAL_BUDGET_MINOR para calcular el capital disponible.")
    if status.other_currencies:
        st.caption(f"No incluye lo comprometido en {', '.join(status.other_currencies)}.")


def _realized(page: Page) -> None:
    simulation = page.settings.simulation_mode
    totals = inventory.inventory_summary(page.session, simulation=simulation)
    pending = pending_sales_profit(page.session, simulation=simulation)
    with st.container(border=True):
        st.subheader("Beneficio realizado")
        st.caption("Solo ventas completadas y cobradas.")
        if not totals:
            st.write("Todavía no hay ventas cobradas.")
        for total in totals:
            columns = st.columns(2)
            columns[0].metric(
                f"Realizado ({total.currency})",
                money(total.realized_profit_minor, total.currency),
            )
            if total.currency in pending:
                columns[1].metric(
                    f"Vendido, sin cobrar ({total.currency})",
                    money(pending[total.currency], total.currency),
                )


def _estimated(page: Page) -> None:
    estimated = estimated_stock_profit(page.session, simulation=page.settings.simulation_mode)
    with st.container(border=True):
        st.subheader("Beneficio estimado")
        st.caption("Stock sin vender. Es una estimación, no dinero ganado: puede no cumplirse.")
        if not estimated.units:
            st.write("Sin unidades con una estimación calculada.")
        else:
            st.metric(
                f"Estimado de {estimated.units} unidades",
                money(estimated.profit_minor, BASE_CURRENCY),
            )
            st.caption(
                "Cálculo más antiguo usado: "
                + local_time(estimated.oldest_calculation, page.settings.timezone)
            )
        if estimated.units_without_estimate:
            st.caption(f"{estimated.units_without_estimate} unidades sin estimación, no incluidas.")
        if estimated.uses_demo_data:
            st.warning("Incluye DATOS FICTICIOS de demostración.")


def _recent_opportunities(page: Page) -> None:
    st.subheader("Oportunidades recientes")
    found = opportunities.list_opportunities(page.session)
    found.sort(key=lambda o: o.calculated_at, reverse=True)
    if not found:
        st.info("No hay oportunidades abiertas. Calcula una en «Oportunidades».")
        return
    st.dataframe(
        [
            {
                "Producto": products.variant_label(o.variant),
                "Resultado": recommendation_text(o),
                "Puntuación": o.score,
                "Beneficio estimado": money(o.estimated_profit_minor, o.currency),
                "Datos": "FICTICIOS" if o.uses_demo_data else "Reales",
            }
            for o in found[:RECENT]
        ],
        hide_index=True,
    )


def _next_drops(page: Page) -> None:
    st.subheader("Próximos lanzamientos")
    found = upcoming_drops(page.session)
    if not found:
        st.info("No hay lanzamientos próximos con fecha.")
        return
    st.dataframe(
        [
            {
                "Producto": f"{d.product.brand} {d.product.name}",
                "Fecha": local_time(d.release_at, page.settings.timezone),
                "Estado": label(d.release_status),
                "Precio oficial": money(d.retail_price_minor, d.currency),
            }
            for d in found[:RECENT]
        ],
        hide_index=True,
    )
