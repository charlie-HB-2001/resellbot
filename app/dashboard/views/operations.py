"""Compras, ventas, devoluciones, costes y correcciones con historial."""

from __future__ import annotations

import json
from collections.abc import Mapping

import altair as alt
import streamlit as st

from app.application import history, inventory, products, results
from app.application.summary import pending_sales_profit
from app.dashboard.cards import show_cards, variant_card
from app.dashboard.common import Page, draft_key, open_form, texts
from app.dashboard.components import (
    SERIES_COLORS,
    download_csv,
    mode_tabs,
    product_button,
    remember,
    select_row,
    show_chart,
    state_column,
)
from app.dashboard.formatting import decimal_amount, editable_amount, iso_local, local_time, money
from app.dashboard.views.operation_forms import (
    FIELD_LABELS,
    can_move_purchase,
    can_move_sale,
    correction_form,
    day_text,
    field_text,
    purchase_form,
    purchase_status_form,
    sale_form,
    sale_status_form,
    status_text,
)
from app.dashboard.views.purchase_list import purchase_list_form
from app.domain.models import ChangeKind, PurchaseStatus, RecordType, SaleStatus
from app.domain.scoring import percent
from app.infrastructure.database.models import Purchase, Sale

# Con esta clave, «Inventario» puede abrir la pestaña de ventas.
TABS = "operations_tabs"
PURCHASES = "Compras"
SALES = "Ventas"
CORRECT = "Corregir"
PRO_TABS = ("Por meses", "Estimado y real", "Devoluciones", "Costes")
CHANGE_LABELS = {
    ChangeKind.STATUS: "Cambio de estado",
    ChangeKind.CORRECTION: "Corrección",
    ChangeKind.LIMIT_OVERRIDE: "Límite superado a sabiendas",
}
# El color acompaña al texto del estado, nunca lo sustituye.
PURCHASE_COLORS = {
    PurchaseStatus.PLANNED: "gray",
    PurchaseStatus.ORDERED: "blue",
    PurchaseStatus.SHIPPED: "blue",
    PurchaseStatus.RECEIVED: "green",
    PurchaseStatus.CANCELLED: "gray",
    PurchaseStatus.RETURNED: "orange",
}
SALE_COLORS = {
    SaleStatus.LISTED: "blue",
    SaleStatus.SOLD_PENDING: "yellow",
    SaleStatus.COMPLETED: "green",
    SaleStatus.REFUNDED: "orange",
    SaleStatus.CANCELLED: "gray",
}


GROUPS = {
    results.ResultGroup.BRAND: "Marca",
    results.ResultGroup.PRODUCT: "Producto",
    results.ResultGroup.MARKETPLACE: "Marketplace",
}


def render(page: Page) -> None:
    session, simulation = page.session, page.settings.simulation_mode
    lots = inventory.list_lots(session, simulation=simulation)
    purchases = inventory.list_purchases(session, simulation=simulation)
    sales = inventory.list_sales(session, simulation=simulation)
    report = results.compare_results(session, simulation=simulation)
    names = [PURCHASES, SALES, "Por meses", "Estimado y real", "Devoluciones", "Costes", CORRECT]
    if page.simple:
        names = [name for name in names if name not in PRO_TABS]
    tabs = mode_tabs(names, TABS)
    with tabs[PURCHASES]:
        _purchases(page, purchases)
        purchase_form(page)
        purchase_list_form(page)
        purchase_status_form(page, purchases)
    with tabs[SALES]:
        _sales(page, sales, report)
        sale_form(page, lots)
        sale_status_form(page, sales)
    with tabs[CORRECT]:
        _corrections(page, purchases, sales)
    if page.simple:
        return
    with tabs["Por meses"]:
        _monthly(page)
        _grouped(page)
    with tabs["Estimado y real"]:
        _results(report)
    with tabs["Devoluciones"]:
        _returns_table(purchases, sales)
    with tabs["Costes"]:
        _costs_table(purchases, sales)


