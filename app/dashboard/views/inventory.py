"""Existencias: capital inmovilizado, antigüedad y detalle de cada lote."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

import streamlit as st

from app.application import inventory, products
from app.application.inventory import CurrencySummary
from app.dashboard.common import Page, draft_key, open_form
from app.dashboard.formatting import label, local_time, money
from app.dashboard.views import operations
from app.domain.models import SaleStatus
from app.domain.money import Money
from app.infrastructure.database.models import InventoryLot

# Tramos solo para mirar: no aconsejan rebajar ni vender.
OLDEST = "Más de 90 días"
NO_DATE = "Sin fecha de compra"
AGE_LIMITS = ((30, "0–30 días"), (60, "31–60 días"), (90, "61–90 días"))
AGE_BANDS = (*(name for _, name in AGE_LIMITS), OLDEST, NO_DATE)
STATES = ("Con unidades anunciadas", "Con unidades sin anunciar")


class LotOrder(StrEnum):
    AGE = "Más antiguo primero"
    UNIT_COST = "Mayor coste por unidad"
    AVAILABLE = "Más unidades disponibles"


# Valor de cada filtro cuando no filtra.
NO_FILTERS = {
    "lot_brand": [],
    "lot_product": [],
    "lot_size": [],
    "lot_condition": [],
    "lot_age": [],
    "lot_state": None,
}


@dataclass(frozen=True, slots=True)
class Stock:
    """Un lote con lo que se deduce de él para mostrarlo."""

    lot: InventoryLot
    listed: int
    days: int | None

    @property
    def unlisted(self) -> int:
        # Un anuncio no reserva unidades: puede haber más anunciadas que disponibles.
        return max(self.lot.quantity_available - self.listed, 0)

    @property
    def product(self) -> str:
        return f"{self.lot.variant.product.brand} {self.lot.variant.product.name}"

    @property
    def age_band(self) -> str:
        if self.days is None:
            return NO_DATE
        return next((name for limit, name in AGE_LIMITS if self.days <= limit), OLDEST)


def render(page: Page) -> None:
    simulation, now = page.settings.simulation_mode, datetime.now(UTC)
    stock = [
        Stock(
            lot,
            inventory.listed_units(lot),
            (now - lot.purchase.purchase_at).days if lot.purchase.purchase_at else None,
        )
        for lot in inventory.list_lots(page.session, simulation=simulation)
    ]
    _summary(inventory.inventory_summary(page.session, simulation=simulation), stock)
    if not stock:
        _empty(page)
        return
    _ages(stock)
    st.subheader("Lotes")
    found = _toolbar(stock)
    if not found:
        st.info("Ningún lote cumple los filtros.")
        return
    st.caption(
        f"Se muestran {len(found)} de {len(stock)} lotes. "
        f"Unidades: {sum(s.lot.quantity_available for s in found)}. Coste: {_costs(found)}. "
        "Marca una fila para ver su detalle."
    )
    chosen = _table(page, found)
    st.download_button(
        "Descargar estos lotes (CSV)",
        _csv(page, found),
        f"inventario_{'simulado' if simulation else 'real'}_{now:%Y-%m-%d}.csv",
        "text/csv",
        icon=":material/download:",
        on_click="ignore",
    )
    if chosen:
        with st.container(border=True):
            _detail(page, chosen)


def _summary(totals: list[CurrencySummary], stock: list[Stock]) -> None:
    for total in totals:
        own = [s for s in stock if s.lot.currency == total.currency]
        old = [s for s in own if s.age_band == OLDEST]
        with st.container(border=True):
            if len(totals) > 1:
                st.markdown(f"**En {total.currency}**")
            # En fila y sin ancho fijo: si no caben, bajan de línea en vez de cortar el importe.
            row = st.container(horizontal=True, gap="large")
            row.metric("Unidades en stock", total.units_in_stock, width="content")
            row.metric(
                "Coste del stock", money(total.stock_cost_minor, total.currency), width="content"
            )
            row.metric(
                f"Coste con {OLDEST.lower()}",
                money(_cost(old, total.currency), total.currency),
                width="content",
            )
            row.metric("Unidades sin anunciar", sum(s.unlisted for s in own), width="content")
            row.metric(
                "Ventas sin liquidar",
                total.unsettled_sales,
                help="Ventas hechas y sin cobrar. Sus unidades ya no están en stock: se siguen en "
                "«Operaciones», pestaña «Ventas».",
                width="content",
            )


def _empty(page: Page) -> None:
    missing = "No hay existencias. Aparecen al registrar una compra con el estado «Recibida»."
    if any(p.variants for p in products.list_products(page.session)):
        st.info(missing)
        if st.button("Registrar compra", icon=":material/receipt_long:", key="stock_purchase"):
            open_form(page, "Operaciones", "purchase_expander")
    else:
        st.info(f"{missing} Antes hace falta un producto con una variante.")
        if st.button("Ir a Producto", key="stock_product"):
            st.switch_page(page.pages["Producto"])


def _ages(stock: list[Stock]) -> None:
    st.subheader("Antigüedad del stock")
    currencies = sorted({s.lot.currency for s in stock})
    rows = []
    for band in AGE_BANDS:
        own = [s for s in stock if s.age_band == band]
        if band == NO_DATE and not own:
            continue
        rows.append(
            {"Desde la compra": band, "Unidades": sum(s.lot.quantity_available for s in own)}
            | {
                f"Coste ({currency})": money(_cost(own, currency), currency)
                for currency in currencies
            }
        )
    st.dataframe(rows, hide_index=True)
    st.caption("Los tramos solo ordenan la lista. No son un consejo de rebajar ni de vender.")


def _toolbar(stock: list[Stock]) -> list[Stock]:
    active = sum(st.session_state.get(key, empty) != empty for key, empty in NO_FILTERS.items())
    row = st.container(horizontal=True, vertical_alignment="bottom")
    # Con la clave fija, el panel de filtros no se cierra al cambiar el número del título.
    with row.popover(
        f"Filtros ({active})" if active else "Filtros",
        icon=":material/filter_list:",
        key="lot_filters",
    ):
        found, applied = _filtered(stock)
        # Dentro del panel: con él cerrado, Streamlit no entera al navegador y el filtro vuelve.
        st.button(
            "Limpiar filtros",
            icon=":material/filter_list_off:",
            key="clear_lot_filters",
            on_click=lambda: st.session_state.update(NO_FILTERS),
            disabled=not active,
        )
    order = row.selectbox("Ordenar por", list(LotOrder), key="lot_order", width=250)
    if applied:
        st.text(f"Filtros activos: {' · '.join(applied)}")
    return _sorted(found, order)


def _filtered(stock: list[Stock]) -> tuple[list[Stock], list[str]]:
    """Los lotes que cumplen los filtros y el texto de los filtros activos."""
    fields: tuple[tuple[str, str, str, Callable[[Stock], str]], ...] = (
        ("lot_brand", "Marca", "Todas", lambda s: s.lot.variant.product.brand),
        ("lot_product", "Producto", "Todos", lambda s: s.product),
        ("lot_size", "Talla", "Todas", lambda s: s.lot.variant.size),
        ("lot_condition", "Condición", "Todas", lambda s: label(s.lot.condition)),
        ("lot_age", "Antigüedad", "Todas", lambda s: s.age_band),
    )
    columns = st.columns(2)
    found, applied = stock, []
    for index, (key, title, placeholder, value) in enumerate(fields):
        present = {value(s) for s in stock}
        options = [b for b in AGE_BANDS if b in present] if key == "lot_age" else sorted(present)
        # Si lo elegido ya no está en stock, el filtro deja de ofrecerlo.
        if chosen := columns[index % 2].multiselect(
            title, options, placeholder=placeholder, key=key
        ):
            found = [s for s in found if value(s) in chosen]
            applied.append(f"{title}: {', '.join(chosen)}")
    state = columns[1].selectbox(
        "Estado", [None, *STATES], format_func=lambda s: s or "Todos", key="lot_state"
    )
    if state:
        found = [s for s in found if (s.listed if state == STATES[0] else s.unlisted)]
        applied.append(f"Estado: {state.lower()}")
    return found, applied


def _sorted(found: list[Stock], order: LotOrder) -> list[Stock]:
    if order == LotOrder.AVAILABLE:
        return sorted(found, key=lambda s: -s.lot.quantity_available)
    if order == LotOrder.UNIT_COST:  # los importes de monedas distintas no se comparan
        return sorted(found, key=lambda s: (s.lot.currency, -s.lot.unit_cost_basis_minor))
    return sorted(found, key=lambda s: (s.days is None, -(s.days or 0)))


def _cost(stock: list[Stock], currency: str) -> int:
    return inventory.stock_cost([s.lot for s in stock], currency)


def _costs(found: list[Stock]) -> str:
    currencies = sorted({s.lot.currency for s in found})
    return " y ".join(money(_cost(found, currency), currency) for currency in currencies)


def _table(page: Page, found: list[Stock]) -> Stock | None:
    # Streamlit recuerda la posición de la fila marcada: si cambian las filas, se desmarca.
    key = f"lots_{'_'.join(str(s.lot.id) for s in found)}"
    selection = st.dataframe(
        [
            {
                "Producto": products.variant_label(s.lot.variant),
                "Antigüedad": s.age_band,
                "Días": s.days,
                "Disponibles": s.lot.quantity_available,
                "Anunciadas": s.listed,
                "Sin anunciar": s.unlisted,
                "Coste por unidad": _number(s.lot.unit_cost_basis_minor, s.lot.currency),
                "Coste del lote": _number(_cost([s], s.lot.currency), s.lot.currency),
                "Moneda": s.lot.currency,
                "Condición": label(s.lot.condition),
                "Fecha de compra": local_time(s.lot.purchase.purchase_at, page.settings.timezone),
                "Lote": s.lot.id,
            }
            for s in found
        ],
        hide_index=True,
        key=key,
        on_select="rerun",
        selection_mode="single-row",
        column_config={
            "Producto": st.column_config.Column(width=190),
            "Coste por unidad": st.column_config.NumberColumn(format="%.2f"),
            "Coste del lote": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    rows = selection["selection"]["rows"]
    return found[rows[0]] if rows else None


def _number(amount_minor: int, currency: str) -> float:
    return float(Money(amount_minor, currency).to_decimal())


def _csv(page: Page, found: list[Stock]) -> bytes:
    rows = [
        {
            "lote": s.lot.id,
            "compra": s.lot.purchase_id,
            "marca": s.lot.variant.product.brand,
            "producto": s.lot.variant.product.name,
            "talla": s.lot.variant.size,
            "sku": s.lot.variant.sku or "",
            "condicion": label(s.lot.condition),
            "disponibles": s.lot.quantity_available,
            "anunciadas": s.listed,
            "coste_por_unidad": Money(s.lot.unit_cost_basis_minor, s.lot.currency).to_decimal(),
            "coste_del_lote": Money(_cost([s], s.lot.currency), s.lot.currency).to_decimal(),
            "moneda": s.lot.currency,
            "fecha_de_compra": s.lot.purchase.purchase_at.astimezone(
                page.settings.timezone
            ).isoformat(timespec="minutes")
            if s.lot.purchase.purchase_at
            else "",
            "dias_en_stock": "" if s.days is None else s.days,
            "modo": "SIMULADA" if s.lot.purchase.is_simulated else "Real",
        }
        for s in found
    ]
    text = io.StringIO()
    writer = csv.DictWriter(text, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode("utf-8-sig")  # con marca, para que Excel lea las tildes


def _detail(page: Page, chosen: Stock) -> None:
    lot, purchase = chosen.lot, chosen.lot.purchase
    st.subheader(products.variant_label(lot.variant))
    facts = {
        "Lote": str(lot.id),
        "Compra": str(purchase.id),
        "Tienda": purchase.retailer or "Desconocida",
        "Fecha": local_time(purchase.purchase_at, page.settings.timezone),
        "Antigüedad": chosen.age_band,
    }
    st.text(" · ".join(f"{name}: {value}" for name, value in facts.items()))
    sold = sum(s.quantity for s in lot.sales if s.status in inventory.SOLD_STATUSES)
    row = st.container(horizontal=True, gap="large")
    row.metric("Disponibles", lot.quantity_available, width="content")
    row.metric("De ellas, sin anunciar", chosen.unlisted, width="content")
    row.metric("Anunciadas (sin vender)", chosen.listed, width="content")
    row.metric("Vendidas", sold, width="content")
    if chosen.listed > lot.quantity_available:
        st.warning(
            f"Hay anuncios de {chosen.listed} unidades y solo quedan {lot.quantity_available}. "
            "Cancela en «Operaciones» los que sobren."
        )
    if lot.sales:
        st.dataframe(
            [
                {
                    "Venta": sale.id,
                    "Estado": label(sale.status),
                    "Unidades": sale.quantity,
                    "Importe": money(sale.gross_sale_minor, sale.currency),
                    "Liquidada": "Sí" if sale.settled_at else "No",
                }
                for sale in lot.sales
            ],
            hide_index=True,
        )
    actions = st.container(horizontal=True)
    if actions.button("Ver ficha del producto", key="lot_product_sheet"):
        st.switch_page(
            page.pages["Producto"], query_params={"producto": str(lot.variant.product_id)}
        )
    if actions.button("Registrar anuncio o venta", key="lot_sale"):
        st.session_state[operations.TABS] = operations.SALES
        st.session_state.pop(draft_key("sale"), None)
        st.session_state["sale_lot"] = lot.id
        open_form(page, "Operaciones", "sale_expander")
    pending = next(
        (
            s
            for s in lot.sales
            if s.settled_at is None and inventory.SALE_TRANSITIONS[SaleStatus(s.status)]
        ),
        None,
    )
    if pending and actions.button(f"Actualizar la venta {pending.id}", key="lot_update_sale"):
        st.session_state[operations.TABS] = operations.SALES
        st.session_state["move_sale"] = pending.id
        open_form(page, "Operaciones", "sale_update_expander")
