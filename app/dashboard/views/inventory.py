"""Existencias: unidades, coste, fecha de compra, estado y antigüedad."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from app.application import inventory, products
from app.dashboard.common import Page
from app.dashboard.formatting import label, local_time, money
from app.domain.models import SaleStatus
from app.infrastructure.database.models import InventoryLot


def render(page: Page) -> None:
    simulation = page.settings.simulation_mode
    for total in inventory.inventory_summary(page.session, simulation=simulation):
        columns = st.columns(3)
        columns[0].metric(f"Unidades en stock ({total.currency})", total.units_in_stock)
        columns[1].metric("Coste del stock", money(total.stock_cost_minor, total.currency))
        columns[2].metric("Ventas sin liquidar", total.unsettled_sales)
    lots = inventory.list_lots(page.session, simulation=simulation)
    if not lots:
        st.info("No hay existencias. Registra una compra recibida en «Operaciones».")
        return
    now = datetime.now(UTC)
    st.dataframe(
        [
            {
                "Lote": lot.id,
                "Producto": products.variant_label(lot.variant),
                "Disponibles": lot.quantity_available,
                "Coste por unidad": money(lot.unit_cost_basis_minor, lot.currency),
                "Fecha de compra": local_time(lot.purchase.purchase_at, page.settings.timezone),
                "Antigüedad (días)": (now - lot.purchase.purchase_at).days
                if lot.purchase.purchase_at
                else None,
                "Estado": _status(lot),
                "Condición": label(lot.condition),
            }
            for lot in lots
        ],
        hide_index=True,
    )


def _status(lot: InventoryLot) -> str:
    listed = sum(s.quantity for s in lot.sales if s.status == SaleStatus.LISTED.value)
    return f"Anunciadas: {listed}" if listed else "Sin anunciar"