# --- Listas y detalle ---------------------------------------------------------


def _selected[T: (Purchase, Sale)](
    name: str,
    records: list[T],
    rows: list[dict[str, object]],
    colors: dict,
) -> T | None:
    """La lista, y la operación marcada en ella."""
    chosen = select_row(
        name,
        [r.id for r in records],
        rows,
        column_config={
            "Producto": st.column_config.Column(width=190),
            "Estado": state_column(
                "Estado", {status_text(status): color for status, color in colors.items()}
            ),
        },
    )
    return next((r for r in records if r.id == chosen), None)


def _purchases(page: Page, purchases: list[Purchase]) -> None:
    st.subheader("Compras")
    if not purchases:
        st.info("No hay compras. Registra aquí las que ya hayas hecho tú.")
        return
    if page.simple:
        _purchase_cards(page, purchases)
        return
    st.caption("Marca una fila para ver su detalle y su historial.")
    chosen = _selected(
        "purchases",
        purchases,
        [
            {
                "Producto": products.variant_label(p.variant),
                "Unidades": p.quantity,
                "Coste total": money(inventory.purchase_total_cost(p), p.currency),
                "Estado": [status_text(p.status)],
                "Fecha": local_time(p.purchase_at, page.settings.timezone),
                "Tienda": p.retailer or "Desconocida",
                "Compra": p.id,
                "Modo": "SIMULADA" if p.is_simulated else "Real",
            }
            for p in purchases
        ],
        PURCHASE_COLORS,
    )
    download_csv("Descargar las compras (CSV)", "compras", _export_purchases(page, purchases))
    if chosen:
        with st.container(border=True):
            _purchase_detail(page, chosen)


def _purchase_cards(page: Page, purchases: list[Purchase]) -> None:
    by_id = {p.id: p for p in purchases}
    show_cards(
        "purchases",
        [
            variant_card(
                p.id,
                p.variant,
                (status_text(p.status), PURCHASE_COLORS[PurchaseStatus(p.status)]),
                (
                    ("Unidades", str(p.quantity)),
                    ("Coste total", money(inventory.purchase_total_cost(p), p.currency)),
                ),
            )
            for p in purchases
        ],
        lambda chosen: _purchase_detail(page, by_id[chosen]),
    )


def _export_purchases(page: Page, purchases: list[Purchase]) -> list[dict[str, object]]:
    return [
        {
            "compra": p.id,
            "marca": p.variant.product.brand,
            "producto": p.variant.product.name,
            "talla": p.variant.size,
            "sku": p.variant.sku or "",
            "unidades": p.quantity,
            "precio_por_unidad": decimal_amount(p.unit_purchase_price_minor, p.currency),
            "envio": decimal_amount(p.inbound_shipping_minor, p.currency),
            "impuestos": decimal_amount(p.taxes_minor, p.currency),
            "otros_costes": decimal_amount(p.other_costs_minor, p.currency),
            "coste_total": decimal_amount(inventory.purchase_total_cost(p), p.currency),
            "moneda": p.currency,
            "estado": status_text(p.status),
            "fecha": iso_local(p.purchase_at, page.settings.timezone),
            "tienda": p.retailer or "",
            "devolucion_hasta": day_text(p.return_by_at, page.settings),
            "modo": "SIMULADA" if p.is_simulated else "Real",
        }
        for p in purchases
    ]


