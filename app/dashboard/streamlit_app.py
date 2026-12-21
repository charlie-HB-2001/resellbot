"""Panel local. Presenta datos y llama a los casos de uso; no contiene fórmulas.

Ejecutar desde la raíz del proyecto: ``streamlit run app/dashboard/streamlit_app.py``
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import streamlit as st
from sqlalchemy import inspect
from sqlalchemy.orm import Session, sessionmaker

from app.application import alerts, connectors, drops, inventory, opportunities, products
from app.application.errors import ApplicationError
from app.application.market_data import import_observations
from app.config import Settings, get_settings
from app.dashboard.formatting import (
    amount,
    label,
    local_time,
    local_to_utc,
    money,
    percent_to_basis_points,
)
from app.domain.models import (
    Category,
    Condition,
    OpportunityStatus,
    PurchaseStatus,
    ReleaseStatus,
    SaleStatus,
    SourceType,
)
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.domain.scoring import percent
from app.infrastructure.connectors.base import ConnectorError, FetchScope
from app.infrastructure.connectors.manual_csv import ManualCsvConnector
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.models import InventoryLot, Purchase, Sale, Variant
from app.infrastructure.database.session import create_db_engine, create_session_factory
from app.infrastructure.telegram.client import build_notifier

ALERT_MESSAGES = {
    alerts.AlertOutcome.SENT: "Alerta enviada por Telegram.",
    alerts.AlertOutcome.FAILED: "No se pudo enviar la alerta; queda pendiente.",
    alerts.AlertOutcome.COOLDOWN: "Ya se avisó de esta variante en las últimas 24 horas.",
}


@st.cache_resource
def _session_factory(database_url: str) -> sessionmaker[Session]:
    return create_session_factory(create_db_engine(database_url))


def _submit(session: Session, action: Callable[[], str]) -> None:
    """Ejecuta una acción del usuario: confirma y avisa, o muestra el error."""
    try:
        message = action()
        session.commit()
    except (ApplicationError, ConnectorError, ValueError) as exc:
        session.rollback()
        st.error(str(exc))
        return
    st.session_state["flash"] = message
    st.rerun()


def _variants(session: Session) -> dict[int, Variant]:
    return {v.id: v for product in products.list_products(session) for v in product.variants}


def _variant_select(variants: dict[int, Variant], key: str) -> int | None:
    return st.selectbox(
        "Variante",
        list(variants),
        format_func=lambda i: products.variant_label(variants[i]),
        key=key,
    )


# --- Oportunidades ---------------------------------------------------------


def _opportunities_tab(session: Session, settings: Settings) -> None:
    st.caption(opportunities.ESTIMATE_WARNING)
    found = opportunities.list_opportunities(session)
    if found:
        st.dataframe(
            [
                {
                    "Puntuación": o.score,
                    "Producto": products.variant_label(o.variant),
                    "Coste": money(o.estimated_acquisition_cost_minor, o.currency),
                    "Venta estimada": money(o.estimated_sale_price_minor, o.currency),
                    "Beneficio estimado": money(o.estimated_profit_minor, o.currency),
                    "ROI estimado": percent(o.estimated_roi_basis_points),
                    "Confianza": label(o.confidence),
                    "Estado": label(o.status),
                    "Datos": "FICTICIOS" if o.uses_demo_data else "Reales",
                    "Calculada": local_time(o.calculated_at, settings.timezone),
                }
                for o in found
            ],
            hide_index=True,
        )
        by_id = {o.id: o for o in found}
        chosen = st.selectbox(
            "Ver el cálculo de",
            list(by_id),
            format_func=lambda i: products.variant_label(by_id[i].variant),
            key="opportunity",
        )
        st.text(by_id[chosen].explanation or "Sin explicación guardada")
        if st.button("Descartar esta oportunidad", key="dismiss"):

            def dismiss() -> str:
                opportunities.set_opportunity_status(session, chosen, OpportunityStatus.DISMISSED)
                return "Oportunidad descartada."

            _submit(session, dismiss)
    else:
        st.info("No hay oportunidades abiertas. Calcula una con el formulario.")

    st.subheader("Calcular oportunidad")
    variants = _variants(session)
    if not variants:
        st.info("Primero crea un producto con una variante o importa datos en «Productos».")
        return
    with st.form("calculate"):
        variant_id = _variant_select(variants, "calc_variant")
        condition = st.selectbox(
            "Condición", [Condition.NEW, Condition.USED], format_func=label, key="calc_condition"
        )
        left, right = st.columns(2)
        price = left.text_input("Precio de compra (EUR)", key="calc_price")
        inbound = left.text_input("Envío de entrada (EUR)", "0", key="calc_inbound")
        taxes = left.text_input("Impuestos (EUR)", "0", key="calc_taxes")
        other_in = left.text_input("Otros costes de compra (EUR)", "0", key="calc_other_in")
        fee = right.text_input("Comisión de venta (%)", key="calc_fee")
        fixed = right.text_input("Comisión fija (EUR)", "0", key="calc_fixed")
        outbound = right.text_input("Envío de salida (EUR)", key="calc_outbound")
        other_out = right.text_input("Otros costes de venta (EUR)", "0", key="calc_other_out")
        submitted = st.form_submit_button("Calcular")
    if submitted:

        def calculate() -> str:
            opportunity = opportunities.calculate_opportunity(
                session,
                variant_id,
                AcquisitionCosts(
                    unit_price_minor=amount(price, "Precio de compra"),
                    inbound_shipping_minor=amount(inbound, "Envío de entrada"),
                    taxes_minor=amount(taxes, "Impuestos"),
                    other_costs_minor=amount(other_in, "Otros costes de compra"),
                ),
                SellingCosts(
                    fee_basis_points=percent_to_basis_points(fee, "Comisión de venta"),
                    fixed_fee_minor=amount(fixed, "Comisión fija"),
                    outbound_shipping_minor=amount(outbound, "Envío de salida"),
                    other_costs_minor=amount(other_out, "Otros costes de venta"),
                ),
                condition=condition,
            )
            session.commit()
            outcome = alerts.alert_opportunity(
                session,
                opportunity,
                build_notifier(settings),
                min_score=settings.alert_min_score,
                simulation=settings.simulation_mode,
            )
            message = f"Oportunidad calculada: {opportunity.score}/100."
            return " ".join(filter(None, (message, ALERT_MESSAGES.get(outcome))))

        _submit(session, calculate)


# --- Inventario ------------------------------------------------------------


def _inventory_tab(session: Session, settings: Settings) -> None:
    simulation = settings.simulation_mode
    for total in inventory.inventory_summary(session, simulation=simulation):
        columns = st.columns(4)
        columns[0].metric("Unidades en stock", total.units_in_stock)
        columns[1].metric("Coste del stock", money(total.stock_cost_minor, total.currency))
        columns[2].metric("Beneficio realizado", money(total.realized_profit_minor, total.currency))
        columns[3].metric("Ventas sin liquidar", total.unsettled_sales)
        if total.refunded_net_minor:
            st.caption(
                "Ventas reembolsadas, resultado aparte del beneficio: "
                + money(total.refunded_net_minor, total.currency)
            )

    lots = inventory.list_lots(session, simulation=simulation)
    purchases = inventory.list_purchases(session, simulation=simulation)
    sales = inventory.list_sales(session, simulation=simulation)

    st.subheader("Existencias")
    if lots:
        st.dataframe(
            [
                {
                    "Lote": lot.id,
                    "Producto": products.variant_label(lot.variant),
                    "Disponibles": lot.quantity_available,
                    "Coste por unidad": money(lot.unit_cost_basis_minor, lot.currency),
                    "Condición": label(lot.condition),
                }
                for lot in lots
            ],
            hide_index=True,
        )
    else:
        st.info("No hay existencias.")
    _sale_form(session, lots, simulation)

    st.subheader("Compras")
    if purchases:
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
                }
                for p in purchases
            ],
            hide_index=True,
        )
        _purchase_status_form(session, purchases, simulation)
    _purchase_form(session, simulation)

    st.subheader("Ventas")
    if sales:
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
                }
            )
        st.dataframe(rows, hide_index=True)
        _sale_status_form(session, sales, simulation)
    else:
        st.info("No hay ventas.")


def _purchase_form(session: Session, simulation: bool) -> None:
    variants = _variants(session)
    if not variants:
        return
    with st.expander("Registrar una compra"), st.form("purchase"):
        st.caption("Solo anota una compra que ya has hecho tú. ResellBot no compra.")
        variant_id = _variant_select(variants, "purchase_variant")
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
        submitted = st.form_submit_button("Guardar compra")
    if submitted:

        def save() -> str:
            # Una compra ya hecha cierra la oportunidad abierta de esa variante.
            matching = [
                o.id
                for o in opportunities.list_opportunities(session)
                if o.variant_id == variant_id
            ]
            linked = matching[0] if matching and status is not PurchaseStatus.PLANNED else None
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
                simulation=simulation,
            )
            return f"Compra {purchase.id} registrada."

        _submit(session, save)


def _purchase_status_form(session: Session, purchases: list[Purchase], simulation: bool) -> None:
    movable = {
        p.id: p for p in purchases if inventory.PURCHASE_TRANSITIONS[PurchaseStatus(p.status)]
    }
    if not movable:
        return
    with st.expander("Cambiar el estado de una compra"):
        purchase_id = st.selectbox(
            "Compra",
            list(movable),
            format_func=lambda i: f"{i} · {products.variant_label(movable[i].variant)}",
            key="move_purchase",
        )
        allowed = inventory.PURCHASE_TRANSITIONS[PurchaseStatus(movable[purchase_id].status)]
        status = st.selectbox(
            "Nuevo estado",
            [s for s in PurchaseStatus if s in allowed],
            format_func=label,
            key=f"move_purchase_status_{purchase_id}",
        )
        if st.button("Cambiar estado", key="move_purchase_button"):

            def move() -> str:
                inventory.change_purchase_status(
                    session, purchase_id, status, simulation=simulation
                )
                return f"Compra {purchase_id}: {label(status).lower()}."

            _submit(session, move)


def _sale_form(session: Session, lots: list[InventoryLot], simulation: bool) -> None:
    if not lots:
        return
    by_id = {lot.id: lot for lot in lots}
    with st.expander("Registrar un anuncio o una venta"), st.form("sale"):
        st.caption("Los importes son el total de la venta. ResellBot no publica ni vende.")
        lot_id = st.selectbox(
            "Lote",
            list(by_id),
            format_func=lambda i: (
                f"{i} · {products.variant_label(by_id[i].variant)} · "
                f"{by_id[i].quantity_available} disponibles · {by_id[i].currency}"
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
            )
            return f"Venta {sale.id} registrada."

        _submit(session, save)


def _sale_status_form(session: Session, sales: list[Sale], simulation: bool) -> None:
    movable = {s.id: s for s in sales if inventory.SALE_TRANSITIONS[SaleStatus(s.status)]}
    if not movable:
        return
    with st.expander("Actualizar una venta"):
        sale_id = st.selectbox(
            "Venta",
            list(movable),
            format_func=lambda i: (
                f"{i} · {products.variant_label(movable[i].inventory_lot.variant)}"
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

            _submit(session, move)


# --- Lanzamientos ----------------------------------------------------------


def _drops_tab(session: Session, settings: Settings) -> None:
    confirmed_only = st.checkbox("Solo confirmados", key="confirmed_only")
    found = drops.list_drops(session, confirmed_only=confirmed_only)
    if found:
        st.dataframe(
            [
                {
                    "Producto": f"{d.product.brand} {d.product.name}",
                    "Fecha": local_time(d.release_at, settings.timezone),
                    "Estado": label(d.release_status),
                    "Precio oficial": money(d.retail_price_minor, d.currency),
                    "Fuente": d.source.name,
                    "Verificado": local_time(d.last_verified_at, settings.timezone),
                    "Enlace": d.official_url,
                }
                for d in found
            ],
            hide_index=True,
            column_config={"Enlace": st.column_config.LinkColumn()},
        )
    else:
        st.info("No hay lanzamientos.")

    with st.expander("Añadir una fuente"), st.form("source"):
        name = st.text_input("Nombre", key="source_name")
        kind = st.selectbox(
            "Tipo",
            [SourceType.OFFICIAL, SourceType.MARKETPLACE, SourceType.MANUAL_IMPORT],
            format_func=label,
            key="source_type",
        )
        if st.form_submit_button("Guardar fuente"):

            def save_source() -> str:
                drops.create_source(session, name=name, source_type=kind)
                return "Fuente guardada."

            _submit(session, save_source)

    catalog = {p.id: p for p in products.list_products(session)}
    sources = {s.id: s for s in drops.list_sources(session)}
    if not catalog or not sources:
        st.info("Para añadir un lanzamiento hacen falta un producto y una fuente.")
        return
    with st.expander("Añadir un lanzamiento"), st.form("drop"):
        product_id = st.selectbox(
            "Producto",
            list(catalog),
            format_func=lambda i: f"{catalog[i].brand} {catalog[i].name}",
            key="drop_product",
        )
        source_id = st.selectbox(
            "Fuente", list(sources), format_func=lambda i: sources[i].name, key="drop_source"
        )
        status = st.selectbox("Estado", list(ReleaseStatus), format_func=label, key="drop_status")
        day = st.date_input("Fecha (vacía si no se conoce)", value=None, key="drop_day")
        hour = st.time_input(f"Hora ({settings.app_timezone})", value=None, key="drop_hour")
        price = st.text_input("Precio oficial en EUR (vacío si no se conoce)", key="drop_price")
        url = st.text_input("Enlace oficial", key="drop_url")
        if st.form_submit_button("Guardar lanzamiento"):

            def save_drop() -> str:
                drops.create_drop(
                    session,
                    product_id=product_id,
                    source_id=source_id,
                    release_status=status,
                    release_at=local_to_utc(day, hour, settings.timezone),
                    retail_price_minor=amount(price, "Precio oficial") if price.strip() else None,
                    official_url=url.strip() or None,
                )
                return "Lanzamiento guardado."

            _submit(session, save_drop)


# --- Productos y datos -----------------------------------------------------


def _products_tab(session: Session, settings: Settings) -> None:
    catalog = products.list_products(session)
    if catalog:
        st.dataframe(
            [
                {
                    "Producto": f"{p.brand} {p.name}",
                    "Categoría": label(p.category),
                    "Tallas": ", ".join(v.size for v in p.variants) or "Ninguna",
                    "SKU": ", ".join(sorted({v.sku for v in p.variants if v.sku})) or "—",
                }
                for p in catalog
            ],
            hide_index=True,
        )
    with st.expander("Añadir un producto"), st.form("product"):
        brand = st.text_input("Marca", key="product_brand")
        name = st.text_input("Nombre", key="product_name")
        category = st.selectbox(
            "Categoría", [None, *Category], format_func=label, key="product_category"
        )
        if st.form_submit_button("Guardar producto"):

            def save_product() -> str:
                products.create_product(session, brand=brand, name=name, category=category)
                return "Producto guardado."

            _submit(session, save_product)
    if catalog:
        by_id = {p.id: p for p in catalog}
        with st.expander("Añadir una variante"), st.form("variant"):
            product_id = st.selectbox(
                "Producto",
                list(by_id),
                format_func=lambda i: f"{by_id[i].brand} {by_id[i].name}",
                key="variant_product",
            )
            size = st.text_input("Talla con su sistema (p. ej. EU 42)", key="variant_size")
            sku = st.text_input("SKU", key="variant_sku")
            color = st.text_input("Color", key="variant_color")
            if st.form_submit_button("Guardar variante"):

                def save_variant() -> str:
                    products.create_variant(session, product_id, size=size, sku=sku, colorway=color)
                    return "Variante guardada."

                _submit(session, save_variant)

    st.subheader("Datos de mercado")
    uploaded = st.file_uploader("Importar observaciones desde CSV", type="csv", key="csv")
    if uploaded is not None and st.button("Importar", key="import_csv"):

        def import_csv() -> str:
            connector = ManualCsvConnector(uploaded.getvalue().decode("utf-8"))
            return import_observations(session, connector.fetch(FetchScope())).summary()

        _submit(session, import_csv)
    for key, connector in build_connectors().items():
        info = connector.info
        st.markdown(f"**{info.source_name}**: {info.permission_note}.")
        if st.button("Cargar datos de esta fuente", key=f"run_{key}"):

            def run(connector=connector) -> str:
                return connectors.run_connector(session, connector).message

            _submit(session, run)


# --- Página ----------------------------------------------------------------


def main() -> None:
    st.set_page_config(page_title="ResellBot", layout="wide")
    settings = get_settings()
    st.title("ResellBot")
    if settings.simulation_mode:
        st.warning(
            "Modo simulación: lo que registres se guarda como simulado, aparte de lo real. "
            "Para registrar operaciones reales, pon SIMULATION_MODE=false y reinicia."
        )
    else:
        st.info("Modo real: registras compras y ventas tuyas. ResellBot nunca compra ni vende.")
    with _session_factory(settings.database_url)() as session:
        columns = {c["name"] for c in _purchase_columns(session)}
        if "is_simulated" not in columns:
            st.error("La base de datos no está al día. Ejecuta: python scripts/init_db.py")
            st.stop()
        if flash := st.session_state.pop("flash", None):
            st.success(flash)
        tabs = st.tabs(["Oportunidades", "Inventario", "Lanzamientos", "Productos"])
        renderers = (_opportunities_tab, _inventory_tab, _drops_tab, _products_tab)
        for tab, render in zip(tabs, renderers, strict=True):
            with tab:
                render(session, settings)


def _purchase_columns(session: Session) -> list[dict]:
    inspector = inspect(session.get_bind())
    return inspector.get_columns("purchases") if inspector.has_table("purchases") else []


main()
