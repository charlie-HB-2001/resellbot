"""Existencias: capital inmovilizado, antigüedad y detalle de cada lote."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

import streamlit as st

from app.application import inventory, products
from app.application.inventory import CurrencySummary
from app.application.price_watches import set_watch, watch_states
from app.application.selling import selling_options
from app.application.stock_prices import StockPrice, StockValue, stock_prices, stock_value
from app.application.summary import latest_estimate
from app.dashboard.cards import show_cards, variant_card
from app.dashboard.common import Page, draft_key, open_form, submit
from app.dashboard.components import (
    download_csv,
    empty_state,
    filter_panel,
    product_button,
    remember,
    select_row,
    show_active_filters,
)
from app.dashboard.formatting import (
    amount,
    decimal_amount,
    editable_amount,
    iso_local,
    label,
    local_time,
    money,
)
from app.dashboard.views import operations, sell
from app.dashboard.views.operation_forms import day_text
from app.domain.models import Condition, SaleStatus, WatchDirection
from app.domain.money import BASE_CURRENCY, MoneyError
from app.domain.scoring import percent
from app.infrastructure.database.models import InventoryLot, Variant

# Tramos solo para mirar: no aconsejan rebajar ni vender.
OLDEST = "Más de 90 días"
NO_DATE = "Sin fecha de compra"
AGE_LIMITS = ((30, "0–30 días"), (60, "31–60 días"), (90, "61–90 días"))
AGE_BANDS = (*(name for _, name in AGE_LIMITS), OLDEST, NO_DATE)
STATES = ("Con unidades anunciadas", "Con unidades sin anunciar")


# Lo que la tabla no enseña en el modo sencillo.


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
    price: StockPrice | None  # a cuánto se vende ahora esa talla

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
    lots = inventory.list_lots(page.session, simulation=simulation)
    prices = stock_prices(page.session, lots, config=page.settings.analysis, now=now)
    stock = [
        Stock(
            lot,
            inventory.listed_units(lot),
            (now - lot.purchase.purchase_at).days if lot.purchase.purchase_at else None,
            prices.get(lot.id),
        )
        for lot in lots
    ]
    totals = inventory.inventory_summary(page.session, simulation=simulation)
    _summary(totals, stock, simple=page.simple)
    if not stock:
        _empty(page)
        return
    _value(page, stock_value(lots, prices))
    if page.simple:
        _simple_list(page, stock)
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
    download_csv(
        "Descargar estos lotes (CSV)",
        f"inventario_{'simulado' if simulation else 'real'}",
        _export(page, found),
    )
    if chosen:
        with st.container(border=True):
            _detail(page, chosen)


def _simple_list(page: Page, stock: list[Stock]) -> None:
    st.caption("Lo más antiguo, primero. Abre una para ver a cuánto venderla.")
    by_id = {s.lot.id: s for s in stock}
    show_cards(
        "lot",
        [
            variant_card(
                s.lot.id,
                s.lot.variant,
                ("Sin anunciar", "orange") if s.unlisted else ("Anunciada", "blue"),
                (
                    ("Unidades", str(s.lot.quantity_available)),
                    ("Coste por unidad", money(s.lot.unit_cost_basis_minor, s.lot.currency)),
                    *([("Se vende por", _price(s))] if s.price else []),
                    ("Días en stock", "Sin fecha" if s.days is None else str(s.days)),
                ),
            )
            for s in _sorted(stock, LotOrder.AGE)
        ],
        lambda chosen: _detail(page, by_id[chosen]),
    )


def _price(stock: Stock) -> str:
    if stock.price is None:
        return "Sin ventas recientes"
    demo = " (DEMO)" if stock.price.is_demo else ""
    return f"{money(stock.price.price_minor, BASE_CURRENCY)}{demo}"


def _value(page: Page, value: StockValue) -> None:
    if not value.units:
        return
    days = page.settings.analysis.sales_window_days
    st.metric("A precio de venta de ahora", money(value.total_minor, BASE_CURRENCY))
    st.caption(
        f"Según la mediana de las ventas de cada talla en los últimos {days} días, antes de "
        f"comisiones y envíos. Unidades contadas: {value.units}. Sin ventas recientes guardadas: "
        f"{value.units_without_price}."
    )


def _summary(totals: list[CurrencySummary], stock: list[Stock], *, simple: bool) -> None:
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
            if not simple:
                row.metric(
                    f"Coste con {OLDEST.lower()}",
                    money(_cost(old, total.currency), total.currency),
                    width="content",
                )
            row.metric("Unidades sin anunciar", sum(s.unlisted for s in own), width="content")
            if simple:
                continue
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
        empty_state(page, f"{missing} Antes hace falta un producto con su talla.", "Producto")
    if st.button("Apuntar lo que ya tengo", icon=":material/playlist_add:", key="stock_list"):
        open_form(page, "Operaciones", "purchase_list_expander")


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
    row = st.container(horizontal=True, vertical_alignment="bottom")
    with filter_panel("lot_filters", NO_FILTERS, row):
        found, applied = _filtered(stock)
    order = row.selectbox("Ordenar por", list(LotOrder), key="lot_order", width=250)
    remember("lot_order")
    show_active_filters(applied)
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
    only_euros = all(s.lot.currency == BASE_CURRENCY for s in found)
    number_format = "euro" if only_euros else "localized"  # con varias, la moneda va en su columna
    chosen = select_row(
        "lot",
        [s.lot.id for s in found],
        [
            {
                "Producto": products.variant_label(s.lot.variant),
                "Antigüedad": s.age_band,
                "Días": s.days,
                "Disponibles": s.lot.quantity_available,
                "Anunciadas": s.listed,
                "Sin anunciar": s.unlisted,
                "Coste por unidad": decimal_amount(s.lot.unit_cost_basis_minor, s.lot.currency),
                "Coste del lote": decimal_amount(_cost([s], s.lot.currency), s.lot.currency),
                "Se vende por": _price(s),
                "Moneda": s.lot.currency,
                "Condición": label(s.lot.condition),
                "Fecha de compra": local_time(s.lot.purchase.purchase_at, page.settings.timezone),
                "Lote": s.lot.id,
            }
            for s in found
        ],
        column_config={
            "Producto": st.column_config.Column(width=190),
            "Coste por unidad": st.column_config.NumberColumn(format=number_format),
            "Coste del lote": st.column_config.NumberColumn(format=number_format),
        },
    )
    return next((s for s in found if s.lot.id == chosen), None)


def _export(page: Page, found: list[Stock]) -> list[dict[str, object]]:
    return [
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
            "coste_por_unidad": decimal_amount(s.lot.unit_cost_basis_minor, s.lot.currency),
            "coste_del_lote": decimal_amount(_cost([s], s.lot.currency), s.lot.currency),
            "se_vende_por": decimal_amount(s.price.price_minor, BASE_CURRENCY)
            if s.price and not s.price.is_demo
            else "",
            "moneda": s.lot.currency,
            "fecha_de_compra": iso_local(s.lot.purchase.purchase_at, page.settings.timezone),
            "dias_en_stock": "" if s.days is None else s.days,
            "modo": "SIMULADA" if s.lot.purchase.is_simulated else "Real",
        }
        for s in found
    ]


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
    if purchase.return_by_at:
        facts["Se puede devolver hasta"] = day_text(purchase.return_by_at, page.settings)
    if page.simple:
        del facts["Lote"], facts["Compra"]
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
    if lot.quantity_available:
        _selling_price(page, chosen)
        if lot.condition == Condition.NEW and lot.currency == BASE_CURRENCY:  # lo que se vigila
            _sale_watch(page, lot.variant)
    actions = st.container(horizontal=True)
    product_button(page, lot.variant.product_id, "lot_product_sheet", actions)
    if (
        lot.quantity_available
        and lot.currency == BASE_CURRENCY
        and actions.button("Preparar el anuncio", icon=":material/storefront:", key="lot_ad")
    ):
        sell.open_for_lot(page, lot)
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


def _sale_watch(page: Page, variant: Variant) -> None:
    """El mismo aviso que en la ficha del producto, a mano donde se decide cuándo vender."""
    saved = next(
        (
            s.watch.target_minor
            for s in watch_states(page.session, datetime.now(UTC), variant_id=variant.id)
            if s.watch.direction == WatchDirection.ABOVE
        ),
        None,
    )
    with st.form(f"lot_watch_{variant.id}", border=False):
        row = st.container(horizontal=True, vertical_alignment="bottom")
        text = row.text_input(
            "Avísame si la pagan a este precio o más (EUR)",
            "" if saved is None else editable_amount(saved, BASE_CURRENCY),
            key=f"lot_watch_above_{variant.id}",
            help="Vacío: sin aviso. Mira los precios guardados, sin restar envío ni comisiones.",
        )
        if row.form_submit_button("Guardar aviso"):

            def save() -> str:
                target = amount(text, "El precio") if text.strip() else None
                set_watch(page.session, variant.id, WatchDirection.ABOVE, target)
                return "Aviso quitado." if target is None else "Aviso guardado."

            submit(page.session, save)


def _selling_price(page: Page, chosen: Stock) -> None:
    """Cuánto hay que pedir en cada marketplace para no perder y para ganar lo que se quiera."""
    lot, settings = chosen.lot, page.settings
    st.markdown("**Precio mínimo de venta por unidad**")
    left, right = st.columns(2)
    shipping = left.text_input(f"Envío que pagarías tú ({lot.currency})", key="sell_shipping")
    target = 0
    if not page.simple:
        target = right.number_input(
            "ROI que quieres conseguir (%)",
            min_value=0,
            max_value=1000,
            value=20,
            step=5,
            key="sell_roi",
        )
    if not shipping.strip():
        st.caption("Escribe el envío para calcularlo (0 si lo paga quien compra).")
        return
    try:
        options = selling_options(
            page.session,
            lot,
            outbound_shipping_minor=amount(shipping, "Envío", lot.currency),
            roi_basis_points=target * 100,
            config=settings.analysis,
        )
    except MoneyError as exc:
        st.error(str(exc))
        return
    if not options:
        empty_state(page, f"No hay tarifas en {lot.currency}. Guarda la comisión.", "Tarifas")
        return

    def shown(price: int | None) -> str:
        return "No se cubre el coste" if price is None else money(price, lot.currency)

    st.dataframe(
        [
            {
                "Marketplace": f"{option.fee.marketplace} ({option.fee.region})",
                "Comisión": percent(option.fee.fee_basis_points),
                "Para no perder dinero": shown(option.break_even_minor),
            }
            | ({} if page.simple else {f"Para un ROI del {target} %": shown(option.target_minor)})
            for option in options
        ],
        hide_index=True,
    )
    reserve = percent(settings.analysis.return_reserve_basis_points)
    st.caption(
        f"Incluye el coste de la unidad ({money(lot.unit_cost_basis_minor, lot.currency)}), la "
        f"comisión, el envío y una reserva por devoluciones del {reserve}. No incluye impuestos "
        "sobre tu beneficio."
    )
    estimate = latest_estimate(page.session, lot, simulation=settings.simulation_mode)
    if estimate is not None:
        demo = "DATOS FICTICIOS. " if estimate.uses_demo_data else ""
        st.caption(
            f"{demo}Venta estimada en el último cálculo "
            f"({local_time(estimate.calculated_at, settings.timezone)}): "
            f"{money(estimate.estimated_sale_price_minor, estimate.currency)}. Es la mediana de "
            "las ventas guardadas, no una garantía."
        )