def _export_sales(page: Page, sales: list[Sale]) -> list[dict[str, object]]:
    timezone = page.settings.timezone
    return [
        {
            "venta": s.id,
            "lote": s.inventory_lot_id,
            "compra": s.inventory_lot.purchase_id,
            "marca": s.inventory_lot.variant.product.brand,
            "producto": s.inventory_lot.variant.product.name,
            "talla": s.inventory_lot.variant.size,
            "sku": s.inventory_lot.variant.sku or "",
            "unidades": s.quantity,
            "importe": decimal_amount(s.gross_sale_minor, s.currency),
            "comision": decimal_amount(s.platform_fee_minor, s.currency),
            "envio": decimal_amount(s.outbound_shipping_minor, s.currency),
            "otros_costes": decimal_amount(s.other_costs_minor, s.currency),
            "reembolso": decimal_amount(s.refund_minor, s.currency),
            "coste_de_las_unidades": decimal_amount(inventory.sale_units_cost(s), s.currency),
            "beneficio_realizado": decimal_amount(inventory.sale_realized_profit(s), s.currency),
            "moneda": s.currency,
            "estado": status_text(s.status),
            "fecha_de_venta": iso_local(s.sold_at, timezone),
            "fecha_de_cobro": iso_local(s.settled_at, timezone),
            "donde": s.marketplace or "",
            "modo": "SIMULADA" if s.inventory_lot.purchase.is_simulated else "Real",
        }
        for s in sales
    ]


def open_purchase(
    page: Page, variant_id: int, acquisition: Mapping[str, int | None], currency: str
) -> None:
    """Abre el registro de una compra con lo que ya se sabe de ella."""
    fields = {
        "purchase_price": "unit_price_minor",
        "purchase_inbound": "inbound_shipping_minor",
        "purchase_taxes": "taxes_minor",
        "purchase_other": "other_costs_minor",
    }
    for key, name in fields.items():
        if (minor := acquisition.get(name)) is not None:
            st.session_state[key] = editable_amount(minor, currency)
    st.session_state["purchase_quantity"] = acquisition.get("quantity", 1)
    st.session_state["purchase_variant"] = variant_id
    st.session_state.pop(draft_key("purchase"), None)
    st.session_state[TABS] = PURCHASES
    open_form(page, "Operaciones", "purchase_expander")


def _purchase_detail(page: Page, purchase: Purchase) -> None:
    status = PurchaseStatus(purchase.status)
    _heading(f"Compra {purchase.id}", purchase.variant, status, PURCHASE_COLORS[status], purchase)
    st.text(
        f"Tienda: {purchase.retailer or 'Desconocida'} · "
        f"Referencia: {purchase.order_reference or 'sin indicar'} · "
        f"Fecha: {local_time(purchase.purchase_at, page.settings.timezone)}"
    )
    if purchase.return_by_at:
        st.text(f"Se puede devolver hasta: {day_text(purchase.return_by_at, page.settings)}")
    row = st.container(horizontal=True, gap="large")
    currency = purchase.currency
    row.metric("Unidades", purchase.quantity, width="content")
    row.metric(
        "Coste total", money(inventory.purchase_total_cost(purchase), currency), width="content"
    )
    if purchase.lots:
        st.dataframe(
            [
                {
                    "Lote": lot.id,
                    "Unidades": lot.quantity_acquired,
                    "Disponibles": lot.quantity_available,
                    "Coste por unidad": money(lot.unit_cost_basis_minor, lot.currency),
                }
                for lot in purchase.lots
            ],
            hide_index=True,
        )
    _history(page, RecordType.PURCHASE, purchase)
    actions = st.container(horizontal=True)
    product_button(page, purchase.variant.product_id, "purchase_product_sheet", actions)
    if can_move_purchase(purchase):
        actions.button(
            "Cambiar su estado",
            key="open_purchase_status",
            on_click=st.session_state.update,
            args=({"move_purchase": purchase.id, "purchase_status_expander": True},),
            help="Deja preparado el formulario de más abajo con esta compra.",
        )
    if status not in (PurchaseStatus.CANCELLED, PurchaseStatus.RETURNED):
        _correct_button(actions, RecordType.PURCHASE, purchase.id)


