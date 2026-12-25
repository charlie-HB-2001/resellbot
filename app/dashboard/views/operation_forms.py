"""Formularios de «Operaciones»: rellenar, revisar y solo entonces guardar.

Aquí no se decide nada sobre dinero ni existencias: el resumen se calcula con las mismas
funciones que usan los servicios, y son ellos quienes aceptan o rechazan la operación.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time
from typing import Any

import streamlit as st
from sqlalchemy.orm import Session

from app.application import inventory, opportunities, products
from app.application.capital import COMMITTING_STATUSES, check_limits
from app.config import Settings
from app.dashboard.common import (
    Page,
    draft_key,
    form_expander,
    idempotency_key,
    load_variants,
    submit,
    texts,
    variant_select,
)
from app.dashboard.components import empty_state
from app.dashboard.formatting import (
    amount,
    editable_amount,
    label,
    local_time,
    local_to_utc,
    money,
    percent_to_basis_points,
)
from app.domain.models import PurchaseStatus, RecordType, SaleStatus
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import (
    AcquisitionCosts,
    SellingCosts,
    allocate_unit_costs,
    net_sale_revenue,
)
from app.infrastructure.database.models import InventoryLot, Purchase, Sale, Variant

IGNORE_LIMITS = "Registrar aunque supere un límite de capital"
FIELD_LABELS = {
    "status": "Estado",
    "quantity": "Unidades",
    "unit_purchase_price_minor": "Precio por unidad",
    "inbound_shipping_minor": "Envío de entrada",
    "taxes_minor": "Impuestos",
    "other_costs_minor": "Otros costes",
    "purchase_at": "Fecha de compra",
    "return_by_at": "Se puede devolver hasta",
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
FEE_HELP = "En dinero, o en porcentaje de la venta: por ejemplo, 10 %."
SETTLE = "Marcar como cobrada (liquidada)"
# Estos cambios no tienen vuelta atrás: piden una confirmación aparte.
FINAL_PURCHASE = (PurchaseStatus.CANCELLED, PurchaseStatus.RETURNED)
FINAL_SALE = (SaleStatus.CANCELLED, SaleStatus.REFUNDED)
PURCHASE_EFFECTS = {
    PurchaseStatus.ORDERED: "El dinero pasa a contar como comprometido. No crea existencias.",
    PurchaseStatus.SHIPPED: "Sigue en camino. No crea existencias.",
    PurchaseStatus.RECEIVED: "Crea las existencias y reparte entre ellas el coste total.",
    PurchaseStatus.CANCELLED: "La compra se cierra sin crear existencias.",
    PurchaseStatus.RETURNED: "Las unidades salen del stock y la compra se cierra.",
}
SALE_EFFECTS = {
    SaleStatus.LISTED: "Un anuncio no descuenta existencias ni cuenta como ingreso.",
    SaleStatus.SOLD_PENDING: "Descuenta las unidades del stock. Todavía no es beneficio realizado.",
    SaleStatus.COMPLETED: "Las unidades salen del stock. Será beneficio realizado al cobrarla.",
    SaleStatus.CANCELLED: "La venta se cierra. Si había descontado unidades, vuelven al stock.",
    SaleStatus.REFUNDED: "La venta deja de contar como beneficio realizado y se cierra.",
}
SETTLED_EFFECT = "Las unidades salen del stock. Cuenta ya como beneficio realizado."


def status_text(status: str) -> str:
    """Estado de una compra o una venta, que en español van en femenino."""
    return "Cancelada" if status == PurchaseStatus.CANCELLED else label(status)


def field_text(page: Page, name: str, value: object, currency: str) -> str:
    """Valor de un campo guardado o en el historial, listo para leer."""
    if value is None:
        return "vacío"
    if name.endswith("_minor"):
        return money(value, currency)
    if name.endswith("_at"):
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if name == "return_by_at":
            return day_text(moment, page.settings)
        return local_time(moment, page.settings.timezone)
    return status_text(str(value)) if name == "status" else str(value)


# --- Borrador: lo escrito, a la espera de revisión ----------------------------


def _keep_draft(form: str, prefix: str, data: dict[str, Any]) -> None:
    """Guarda lo revisado y lo escrito, y vuelve a dibujar la página con el resumen."""
    written = {k: v for k, v in st.session_state.items() if str(k).startswith(prefix)}
    st.session_state[draft_key(form)] = {"data": data, "written": written}
    st.rerun()


def _edit_draft(form: str) -> None:
    st.session_state.update(st.session_state.pop(draft_key(form))["written"])


def _fee(text: str, gross_minor: int, currency: str) -> int:
    """La comisión en dinero, aunque se escriba en porcentaje: ``10 %`` de la venta."""
    number = text.strip()
    if not number.endswith("%"):
        return amount(text, "Comisión", currency)
    rate = percent_to_basis_points(number.removesuffix("%"), "Comisión")
    return SellingCosts(rate, 0).fees_minor(gross_minor)


def _review(
    form: str,
    title: str,
    facts: dict[str, str],
    notes: Iterable[str],
    button: str,
    save: Callable[[], str],
    session: Session,
) -> None:
    """Resumen de lo que se va a guardar. Hasta pulsar el botón no se ha guardado nada."""
    st.markdown(f"**{title}. Todavía no se ha guardado nada.**")
    st.table({"Dato": list(facts), "Valor": list(facts.values())}, hide_index=True)
    for note in notes:
        st.caption(note)
    row = st.container(horizontal=True)
    saved = row.button(button, type="primary", key=f"save_{form}")
    row.button("Volver a editar", key=f"edit_{form}", on_click=_edit_draft, args=(form,))
    if saved:
        submit(session, save, form=form)


def _mode(simulation: bool) -> str:
    return "SIMULADA" if simulation else "Real"


# --- Compras ------------------------------------------------------------------


def purchase_form(page: Page) -> None:
    variants = load_variants(page.session)
    if not variants:
        empty_state(
            page,
            "Para registrar una compra, añade antes un producto con su talla en «Producto».",
            "Producto",
        )
        return
    with form_expander("Registrar una compra", "purchase_expander"):
        draft = st.session_state.get(draft_key("purchase"))
        if draft:
            _purchase_review(page, draft["data"])
            return
        with st.form("purchase"):
            st.caption("Solo anota una compra que ya has hecho tú. ResellBot no compra.")
            st.markdown("**Producto**")
            left, right = st.columns([3, 1])
            with left:
                variant_id = variant_select(
                    variants,
                    "purchase_variant",
                    "Producto y talla" if page.simple else "Variante",
                )
            quantity = right.number_input("Unidades", min_value=1, value=1, key="purchase_quantity")
            st.markdown("**Importe y costes**")
            left, right = st.columns(2)
            price = left.text_input("Precio por unidad (EUR)", key="purchase_price")
            inbound = right.text_input("Envío total (EUR)", "0", key="purchase_inbound")
            taxes = left.text_input("Impuestos totales (EUR)", "0", key="purchase_taxes")
            other = right.text_input("Otros costes (EUR)", "0", key="purchase_other")
            st.markdown("**Estado y fecha**")
            left, right = st.columns(2)
            status = left.selectbox(
                "Estado",
                [
                    PurchaseStatus.PLANNED,
                    PurchaseStatus.ORDERED,
                    PurchaseStatus.SHIPPED,
                    PurchaseStatus.RECEIVED,
                ],
                index=1 if page.simple else 0,  # quien la apunta ya ha comprado
                format_func=status_text,
                key="purchase_status",
                help="«Planeada» no compromete dinero. «Recibida» crea las existencias.",
            )
            day = right.date_input(
                "Fecha de compra",
                None,
                key="purchase_day",
                format="DD/MM/YYYY",
                help="Vacía: ahora mismo, salvo en una compra planeada, que queda sin fecha.",
            )
            st.markdown("**Tienda y referencia**")
            left, right = st.columns(2)
            retailer = left.text_input("Tienda", key="purchase_retailer")
            reference = right.text_input(
                "Referencia del pedido",
                key="purchase_reference",
                help="Evita registrar dos veces el mismo pedido.",
            )
            return_by = left.date_input(
                "Se puede devolver hasta (opcional)",
                None,
                key="purchase_return_by",
                format="DD/MM/YYYY",
                help="El último día que admite la tienda. Te avisa una semana antes si sigue "
                "sin vender.",
            )
            submitted = st.form_submit_button("Revisar compra")
        if not submitted:
            return
        try:
            data = {
                "variant_id": variant_id,
                "quantity": int(quantity),
                "unit_purchase_price_minor": amount(price, "Precio por unidad"),
                "inbound_shipping_minor": amount(inbound, "Envío"),
                "taxes_minor": amount(taxes, "Impuestos"),
                "other_costs_minor": amount(other, "Otros costes"),
                "status": status,
                "purchase_at": _moment(day, page.settings),
                "return_by_at": _end_of_day(return_by, page.settings),
                "retailer": retailer,
                "order_reference": reference,
            }
        except ValueError as exc:
            st.error(str(exc))
            return
        _keep_draft("purchase", "purchase_", data)


def _purchase_review(page: Page, data: dict[str, Any]) -> None:
    session, settings = page.session, page.settings
    variant = products.get_variant(session, data["variant_id"])
    status = data["status"]
    total = AcquisitionCosts(
        unit_price_minor=data["unit_purchase_price_minor"],
        inbound_shipping_minor=data["inbound_shipping_minor"],
        taxes_minor=data["taxes_minor"],
        other_costs_minor=data["other_costs_minor"],
        quantity=data["quantity"],
    ).total_minor
    # Guarda con qué estimación se decidió; si la compra ya está hecha, la cierra.
    matching = [
        o.id for o in opportunities.list_opportunities(session) if o.variant_id == variant.id
    ]
    linked = matching[0] if matching else None
    check = check_limits(
        session,
        settings.capital,
        variant=variant,
        quantity=data["quantity"],
        cost_minor=total,
        currency=BASE_CURRENCY,
        simulation=settings.simulation_mode,
        opportunity_id=linked,
    )
    moment = data["purchase_at"]
    no_date = "sin fecha" if status == PurchaseStatus.PLANNED else "ahora mismo"
    facts = {
        "Producto": products.variant_label(variant),
        "Unidades": str(data["quantity"]),
        "Precio por unidad": money(data["unit_purchase_price_minor"], BASE_CURRENCY),
        "Envío, impuestos y otros": " + ".join(
            money(data[name], BASE_CURRENCY)
            for name in ("inbound_shipping_minor", "taxes_minor", "other_costs_minor")
        ),
        "Coste total": money(total, BASE_CURRENCY),
        "Coste real por unidad": _unit_costs(total, data["quantity"]),
        "Estado": status_text(status),
        "Fecha": local_time(moment, settings.timezone) if moment else no_date,
        "Tienda": data["retailer"].strip() or "sin indicar",
        "Se puede devolver hasta": day_text(data["return_by_at"], settings) or "sin indicar",
        "Referencia": data["order_reference"].strip() or "sin indicar",
        "Estimación con la que se comparará": f"oportunidad {linked}" if linked else "ninguna",
        "Modo": _mode(settings.simulation_mode),
    }
    ignore = False
    if check.blocking:
        st.warning(f"Supera un límite de capital: {'; '.join(check.blocking)}.")
        if status in COMMITTING_STATUSES:
            ignore = st.checkbox(IGNORE_LIMITS, key="purchase_ignore_limits")
    notes = list(check.warnings)
    if status in PURCHASE_EFFECTS:
        notes.append(PURCHASE_EFFECTS[status])

    def save() -> str:
        purchase = inventory.create_purchase(
            session,
            **data,
            opportunity_id=linked,
            simulation=settings.simulation_mode,
            limits=settings.capital,
            ignore_limits=ignore,
            idempotency_key=idempotency_key("purchase"),
        )
        st.session_state["move_purchase"] = purchase.id  # lo siguiente será cambiar su estado
        return _with_warnings(f"Compra {purchase.id} registrada.", purchase)

    _review("purchase", "Revisa la compra", facts, notes, "Guardar compra", save, session)


def _unit_costs(total_minor: int, quantity: int) -> str:
    """Si no es exacto, algunas unidades cuestan un céntimo más: se dice cuántas."""
    groups = allocate_unit_costs(total_minor, quantity)
    if len(groups) == 1:
        return money(groups[0][1], BASE_CURRENCY)
    return " y ".join(f"{units} a {money(cost, BASE_CURRENCY)}" for units, cost in groups)


def _with_warnings(message: str, purchase: Purchase) -> str:
    return " ".join((message, *purchase.limit_warnings))


def can_move_purchase(purchase: Purchase) -> bool:
    return bool(inventory.PURCHASE_TRANSITIONS[PurchaseStatus(purchase.status)])


def can_move_sale(sale: Sale) -> bool:
    return bool(inventory.SALE_TRANSITIONS[SaleStatus(sale.status)])


def _movable_text(record: Purchase | Sale, variant: Variant) -> str:
    return f"{record.id} · {products.variant_label(variant)} · {status_text(record.status)}"


def purchase_status_form(page: Page, purchases: list[Purchase]) -> None:
    session, settings = page.session, page.settings
    movable = {p.id: p for p in purchases if can_move_purchase(p)}
    if not movable:
        return
    with form_expander("Cambiar el estado de una compra", "purchase_status_expander"):
        purchase_id = st.selectbox(
            "Compra",
            list(movable),
            format_func=texts(movable, lambda i: _movable_text(movable[i], movable[i].variant)),
            key="move_purchase",
        )
        purchase = movable[purchase_id]
        allowed = inventory.PURCHASE_TRANSITIONS[PurchaseStatus(purchase.status)]
        options = [s for s in PurchaseStatus if s in allowed]
        received = PurchaseStatus.RECEIVED
        status = st.selectbox(
            "Nuevo estado",
            options,
            index=options.index(received) if page.simple and received in options else 0,
            format_func=status_text,
            key=f"move_purchase_status_{purchase_id}",
        )
        _change_summary(
            f"Compra {purchase_id}",
            purchase.status,
            status_text(status),
            PURCHASE_EFFECTS[status],
            settings,
        )
        ignore = False
        if status in COMMITTING_STATUSES and purchase.status == PurchaseStatus.PLANNED:
            ignore = st.checkbox(IGNORE_LIMITS, key="move_ignore_limits")
        confirmed = status not in FINAL_PURCHASE or st.checkbox(
            f"Confirmo el cambio a «{status_text(status)}». No se puede deshacer.",
            key=f"confirm_purchase_{purchase_id}_{status}",
        )
        if st.button("Cambiar estado", key="move_purchase_button", disabled=not confirmed):

            def move() -> str:
                moved = inventory.change_purchase_status(
                    session,
                    purchase_id,
                    status,
                    simulation=settings.simulation_mode,
                    limits=settings.capital,
                    ignore_limits=ignore,
                )
                return _with_warnings(
                    f"Compra {purchase_id}: {status_text(status).lower()}.", moved
                )

            submit(session, move)


def _change_summary(title: str, before: str, after: str, effect: str, settings: Settings) -> None:
    st.markdown(f"**{title} ({_mode(settings.simulation_mode)}): {status_text(before)} → {after}**")
    st.caption(effect)


# --- Ventas -------------------------------------------------------------------


def _lot_text(lot: InventoryLot, *, simple: bool) -> str:
    name, left = products.variant_label(lot.variant), f"{lot.quantity_available} disponibles"
    if simple:
        return f"{name} · {left} · compra {lot.purchase_id}"
    return f"{lot.id} · {name} · {left} · {lot.currency}"


def sale_form(page: Page, lots: list[InventoryLot]) -> None:
    if not lots:
        st.info("Para anotar un anuncio o una venta hace falta una compra recibida con unidades.")
        return
    by_id = {lot.id: lot for lot in lots}
    with form_expander("Registrar un anuncio o una venta", "sale_expander"):
        draft = st.session_state.get(draft_key("sale"))
        if draft and draft["data"]["inventory_lot_id"] in by_id:
            data = draft["data"]
            _sale_review(page, by_id[data["inventory_lot_id"]], data)
            return
        with st.form("sale"):
            st.caption("Los importes son el total de la venta. ResellBot no publica ni vende.")
            st.markdown("**Producto**")
            left, right = st.columns([3, 1])
            lot_id = left.selectbox(
                "Lo que vendes" if page.simple else "Lote",
                list(by_id),
                format_func=texts(by_id, lambda i: _lot_text(by_id[i], simple=page.simple)),
                key="sale_lot",
            )
            quantity = right.number_input("Unidades", min_value=1, value=1, key="sale_quantity")
            st.markdown(f"**Importe y costes{'' if page.simple else ', en la moneda del lote'}**")
            left, right = st.columns(2)
            gross = left.text_input("Importe total", key="sale_gross")
            fee = right.text_input("Comisión total", "0", key="sale_fee", help=FEE_HELP)
            shipping = left.text_input("Envío de salida", "0", key="sale_shipping")
            other = right.text_input("Otros costes", "0", key="sale_other")
            st.markdown("**Estado y fecha**")
            left, right = st.columns(2)
            status = left.selectbox(
                "Estado",
                [SaleStatus.LISTED, SaleStatus.SOLD_PENDING, SaleStatus.COMPLETED],
                format_func=status_text,
                key="sale_status",
                help="«Anunciada» no descuenta existencias. El cobro se marca después.",
            )
            day = right.date_input(
                "Fecha de venta",
                None,
                key="sale_day",
                format="DD/MM/YYYY",
                help="Vacía: ahora mismo. Un anuncio no lleva fecha de venta.",
            )
            settled = st.checkbox(
                "Ya la he cobrado",
                key="sale_settled",
                help="Solo con «Completada», como al vender en mano. Se apunta cobrada el día de "
                "la venta. Si cobras más tarde, márcalo después en «Actualizar una venta».",
            )
            st.markdown("**Plataforma y referencia**")
            left, right = st.columns(2)
            marketplace = left.text_input("Dónde", key="sale_marketplace")
            reference = right.text_input("Referencia de la venta", key="sale_reference")
            submitted = st.form_submit_button("Revisar venta")
        if not submitted:
            return
        currency = by_id[lot_id].currency
        try:
            if status == SaleStatus.LISTED and day:
                raise ValueError("Un anuncio no lleva fecha de venta: déjala vacía")
            if settled and status != SaleStatus.COMPLETED:
                raise ValueError("Para marcarla como cobrada, el estado debe ser «Completada»")
            gross_minor = amount(gross, "Importe total", currency)
            moment = _moment(day, page.settings)
            data = {
                "inventory_lot_id": lot_id,
                "quantity": int(quantity),
                "gross_sale_minor": gross_minor,
                "platform_fee_minor": _fee(fee, gross_minor, currency),
                "outbound_shipping_minor": amount(shipping, "Envío", currency),
                "other_costs_minor": amount(other, "Otros costes", currency),
                "status": status,
                "sold_at": moment,
                "settled_at": (moment or datetime.now(UTC)) if settled else None,
                "marketplace": marketplace,
                "sale_reference": reference,
            }
        except ValueError as exc:
            st.error(str(exc))
            return
        _keep_draft("sale", "sale_", data)


def _sale_review(page: Page, lot: InventoryLot, data: dict[str, Any]) -> None:
    session, settings, currency = page.session, page.settings, lot.currency
    status, moment = data["status"], data["sold_at"]
    net = net_sale_revenue(
        data["gross_sale_minor"],
        data["platform_fee_minor"],
        data["outbound_shipping_minor"],
        0,
        data["other_costs_minor"],
    )
    facts = {
        "Producto": products.variant_label(lot.variant),
        **(
            {"Disponibles": str(lot.quantity_available)}
            if page.simple
            else {"Lote": f"{lot.id}, con {lot.quantity_available} disponibles"}
        ),
        "Unidades": str(data["quantity"]),
        "Importe total": money(data["gross_sale_minor"], currency),
        "Comisión, envío y otros": " + ".join(
            money(data[name], currency)
            for name in ("platform_fee_minor", "outbound_shipping_minor", "other_costs_minor")
        ),
        "Quedaría después de esos costes": money(net, currency),
        "Lo que te costó cada unidad" if page.simple else "Coste por unidad del lote": money(
            lot.unit_cost_basis_minor, currency
        ),
        "Estado": status_text(status),
        "Fecha de venta": (
            "no se ha vendido"
            if status == SaleStatus.LISTED
            else local_time(moment, settings.timezone)
            if moment
            else "ahora mismo"
        ),
        "Cobrada": "sí" if data["settled_at"] else "todavía no",
        "Dónde": data["marketplace"].strip() or "sin indicar",
        "Referencia": data["sale_reference"].strip() or "sin indicar",
        "Modo": _mode(settings.simulation_mode),
    }

    def save() -> str:
        sale = inventory.create_sale(
            session,
            **data,
            simulation=settings.simulation_mode,
            idempotency_key=idempotency_key("sale"),
        )
        st.session_state["move_sale"] = sale.id
        kind = "Anuncio" if status == SaleStatus.LISTED else "Venta"
        return f"{kind} {sale.id}: guardado como «{status_text(status)}»."

    effect = SETTLED_EFFECT if data["settled_at"] else SALE_EFFECTS[status]
    _review("sale", "Revisa la venta", facts, [effect], "Guardar venta", save, session)


def sale_status_form(page: Page, sales: list[Sale]) -> None:
    session, simulation = page.session, page.settings.simulation_mode
    movable = {s.id: s for s in sales if can_move_sale(s)}
    if not movable:
        return
    with form_expander("Actualizar una venta", "sale_update_expander"):
        sale_id = st.selectbox(
            "Venta",
            list(movable),
            format_func=texts(
                movable, lambda i: _movable_text(movable[i], movable[i].inventory_lot.variant)
            ),
            key="move_sale",
        )
        sale = movable[sale_id]
        current = SaleStatus(sale.status)
        actions: dict[str, SaleStatus | None] = {
            status_text(s): s for s in SaleStatus if s in inventory.SALE_TRANSITIONS[current]
        }
        if current is SaleStatus.COMPLETED and sale.settled_at is None:
            actions = {SETTLE: None, **actions}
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
                stored = editable_amount(getattr(sale, name), sale.currency)
                tip = FEE_HELP if name == "platform_fee_minor" else None
                fields[name] = st.text_input(title, stored, key=f"{name}_{sale_id}", help=tip)
        restock = False
        if status is SaleStatus.REFUNDED:
            fields["refund_minor"] = st.text_input("Importe reembolsado", key=f"refund_{sale_id}")
            restock = st.checkbox("Las unidades vuelven al stock", key=f"restock_{sale_id}")
        _change_summary(
            f"Venta {sale_id}",
            sale.status,
            "Cobrada" if status is None else status_text(status),
            "Pasa a contar como beneficio realizado, con la fecha de ahora."
            if status is None
            else SALE_EFFECTS[status],
            page.settings,
        )
        confirmed = status not in FINAL_SALE or st.checkbox(
            f"Confirmo el cambio a «{action}». No se puede deshacer.",
            key=f"confirm_sale_{sale_id}_{status}",
        )
        if st.button("Guardar cambio", key="move_sale_button", disabled=not confirmed):

            def move() -> str:
                changes = {
                    name: amount(text, "Importe", sale.currency)
                    for name, text in fields.items()
                    if name != "platform_fee_minor"
                }
                if "platform_fee_minor" in fields:
                    changes["platform_fee_minor"] = _fee(
                        fields["platform_fee_minor"], changes["gross_sale_minor"], sale.currency
                    )
                changes |= (
                    {"settled_at": datetime.now(UTC)} if status is None else {"status": status}
                )
                inventory.update_sale(
                    session, sale_id, changes, simulation=simulation, restock=restock
                )
                done = "cobrada" if status is None else status_text(status).lower()
                return f"Venta {sale_id}: {done}."

            submit(session, move)


# --- Correcciones -------------------------------------------------------------


def correction_form(page: Page, kind: RecordType, record: Purchase | Sale) -> None:
    form = f"fix_{kind.value}_{record.id}"
    draft = st.session_state.get(draft_key(form))
    if draft:
        _correction_review(page, form, kind, record, draft["data"])
        return
    is_purchase = kind is RecordType.PURCHASE
    if is_purchase:
        amounts = inventory.PURCHASE_COSTS
        words, dates = ("retailer", "order_reference"), ("purchase_at", "return_by_at")
    else:
        amounts = inventory.SALE_AMOUNTS
        words, dates = ("marketplace", "sale_reference"), ("sold_at", "settled_at")
    with st.form(form):
        left, right = st.columns(2)
        left.markdown("**Importes**")
        written = {
            name: left.text_input(
                f"{FIELD_LABELS[name]} ({record.currency})",
                editable_amount(getattr(record, name), record.currency),
                key=f"{form}_{name}",
            )
            for name in amounts
        }
        right.markdown("**Datos y fechas**")
        quantity = None
        if is_purchase and record.status != PurchaseStatus.RECEIVED.value:
            quantity = right.number_input(
                "Unidades", min_value=1, value=record.quantity, key=f"{form}_quantity"
            )
        named = {
            name: right.text_input(
                FIELD_LABELS[name], getattr(record, name) or "", key=f"{form}_{name}"
            )
            for name in words
        }
        days = {
            name: right.date_input(
                FIELD_LABELS[name],
                _day(getattr(record, name), page.settings),
                key=f"{form}_{name}",
                format="DD/MM/YYYY",
            )
            for name in dates
        }
        reason = st.text_input("Motivo de la corrección (obligatorio)", key=f"{form}_reason")
        submitted = st.form_submit_button("Revisar corrección")
    if not submitted:
        return
    try:
        changes: dict[str, Any] = {
            name: amount(text, FIELD_LABELS[name], record.currency)
            for name, text in written.items()
        }
        changes |= {name: text.strip() or None for name, text in named.items()}
        if quantity is not None:
            changes["quantity"] = int(quantity)
        changes = _with_dates(page.settings, record, changes, days)
        if not changes:
            raise ValueError("No has cambiado ningún dato")
        if not reason.strip():
            raise ValueError("Escribe el motivo de la corrección")
    except ValueError as exc:
        st.error(str(exc))
        return
    _keep_draft(form, form, {"changes": changes, "reason": reason})


def _with_dates(
    settings: Settings,
    record: Purchase | Sale,
    changes: dict[str, Any],
    days: dict[str, date | None],
) -> dict[str, Any]:
    """Añade las fechas tocadas y deja solo lo que cambia. Las no tocadas conservan su hora."""
    changes = changes | {
        name: _end_of_day(day, settings) if name == "return_by_at" else _moment(day, settings)
        for name, day in days.items()
        if day != _day(getattr(record, name), settings)
    }
    settled = changes.get("settled_at")
    sold = changes.get("sold_at", getattr(record, "sold_at", None))
    if settled and sold and settled.date() == sold.date():
        changes["settled_at"] = max(settled, sold)  # mismo día: la hora no se conoce
    return {name: value for name, value in changes.items() if value != getattr(record, name)}


def _correction_review(
    page: Page, form: str, kind: RecordType, record: Purchase | Sale, data: dict[str, Any]
) -> None:
    is_purchase = kind is RecordType.PURCHASE
    facts = {
        FIELD_LABELS[name]: " → ".join(
            field_text(page, name, value, record.currency) for value in (getattr(record, name), new)
        )
        for name, new in data["changes"].items()
    }
    facts["Motivo"] = data["reason"]
    notes = ["El valor anterior y el motivo quedan en el historial, que no se puede borrar."]
    if is_purchase and record.status == PurchaseStatus.RECEIVED:
        notes.append(
            "La compra ya está recibida: el coste se reparte de nuevo entre sus unidades y puede "
            "cambiar el beneficio de sus ventas."
        )
    correct = inventory.correct_purchase if is_purchase else inventory.correct_sale

    def save() -> str:
        correct(
            page.session,
            record.id,
            data["changes"],
            reason=data["reason"],
            simulation=page.settings.simulation_mode,
        )
        return "Corrección guardada en el historial."

    title = f"Revisa la corrección de la {'compra' if is_purchase else 'venta'} {record.id}"
    _review(form, title, facts, notes, "Guardar corrección", save, page.session)


def _day(value: datetime | None, settings: Settings) -> date | None:
    return value.astimezone(settings.timezone).date() if value else None


def day_text(value: datetime | None, settings: Settings) -> str:
    """Solo el día, para las fechas sin hora. Vacío si no hay."""
    day = _day(value, settings)
    return f"{day:%d/%m/%Y}" if day else ""


def _end_of_day(day: date | None, settings: Settings) -> datetime | None:
    """Un plazo cuenta entero su último día."""
    return local_to_utc(day, time(23, 59), settings.timezone)


def _moment(day: date | None, settings: Settings) -> datetime | None:
    """Mediodía local del día elegido, sin pasar de ahora."""
    moment = local_to_utc(day, time(12), settings.timezone)
    today = datetime.now(settings.timezone).date()
    return min(moment, datetime.now(UTC)) if moment and day == today else moment
