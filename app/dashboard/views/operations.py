"""Compras, ventas, devoluciones, costes y correcciones con historial."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time

import streamlit as st
from sqlalchemy.orm import Session

from app.application import history, inventory, opportunities, products, results
from app.config import Settings
from app.dashboard.common import (
    Page,
    form_expander,
    idempotency_key,
    load_variants,
    submit,
    texts,
    variant_select,
)
from app.dashboard.formatting import amount, label, local_time, local_to_utc, money
from app.domain.models import ChangeKind, PurchaseStatus, RecordType, SaleStatus
from app.infrastructure.database.models import InventoryLot, Purchase, Sale

# Con esta clave, «Inventario» puede abrir la pestaña de ventas.
TABS = "operations_tabs"
SALES = "Ventas"
IGNORE_LIMITS = "Registrar aunque supere un límite de capital"
FIELD_LABELS = {
    "status": "Estado",
    "quantity": "Unidades",
    "unit_purchase_price_minor": "Precio por unidad",
    "inbound_shipping_minor": "Envío de entrada",
    "taxes_minor": "Impuestos",
    "other_costs_minor": "Otros costes",
    "purchase_at": "Fecha de compra",
    "retailer": "Tienda",
    "order_reference": "Referencia del pedido",
    "gross_sale_minor": "Importe de la venta",
    "platform_fee_minor": "Comisión",
    "outbound_shipping_minor": "Envío de salida",
    "refund_minor": "Reembolso",
    "sold_at": "Fecha de venta",
    "settled_at": "Fecha de cobro",
    "marketplace": "Dónde",
    "sale_reference": "Referencia de la venta",
}
CHANGE_LABELS = {
    ChangeKind.STATUS: "Cambio de estado",
    ChangeKind.CORRECTION: "Corrección",
    ChangeKind.LIMIT_OVERRIDE: "Límite superado a sabiendas",
}


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    simulation = settings.simulation_mode
    lots = inventory.list_lots(session, simulation=simulation)
    purchases = inventory.list_purchases(session, simulation=simulation)
    sales = inventory.list_sales(session, simulation=simulation)
    buying, selling, compared, returns, costs, corrections = st.tabs(
        ["Compras", SALES, "Estimado y real", "Devoluciones", "Costes", "Corregir"],
        key=TABS,
        on_change="rerun",
    )
    with buying:
        _purchases_table(purchases, settings)
        _purchase_form(session, settings)
        _purchase_status_form(session, purchases, settings)
    with selling:
        _sales_table(sales)
        _sale_form(session, lots, simulation)
        _sale_status_form(session, sales, simulation)
    with compared:
        _results(page)
    with returns:
        _returns_table(purchases, sales)
    with costs:
        _costs_table(purchases, sales)
    with corrections:
        _corrections(page, purchases, sales)


def _purchases_table(purchases: list[Purchase], settings: Settings) -> None:
    if not purchases:
        st.info("No hay compras.")
        return
    st.dataframe(
        [
            {
                "Compra": p.id,
                "Producto": products.variant_label(p.variant),
                "Unidades": p.quantity,
                "Coste total": money(inventory.purchase_total_cost(p), p.currency),
                "Tienda": p.retailer or "Desconocida",
                "Fecha": local_time(p.purchase_at, settings.timezone),
                "Estado": label(p.status),
                "Modo": "SIMULADA" if p.is_simulated else "Real",
            }
            for p in purchases
        ],
        hide_index=True,
    )


def _sales_table(sales: list[Sale]) -> None:
    if not sales:
        st.info("No hay ventas.")
        return
    rows = []
    for sale in sales:
        profit = inventory.sale_realized_profit(sale)
        rows.append(
            {
                "Venta": sale.id,
                "Producto": products.variant_label(sale.inventory_lot.variant),
                "Unidades": sale.quantity,
                "Importe": money(sale.gross_sale_minor, sale.currency),
                "Estado": label(sale.status),
                "Liquidada": "Sí" if sale.settled_at else "No",
                "Beneficio realizado": "Pendiente"
                if profit is None
                else money(profit, sale.currency),
                "Modo": "SIMULADA" if sale.inventory_lot.purchase.is_simulated else "Real",
            }
        )
    st.dataframe(rows, hide_index=True)


def _results(page: Page) -> None:
    report = results.compare_results(page.session, simulation=page.settings.simulation_mode)
    st.caption(
        "Ventas cobradas, comparadas con la oportunidad que había calculada al registrar la compra."
    )
    if not report.results:
        st.info("Todavía no hay ninguna venta cobrada con una estimación con la que compararla.")
    else:
        columns = st.columns(4)
        for column, title, value in (
            (columns[0], "Beneficio que se estimó", report.estimated_profit_minor),
            (columns[1], "Beneficio realizado", report.realized_profit_minor),
            (columns[2], "Diferencia", report.difference_minor),
        ):
            column.metric(title, money(value, report.currency))
        columns[3].metric(
            "Ventas por debajo de lo estimado", f"{report.below_estimate} de {len(report.results)}"
        )
        st.dataframe(
            [
                {
                    "Venta": r.sale.id,
                    "Producto": products.variant_label(r.sale.inventory_lot.variant),
                    "Venta estimada": money(r.estimated_sale_minor, report.currency),
                    "Venta real": money(r.actual_sale_minor, report.currency),
                    "Coste estimado": money(r.estimated_cost_minor, report.currency),
                    "Coste real": money(r.actual_cost_minor, report.currency),
                    "Beneficio estimado": money(r.estimated_profit_minor, report.currency),
                    "Beneficio realizado": money(r.realized_profit_minor, report.currency),
                    "Diferencia": money(r.difference_minor, report.currency),
                    "Estimación con datos": "FICTICIOS" if r.uses_demo_data else "Reales",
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
    rows = [
        {
            "Operación": f"Compra {p.id}",
            "Estado": label(p.status),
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
            "Estado": label(s.status),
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


def _with_warnings(message: str, purchase: Purchase) -> str:
    return " ".join((message, *purchase.limit_warnings))


def _purchase_form(session: Session, settings: Settings) -> None:
    variants = load_variants(session)
    if not variants:
        return
    with form_expander("Registrar una compra", "purchase_expander"), st.form("purchase"):
        st.caption("Solo anota una compra que ya has hecho tú. ResellBot no compra.")
        variant_id = variant_select(variants, "purchase_variant")
        left, right = st.columns(2)
        quantity = left.number_input("Unidades", min_value=1, value=1, key="purchase_quantity")
        price = left.text_input("Precio por unidad (EUR)", key="purchase_price")
        retailer = left.text_input("Tienda", key="purchase_retailer")
        reference = left.text_input("Referencia del pedido", key="purchase_reference")
        inbound = right.text_input("Envío total (EUR)", "0", key="purchase_inbound")
        taxes = right.text_input("Impuestos totales (EUR)", "0", key="purchase_taxes")
        other = right.text_input("Otros costes (EUR)", "0", key="purchase_other")
        status = right.selectbox(
            "Estado",
            [
                PurchaseStatus.PLANNED,
                PurchaseStatus.ORDERED,
                PurchaseStatus.SHIPPED,
                PurchaseStatus.RECEIVED,
            ],
            format_func=label,
            key="purchase_status",
        )
        ignore = st.checkbox(IGNORE_LIMITS, key="purchase_ignore_limits")
        submitted = st.form_submit_button("Guardar compra")
    if submitted:

        def save() -> str:
            # Guarda con qué estimación se decidió; si la compra ya está hecha, la cierra.
            matching = [
                o.id
                for o in opportunities.list_opportunities(session)
                if o.variant_id == variant_id
            ]
            linked = matching[0] if matching else None
            purchase = inventory.create_purchase(
                session,
                variant_id=variant_id,
                quantity=int(quantity),
                unit_purchase_price_minor=amount(price, "Precio por unidad"),
                inbound_shipping_minor=amount(inbound, "Envío"),
                taxes_minor=amount(taxes, "Impuestos"),
                other_costs_minor=amount(other, "Otros costes"),
                retailer=retailer,
                order_reference=reference,
                status=status,
                opportunity_id=linked,
                simulation=settings.simulation_mode,
                limits=settings.capital,
                ignore_limits=ignore,
                idempotency_key=idempotency_key("purchase"),
            )
            return _with_warnings(f"Compra {purchase.id} registrada.", purchase)

        submit(session, save, form="purchase")


def _purchase_status_form(session: Session, purchases: list[Purchase], settings: Settings) -> None:
    movable = {
        p.id: p for p in purchases if inventory.PURCHASE_TRANSITIONS[PurchaseStatus(p.status)]
    }
    if not movable:
        return
    with st.expander("Cambiar el estado de una compra"):
        purchase_id = st.selectbox(
            "Compra",
            list(movable),
            format_func=texts(
                movable, lambda i: f"{i} · {products.variant_label(movable[i].variant)}"
            ),
            key="move_purchase",
        )
        allowed = inventory.PURCHASE_TRANSITIONS[PurchaseStatus(movable[purchase_id].status)]
        status = st.selectbox(
            "Nuevo estado",
            [s for s in PurchaseStatus if s in allowed],
            format_func=label,
            key=f"move_purchase_status_{purchase_id}",
        )
        ignore = st.checkbox(IGNORE_LIMITS, key="move_ignore_limits")
        if st.button("Cambiar estado", key="move_purchase_button"):

            def move() -> str:
                purchase = inventory.change_purchase_status(
                    session,
                    purchase_id,
                    status,
                    simulation=settings.simulation_mode,
                    limits=settings.capital,
                    ignore_limits=ignore,
                )
                return _with_warnings(f"Compra {purchase_id}: {label(status).lower()}.", purchase)

            submit(session, move)


def _sale_form(session: Session, lots: list[InventoryLot], simulation: bool) -> None:
    if not lots:
        return
    by_id = {lot.id: lot for lot in lots}
    with form_expander("Registrar un anuncio o una venta", "sale_expander"), st.form("sale"):
        st.caption("Los importes son el total de la venta. ResellBot no publica ni vende.")
        lot_id = st.selectbox(
            "Lote",
            list(by_id),
            format_func=texts(
                by_id,
                lambda i: (
                    f"{i} · {products.variant_label(by_id[i].variant)} · "
                    f"{by_id[i].quantity_available} disponibles · {by_id[i].currency}"
                ),
            ),
            key="sale_lot",
        )
        left, right = st.columns(2)
        quantity = left.number_input("Unidades", min_value=1, value=1, key="sale_quantity")
        gross = left.text_input("Importe total", key="sale_gross")
        marketplace = left.text_input("Dónde", key="sale_marketplace")
        fee = right.text_input("Comisión total", "0", key="sale_fee")
        shipping = right.text_input("Envío de salida", "0", key="sale_shipping")
        other = right.text_input("Otros costes", "0", key="sale_other")
        status = st.selectbox(
            "Estado",
            [SaleStatus.LISTED, SaleStatus.SOLD_PENDING, SaleStatus.COMPLETED],
            format_func=label,
            key="sale_status",
        )
        submitted = st.form_submit_button("Guardar venta")
    if submitted:

        def save() -> str:
            currency = by_id[lot_id].currency
            sale = inventory.create_sale(
                session,
                inventory_lot_id=lot_id,
                quantity=int(quantity),
                gross_sale_minor=amount(gross, "Importe total", currency),
                platform_fee_minor=amount(fee, "Comisión", currency),
                outbound_shipping_minor=amount(shipping, "Envío", currency),
                other_costs_minor=amount(other, "Otros costes", currency),
                marketplace=marketplace,
                status=status,
                simulation=simulation,
                idempotency_key=idempotency_key("sale"),
            )
            return f"Venta {sale.id} registrada."

        submit(session, save, form="sale")


def _sale_status_form(session: Session, sales: list[Sale], simulation: bool) -> None:
    movable = {s.id: s for s in sales if inventory.SALE_TRANSITIONS[SaleStatus(s.status)]}
    if not movable:
        return
    with form_expander("Actualizar una venta", "sale_update_expander"):
        sale_id = st.selectbox(
            "Venta",
            list(movable),
            format_func=texts(
                movable,
                lambda i: f"{i} · {products.variant_label(movable[i].inventory_lot.variant)}",
            ),
            key="move_sale",
        )
        sale = movable[sale_id]
        current = SaleStatus(sale.status)
        actions: dict[str, SaleStatus | None] = {
            label(s): s for s in SaleStatus if s in inventory.SALE_TRANSITIONS[current]
        }
        if current is SaleStatus.COMPLETED and sale.settled_at is None:
            actions = {"Marcar como cobrada (liquidada)": None, **actions}
        action = st.selectbox("Cambio", list(actions), key=f"sale_action_{sale_id}")
        status = actions[action]
        # Al vender, el usuario confirma los importes finales; el anuncio solo tenía el pedido.
        fields: dict[str, str] = {}
        if status in inventory.SOLD_STATUSES:
            for name, title in (
                ("gross_sale_minor", "Importe final"),
                ("platform_fee_minor", "Comisión final"),
                ("outbound_shipping_minor", "Envío final"),
                ("other_costs_minor", "Otros costes finales"),
            ):
                stored = money(getattr(sale, name), sale.currency).split()[0]
                fields[name] = st.text_input(title, stored, key=f"{name}_{sale_id}")
        restock = False
        if status is SaleStatus.REFUNDED:
            fields["refund_minor"] = st.text_input("Importe reembolsado", key=f"refund_{sale_id}")
            restock = st.checkbox("Las unidades vuelven al stock", key=f"restock_{sale_id}")
        if st.button("Guardar cambio", key="move_sale_button"):

            def move() -> str:
                changes = {
                    name: amount(text, "Importe", sale.currency) for name, text in fields.items()
                }
                changes |= (
                    {"settled_at": datetime.now(UTC)} if status is None else {"status": status}
                )
                inventory.update_sale(
                    session, sale_id, changes, simulation=simulation, restock=restock
                )
                return f"Venta {sale_id} actualizada."

            submit(session, move)


# --- Correcciones ----------------------------------------------------------


def _corrections(page: Page, purchases: list[Purchase], sales: list[Sale]) -> None:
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
    kind, record_id = key
    _correction_form(page, kind, records[key])
    _history_table(page, kind, record_id, records[key].currency)


def _correction_form(page: Page, kind: RecordType, record: Purchase | Sale) -> None:
    is_purchase = kind is RecordType.PURCHASE
    if is_purchase:
        amounts = inventory.PURCHASE_COSTS
        texts, dates = ("retailer", "order_reference"), ("purchase_at",)
    else:
        amounts = inventory.SALE_AMOUNTS
        texts, dates = ("marketplace", "sale_reference"), ("sold_at", "settled_at")
    prefix = f"fix_{kind.value}_{record.id}"
    timezone = page.settings.timezone

    def day_of(name: str) -> date | None:
        value = getattr(record, name)
        return value.astimezone(timezone).date() if value else None

    with st.form(prefix):
        left, right = st.columns(2)
        written = {
            name: left.text_input(
                f"{FIELD_LABELS[name]} ({record.currency})",
                money(getattr(record, name), record.currency).split()[0],
                key=f"{prefix}_{name}",
            )
            for name in amounts
        }
        quantity = None
        if is_purchase and record.status != PurchaseStatus.RECEIVED.value:
            quantity = right.number_input(
                "Unidades", min_value=1, value=record.quantity, key=f"{prefix}_quantity"
            )
        words = {
            name: right.text_input(
                FIELD_LABELS[name], getattr(record, name) or "", key=f"{prefix}_{name}"
            )
            for name in texts
        }
        days = {
            name: right.date_input(FIELD_LABELS[name], day_of(name), key=f"{prefix}_{name}")
            for name in dates
        }
        reason = st.text_input("Motivo de la corrección", key=f"{prefix}_reason")
        submitted = st.form_submit_button("Guardar corrección")
    if not submitted:
        return

    record_sold_at = None if is_purchase else record.sold_at

    def save() -> str:
        changes: dict[str, object] = {
            name: amount(text, FIELD_LABELS[name], record.currency)
            for name, text in written.items()
        }
        changes |= {name: text.strip() or None for name, text in words.items()}
        if quantity is not None:
            changes["quantity"] = int(quantity)
        # Una fecha que no se toca conserva su hora.
        changes |= {
            name: _moment(day, page.settings) for name, day in days.items() if day != day_of(name)
        }
        settled, sold = changes.get("settled_at"), changes.get("sold_at", record_sold_at)
        if settled and sold and settled.date() == sold.date():
            changes["settled_at"] = max(settled, sold)  # mismo día: la hora no se conoce
        changes = {name: v for name, v in changes.items() if v != getattr(record, name)}
        if not changes:
            raise ValueError("No has cambiado ningún dato")
        correct = inventory.correct_purchase if is_purchase else inventory.correct_sale
        correct(
            page.session,
            record.id,
            changes,
            reason=reason,
            simulation=page.settings.simulation_mode,
        )
        return "Corrección guardada en el historial."

    submit(page.session, save)


def _moment(day: date | None, settings: Settings) -> datetime | None:
    """Mediodía local del día elegido, sin pasar de ahora."""
    moment = local_to_utc(day, time(12), settings.timezone)
    today = datetime.now(settings.timezone).date()
    return min(moment, datetime.now(UTC)) if moment and day == today else moment


def _history_table(page: Page, kind: RecordType, record_id: int, currency: str) -> None:
    st.markdown("**Historial**")
    changes = history.list_changes(page.session, kind, record_id)
    if not changes:
        st.write("Sin cambios desde que se registró.")
        return

    def shown(name: str, value: object) -> str:
        if value is None:
            return "vacío"
        if name.endswith("_minor"):
            return money(value, currency)
        if name.endswith("_at"):
            return local_time(datetime.fromisoformat(value), page.settings.timezone)
        return label(value) if name == "status" else str(value)

    st.dataframe(
        [
            {
                "Fecha": local_time(change.changed_at, page.settings.timezone),
                "Tipo": CHANGE_LABELS[ChangeKind(change.kind)],
                "Cambios": "; ".join(
                    f"{FIELD_LABELS.get(name, name)}: {shown(name, old)} → {shown(name, new)}"
                    for name, (old, new) in json.loads(change.changes).items()
                )
                or "—",
                "Motivo": change.reason or "—",
            }
            for change in changes
        ],
        hide_index=True,
    )