def _sales(page: Page, sales: list[Sale], report: results.ResultsReport) -> None:
    st.subheader("Anuncios y ventas")
    if not sales:
        st.info("No hay anuncios ni ventas. Se registran aquí cuando tengas unidades en stock.")
        return
    waiting = [s for s in sales if _collection(s) == "Pendiente de cobro"]
    if waiting:
        with st.container(border=True):
            row = st.container(horizontal=True, gap="large")
            row.metric("Ventas pendientes de cobro", len(waiting), width="content")
            pending = pending_sales_profit(page.session, simulation=page.settings.simulation_mode)
            for currency, profit in sorted(pending.items()):
                row.metric(
                    f"Resultado si se cobran ({currency})", money(profit, currency), width="content"
                )
            st.caption(
                "No es beneficio realizado: lo será cuando estén completadas y marcadas como "
                "cobradas."
            )
        remember("only_waiting")
        if st.toggle("Ver solo las pendientes de cobro", key="only_waiting"):
            sales = waiting
    if page.simple:
        _sale_cards(page, sales, report)
        return
    st.caption("Marca una fila para ver su detalle y su historial.")
    rows = []
    for sale in sales:
        profit = inventory.sale_realized_profit(sale)
        rows.append(
            {
                "Producto": products.variant_label(sale.inventory_lot.variant),
                "Unidades": sale.quantity,
                "Importe": money(sale.gross_sale_minor, sale.currency),
                "Estado": [status_text(sale.status)],
                "Cobro": _collection(sale),
                "Fecha de venta": local_time(sale.sold_at, page.settings.timezone)
                if sale.sold_at
                else "—",
                "Beneficio realizado": "—" if profit is None else money(profit, sale.currency),
                "Dónde": sale.marketplace or "Desconocido",
                "Venta": sale.id,
                "Modo": "SIMULADA" if sale.inventory_lot.purchase.is_simulated else "Real",
            }
        )
    chosen = _selected("sales", sales, rows, SALE_COLORS)
    download_csv("Descargar estas ventas (CSV)", "ventas", _export_sales(page, sales))
    if chosen:
        with st.container(border=True):
            _sale_detail(page, chosen, report)


def _sale_cards(page: Page, sales: list[Sale], report: results.ResultsReport) -> None:
    cards = []
    for sale in sales:
        profit = inventory.sale_realized_profit(sale)
        facts = [
            ("Unidades", str(sale.quantity)),
            ("Importe", money(sale.gross_sale_minor, sale.currency)),
        ]
        if profit is not None:
            facts.append(("Resultado", money(profit, sale.currency)))
        elif _collection(sale) != "—":
            facts.append(("Cobro", "Pendiente"))
        cards.append(
            variant_card(
                sale.id,
                sale.inventory_lot.variant,
                (status_text(sale.status), SALE_COLORS[SaleStatus(sale.status)]),
                facts,
            )
        )
    by_id = {s.id: s for s in sales}
    show_cards("sales", cards, lambda chosen: _sale_detail(page, by_id[chosen], report))


def _collection(sale: Sale) -> str:
    if sale.settled_at:
        return "Cobrada"
    return "Pendiente de cobro" if sale.status in inventory.SOLD_STATUSES else "—"


def _sale_detail(page: Page, sale: Sale, report: results.ResultsReport) -> None:
    status, currency = SaleStatus(sale.status), sale.currency
    lot = sale.inventory_lot
    _heading(f"Venta {sale.id}", lot.variant, status, SALE_COLORS[status], lot.purchase)
    facts = {
        "Lote": str(lot.id),
        "Compra": str(lot.purchase_id),
        "Dónde": sale.marketplace or "Desconocido",
        "Referencia": sale.sale_reference or "sin indicar",
        "Cobro": _collection(sale),
    }
    if page.simple:
        del facts["Lote"], facts["Compra"]
    st.text(" · ".join(f"{name}: {value}" for name, value in facts.items()))
    row = st.container(horizontal=True, gap="large")
    profit = inventory.sale_realized_profit(sale)
    row.metric("Importe", money(sale.gross_sale_minor, currency), width="content")
    row.metric(
        "Después de comisión, envío y otros",
        money(inventory.sale_net_revenue(sale), currency),
        width="content",
    )
    row.metric(
        "Beneficio realizado",
        "Todavía no" if profit is None else money(profit, currency),
        width="content",
    )
    if compared := next((r for r in report.results if r.sale.id == sale.id), None):
        row.metric(
            "Beneficio que se estimó",
            money(compared.estimated_profit_minor, currency),
            width="content",
        )
        row.metric(
            "Diferencia",
            money(compared.difference_minor, currency),
            width="content",
            help="Realizado menos estimado. En negativo, se ganó menos de lo previsto.",
        )
    _history(page, RecordType.SALE, sale)
    actions = st.container(horizontal=True)
    product_button(page, lot.variant.product_id, "sale_product_sheet", actions)
    if can_move_sale(sale):
        actions.button(
            "Actualizar esta venta",
            key="open_sale_update",
            on_click=st.session_state.update,
            args=({"move_sale": sale.id, "sale_update_expander": True},),
            help="Deja preparado el formulario de más abajo con esta venta.",
        )
    if status is not SaleStatus.CANCELLED:
        _correct_button(actions, RecordType.SALE, sale.id)


def _heading(name: str, variant, status: str, color: str, purchase: Purchase) -> None:
    st.subheader(f"{name} · {products.variant_label(variant)}")
    row = st.container(horizontal=True)
    row.badge(status_text(status), color=color)
    if purchase.is_simulated:
        row.badge("SIMULADA", icon=":material/science:", color="yellow")
    else:
        row.badge("Real", color="blue")


def _correct_button(row, kind: RecordType, record_id: int) -> None:
    row.button(
        "Corregir un dato",
        key=f"open_correction_{kind.value}",
        on_click=st.session_state.update,
        args=({TABS: CORRECT, "correct_record": (kind, record_id)},),
    )


def _history(page: Page, kind: RecordType, record: Purchase | Sale) -> None:
    st.markdown("**Historial, de lo más reciente a lo más antiguo**")
    changes = history.list_changes(page.session, kind, record.id)
    if not changes:
        st.text("Sin cambios desde que se registró.")
        return
    st.dataframe(
        [
            {
                "Fecha": local_time(change.changed_at, page.settings.timezone),
                "Tipo": CHANGE_LABELS[ChangeKind(change.kind)],
                "Cambios": "; ".join(
                    f"{FIELD_LABELS.get(name, name)}: "
                    + " → ".join(field_text(page, name, v, record.currency) for v in values)
                    for name, values in json.loads(change.changes).items()
                )
                or "—",
                "Motivo": change.reason or "—",
            }
            for change in changes
        ],
        hide_index=True,
    )


# --- Estimado y real, devoluciones y costes -----------------------------------


def _monthly(page: Page) -> None:
    settings = page.settings
    st.subheader("Resultados por meses")
    st.caption(
        "Ventas completadas y cobradas, en el mes en que las cobraste. Las reembolsadas no "
        "cuentan. Los costes de venta son comisiones, envíos y otros."
    )
    months = results.monthly_results(
        page.session, simulation=settings.simulation_mode, timezone=settings.timezone
    )
    if not months:
        st.info("Todavía no hay ninguna venta cobrada.")
        return
    currencies = sorted({m.currency for m in months})
    for currency in currencies:
        own = [m for m in months if m.currency == currency]
        if len(currencies) > 1:
            st.markdown(f"**En {currency}**")
        if len(own) > 1:
            _monthly_chart(own, currency)
        st.dataframe(
            [
                {
                    "Mes": f"{m.month:%m/%Y}",
                    "Ventas": m.sales,
                    "Unidades": m.units,
                    "Importe": money(m.gross_minor, currency),
                    "Costes de venta": money(m.selling_costs_minor, currency),
                    "Coste de las unidades": money(m.units_cost_minor, currency),
                    "Beneficio realizado": money(m.profit_minor, currency),
                    "ROI": "—" if m.roi_basis_points is None else percent(m.roi_basis_points),
                }
                for m in own
            ],
            hide_index=True,
        )
    download_csv(
        "Descargar los meses (CSV)",
        "resultados_por_meses",
        [
            {
                "mes": f"{m.month:%Y-%m}",
                "moneda": m.currency,
                "ventas": m.sales,
                "unidades": m.units,
                "importe": decimal_amount(m.gross_minor, m.currency),
                "costes_de_venta": decimal_amount(m.selling_costs_minor, m.currency),
                "coste_de_las_unidades": decimal_amount(m.units_cost_minor, m.currency),
                "beneficio_realizado": decimal_amount(m.profit_minor, m.currency),
                "modo": "SIMULADA" if settings.simulation_mode else "Real",
            }
            for m in months
        ],
    )
    st.caption("Antes de impuestos sobre tu beneficio. No sustituye a tu contabilidad.")


def _monthly_chart(months: list[results.MonthResult], currency: str) -> None:
    title = f"Beneficio ({currency})"
    chart = (
        alt.Chart(
            alt.Data(
                values=[
                    {
                        "Mes": f"{m.month:%m/%Y}",
                        "Beneficio": float(decimal_amount(m.profit_minor, currency)),
                    }
                    for m in reversed(months)
                ]
            )
        )
        .mark_bar(color=SERIES_COLORS[0], cornerRadiusEnd=4, size=24)
        .encode(
            x=alt.X("Mes:N", title=None, sort=None, axis=alt.Axis(labelAngle=0, grid=False)),
            y=alt.Y("Beneficio:Q", title=title),
            tooltip=["Mes:N", alt.Tooltip("Beneficio:Q", title=title, format=",.2f")],
        )
        .properties(height=240)
    )
    show_chart(chart)


def _grouped(page: Page) -> None:
    st.subheader("Qué te deja más")
    group = st.segmented_control(
        "Agrupar por",
        list(GROUPS),
        default=results.ResultGroup.BRAND,
        required=True,
        format_func=GROUPS.get,
        key="results_group",
    )
    found = results.grouped_results(
        page.session, by=group, simulation=page.settings.simulation_mode
    )
    if not found:
        st.info("Aparecerá cuando cobres tu primera venta.")
        return
    st.dataframe(
        [
            {
                GROUPS[group]: r.name or "Sin indicar",
                "Beneficio realizado": money(r.profit_minor, r.currency),
                "ROI": "—" if r.roi_basis_points is None else percent(r.roi_basis_points),
                "Unidades": r.units,
                "Días hasta vender": "—" if r.average_days is None else str(r.average_days),
                "Importe": money(r.gross_minor, r.currency),
            }
            for r in found
        ],
        hide_index=True,
    )
    st.caption(
        "Ventas cobradas de todos los meses, de mayor a menor beneficio. Con pocas ventas, una "
        "sola cambia mucho el resultado."
    )


def _results(report: results.ResultsReport) -> None:
    st.subheader("Beneficio estimado y realizado")
    st.caption(
        "Ventas cobradas, comparadas con la oportunidad que había calculada al registrar la compra."
    )
    if not report.results:
        st.info("Todavía no hay ninguna venta cobrada con una estimación con la que compararla.")
    else:
        row = st.container(horizontal=True, gap="large")
        for title, value in (
            ("Beneficio que se estimó", report.estimated_profit_minor),
            ("Beneficio realizado", report.realized_profit_minor),
            ("Diferencia", report.difference_minor),
        ):
            row.metric(title, money(value, report.currency), width="content")
        row.metric(
            "Ventas por debajo de lo estimado",
            f"{report.below_estimate} de {len(report.results)}",
            width="content",
        )
        st.dataframe(
            [
                {
                    "Producto": products.variant_label(r.sale.inventory_lot.variant),
                    "Beneficio estimado": money(r.estimated_profit_minor, report.currency),
                    "Beneficio realizado": money(r.realized_profit_minor, report.currency),
                    "Diferencia": money(r.difference_minor, report.currency),
                    "Venta estimada": money(r.estimated_sale_minor, report.currency),
                    "Venta real": money(r.actual_sale_minor, report.currency),
                    "Coste estimado": money(r.estimated_cost_minor, report.currency),
                    "Coste real": money(r.actual_cost_minor, report.currency),
                    "Estimación con datos": "FICTICIOS" if r.uses_demo_data else "Reales",
                    "Venta": r.sale.id,
                }
                for r in report.results
            ],
            hide_index=True,
        )
    if report.without_estimate:
        st.caption(f"{report.without_estimate} ventas cobradas sin estimación, no incluidas.")
    if report.refunded:
        st.caption(f"{report.refunded} ventas reembolsadas, no incluidas: ver «Devoluciones».")


def _returns_table(purchases: list[Purchase], sales: list[Sale]) -> None:
    st.subheader("Devoluciones y reembolsos")
    rows = [
        {
            "Operación": f"Compra {p.id} devuelta a la tienda",
            "Producto": products.variant_label(p.variant),
            "Unidades": p.quantity,
            "Importe": money(inventory.purchase_total_cost(p), p.currency),
        }
        for p in purchases
        if p.status == PurchaseStatus.RETURNED.value
    ]
    rows += [
        {
            "Operación": f"Venta {s.id} reembolsada",
            "Producto": products.variant_label(s.inventory_lot.variant),
            "Unidades": s.quantity,
            "Importe": money(s.refund_minor, s.currency),
        }
        for s in sales
        if s.refund_minor
    ]
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info("No hay devoluciones.")
    st.caption("Se registran cambiando el estado de una compra o de una venta.")


def _costs_table(purchases: list[Purchase], sales: list[Sale]) -> None:
    st.subheader("Costes de cada operación")
    st.caption("Lo anotado en cada compra y cada venta. Se cambia en «Corregir».")
    rows = [
        {
            "Operación": f"Compra {p.id}",
            "Estado": status_text(p.status),
            "Producto": money(inventory.purchase_goods_cost(p), p.currency),
            "Envío": money(p.inbound_shipping_minor, p.currency),
            "Impuestos": money(p.taxes_minor, p.currency),
            "Comisión": "—",
            "Otros": money(p.other_costs_minor, p.currency),
        }
        for p in purchases
    ]
    rows += [
        {
            "Operación": f"Venta {s.id}",
            "Estado": status_text(s.status),
            "Producto": "—",
            "Envío": money(s.outbound_shipping_minor, s.currency),
            "Impuestos": "—",
            "Comisión": money(s.platform_fee_minor, s.currency),
            "Otros": money(s.other_costs_minor, s.currency),
        }
        for s in sales
    ]
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info("No hay costes registrados.")


# --- Correcciones -------------------------------------------------------------


def _corrections(page: Page, purchases: list[Purchase], sales: list[Sale]) -> None:
    st.subheader("Corregir un dato mal anotado")
    st.caption(
        "Para errores al anotar. Se guarda el valor anterior y el motivo. Los cambios de estado "
        "se hacen en «Compras» y «Ventas»."
    )
    closed = (PurchaseStatus.CANCELLED.value, PurchaseStatus.RETURNED.value)
    records: dict[tuple[RecordType, int], Purchase | Sale] = {
        (RecordType.PURCHASE, p.id): p for p in purchases if p.status not in closed
    }
    records |= {(RecordType.SALE, s.id): s for s in sales if s.status != SaleStatus.CANCELLED.value}
    if not records:
        st.info("No hay operaciones que corregir.")
        return

    def name(key: tuple[RecordType, int]) -> str:
        kind, record_id = key
        record = records[key]
        if kind is RecordType.PURCHASE:
            return f"Compra {record_id} · {products.variant_label(record.variant)}"
        return f"Venta {record_id} · {products.variant_label(record.inventory_lot.variant)}"

    key = st.selectbox(
        "Operación", list(records), format_func=texts(records, name), key="correct_record"
    )
    kind, _ = key
    correction_form(page, kind, records[key])
    _history(page, kind, records[key])
