"""Panel local. Presenta datos y llama a los casos de uso; no contiene fórmulas.

Ejecutar desde la raíz del proyecto: ``streamlit run app/dashboard/streamlit_app.py``
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import streamlit as st
from sqlalchemy import inspect
from sqlalchemy.orm import Session, sessionmaker

from app.application import (
    alerts,
    backtesting,
    connectors,
    drops,
    fees,
    inventory,
    opportunities,
    products,
)
from app.application.errors import ApplicationError
from app.application.market_data import add_manual_observation, import_observations
from app.config import Settings, get_settings
from app.dashboard.formatting import (
    amount,
    label,
    local_time,
    local_to_utc,
    money,
    optional_amount,
    percent_to_basis_points,
)
from app.domain.models import (
    Category,
    Condition,
    ObservationType,
    OpportunityStatus,
    PurchaseStatus,
    Recommendation,
    ReleaseStatus,
    SaleStatus,
    SourceType,
)
from app.domain.money import BASE_CURRENCY, CURRENCY_EXPONENTS
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.domain.scoring import percent
from app.infrastructure.connectors.base import ConnectorError, FetchScope
from app.infrastructure.connectors.manual_csv import ManualCsvConnector
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.migrate import create_schema_if_empty
from app.infrastructure.database.models import InventoryLot, Opportunity, Purchase, Sale, Variant
from app.infrastructure.database.session import create_db_engine, create_session_factory
from app.infrastructure.telegram.client import build_notifier

ALERT_MESSAGES = {
    alerts.AlertOutcome.SENT: "Alerta enviada por Telegram.",
    alerts.AlertOutcome.FAILED: "No se pudo enviar la alerta; queda pendiente.",
    alerts.AlertOutcome.COOLDOWN: "Ya se avisó de esta variante en las últimas 24 horas.",
}


@st.cache_resource
def _session_factory(database_url: str) -> sessionmaker[Session]:
    engine = create_db_engine(database_url)
    create_schema_if_empty(engine, database_url)
    return create_session_factory(engine)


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


def _show_analysis(opportunity: Opportunity) -> None:
    """Destaca los escenarios conservador y base; el optimista queda como nota."""
    analysis = opportunity.analysis
    if analysis is None:
        st.info("Cálculo de una fórmula anterior. Vuelve a calcularlo para ver los escenarios.")
        return
    currency = opportunity.currency
    st.markdown(f"**{_recommendation(opportunity)}**")
    for reason in analysis["reasons"]:
        st.markdown(f"- {reason}")
    scenarios, price = analysis["scenarios"], analysis["price"]
    if scenarios:
        columns = st.columns(4)
        for column, name in zip(columns, ("conservative", "base"), strict=False):
            scenario = scenarios[name]
            column.metric(
                f"Beneficio estimado, {'conservador' if name == 'conservative' else 'base'}",
                money(scenario["profit_minor"], currency),
                help=f"Con una venta a {money(scenario['sale_price_minor'], currency)}",
            )
        roi = opportunity.estimated_roi_basis_points
        columns[2].metric("ROI estimado, base", "No calculable" if roi is None else percent(roi))
        columns[3].metric(
            "Ventas comparables",
            price["sample_size"] if price["basis"] == "completed_sales" else 0,
            help=f"Dato más reciente: hace {price['latest_age_days']} días",
        )
        if price["q1_minor"] is not None:
            st.caption(
                f"Rango intercuartílico: de {money(price['q1_minor'], currency)} "
                f"a {money(price['q3_minor'], currency)}."
            )
        optimistic = scenarios["optimistic"]["profit_minor"]
        st.caption(f"Escenario optimista, no usar para decidir: {money(optimistic, currency)}.")
    if opportunity.score is not None:
        st.dataframe(
            [
                {
                    "Subpuntuación": c["name"],
                    "Puntos": f"{c['points']}/{c['max_points']}",
                    "Motivo": c["reason"],
                }
                for c in analysis["components"]
            ],
            hide_index=True,
        )
        if analysis["summary"]:
            st.markdown(analysis["summary"])
    with st.expander("Riesgos"):
        for risk in analysis["risks"]:
            st.markdown(f"- {'⚠️ ' if risk['detected'] else ''}{risk['message']}")
        st.caption("⚠️ indica un riesgo visto en estos datos; el resto afecta a cualquier compra.")


def _recommendation(opportunity: Opportunity) -> str:
    if opportunity.recommendation is None:
        return "Sin recomendación"
    return opportunities.RECOMMENDATION_LABELS[Recommendation(opportunity.recommendation)]


@dataclass(frozen=True)
class _CostFields:
    """Textos del formulario de costes, aún sin convertir."""

    price: str
    inbound: str
    taxes: str
    other_in: str
    fee_schedule_id: int | None
    fee: str
    fixed: str
    outbound: str
    other_out: str

    def acquisition(self) -> AcquisitionCosts:
        return AcquisitionCosts(
            unit_price_minor=amount(self.price, "Precio de compra"),
            inbound_shipping_minor=optional_amount(self.inbound, "Envío de entrada"),
            taxes_minor=amount(self.taxes, "Impuestos"),
            other_costs_minor=amount(self.other_in, "Otros costes de compra"),
        )

    def selling(self) -> SellingCosts:
        manual = self.fee_schedule_id is None
        return SellingCosts(
            fee_basis_points=optional_amount(self.fee, "Comisión de venta") if manual else None,
            fixed_fee_minor=amount(self.fixed, "Comisión fija") if manual else 0,
            outbound_shipping_minor=optional_amount(self.outbound, "Envío de salida"),
            other_costs_minor=amount(self.other_out, "Otros costes de venta"),
        )


def _cost_fields(session: Session, settings: Settings, prefix: str) -> _CostFields:
    schedules = {f.id: f for f in fees.list_fee_schedules(session)}

    def fee_label(fee_id: int | None) -> str:
        if fee_id is None:
            return "Escribirla a mano"
        fee = schedules[fee_id]
        checked = local_time(fee.verified_at, settings.timezone) if fee.verified_at else "nunca"
        return (
            f"{fee.marketplace} ({fee.region}): {percent(fee.fee_basis_points)} + "
            f"{money(fee.fixed_fee_minor, fee.currency)}, verificada: {checked}"
        )

    st.caption("Deja vacío un envío o una comisión que no conozcas: no se supondrá que es 0.")
    left, right = st.columns(2)
    return _CostFields(
        price=left.text_input("Precio de compra (EUR)", key=f"{prefix}_price"),
        inbound=left.text_input("Envío de entrada (EUR)", key=f"{prefix}_inbound"),
        taxes=left.text_input("Impuestos (EUR)", "0", key=f"{prefix}_taxes"),
        other_in=left.text_input("Otros costes de compra (EUR)", "0", key=f"{prefix}_other_in"),
        fee_schedule_id=right.selectbox(
            "Tarifa de venta", [None, *schedules], format_func=fee_label, key=f"{prefix}_schedule"
        ),
        fee=right.text_input("Comisión a mano (%)", key=f"{prefix}_fee"),
        fixed=right.text_input("Comisión fija a mano (EUR)", "0", key=f"{prefix}_fixed"),
        outbound=right.text_input("Envío de salida (EUR)", key=f"{prefix}_outbound"),
        other_out=right.text_input("Otros costes de venta (EUR)", "0", key=f"{prefix}_other_out"),
    )


def _target_fields(variants: dict[int, Variant], prefix: str) -> tuple[int, Condition, str]:
    variant_id = _variant_select(variants, f"{prefix}_variant")
    condition = st.selectbox(
        "Condición", [Condition.NEW, Condition.USED], format_func=label, key=f"{prefix}_condition"
    )
    region = st.text_input("Región donde venderías (p. ej. ES)", key=f"{prefix}_region")
    return variant_id, condition, region


def _opportunities_tab(session: Session, settings: Settings) -> None:
    st.caption(opportunities.ESTIMATE_WARNING)
    include_closed = st.checkbox("Incluir descartadas y cerradas", key="include_closed")
    found = opportunities.list_opportunities(session, include_closed=include_closed)
    if found:
        st.dataframe(
            [
                {
                    "Resultado": _recommendation(o),
                    "Puntuación": o.score,
                    "Producto": products.variant_label(o.variant),
                    "Coste": money(o.estimated_acquisition_cost_minor, o.currency),
                    "Venta estimada": money(o.estimated_sale_price_minor, o.currency),
                    "Beneficio conservador": money(_conservative_profit(o), o.currency),
                    "Beneficio base": money(o.estimated_profit_minor, o.currency),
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
            format_func=lambda i: (
                f"{products.variant_label(by_id[i].variant)} · "
                f"{local_time(by_id[i].calculated_at, settings.timezone)}"
            ),
            key="opportunity",
        )
        _show_analysis(by_id[chosen])
        with st.expander("Explicación completa"):
            st.text(by_id[chosen].explanation or "Sin explicación guardada")
        if by_id[chosen].status in opportunities.OPEN_STATUSES and st.button(
            "Descartar esta oportunidad", key="dismiss"
        ):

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
        variant_id, condition, region = _target_fields(variants, "calc")
        costs = _cost_fields(session, settings, "calc")
        submitted = st.form_submit_button("Calcular")
    if submitted:

        def calculate() -> str:
            opportunity = opportunities.calculate_opportunity(
                session,
                variant_id,
                costs.acquisition(),
                costs.selling(),
                condition=condition,
                region=region,
                fee_schedule_id=costs.fee_schedule_id,
                config=settings.analysis,
            )
            session.commit()
            outcome = alerts.alert_opportunity(
                session,
                opportunity,
                build_notifier(settings),
                min_score=settings.alert_min_score,
                simulation=settings.simulation_mode,
            )
            message = f"Resultado: {_recommendation(opportunity).lower()}."
            if opportunity.score is not None:
                message += f" Puntuación {opportunity.score}/100."
            if opportunity.status == OpportunityStatus.DISMISSED:
                reasons = " ".join(opportunity.analysis["reasons"])
                message += f" {reasons} Marca «Incluir descartadas» para ver el detalle."
            return " ".join(filter(None, (message, ALERT_MESSAGES.get(outcome))))

        _submit(session, calculate)


def _conservative_profit(opportunity: Opportunity) -> int | None:
    analysis = opportunity.analysis
    if not analysis or not analysis["scenarios"]:
        return None
    return analysis["scenarios"]["conservative"]["profit_minor"]


# --- Backtesting -----------------------------------------------------------


def _backtest_tab(session: Session, settings: Settings) -> None:
    st.caption(backtesting.BACKTEST_WARNING)
    variants = _variants(session)
    if not variants:
        st.info("Primero crea un producto con una variante o importa datos en «Productos».")
        return
    today = datetime.now(settings.timezone).date()
    with st.form("backtest"):
        variant_id, condition, region = _target_fields(variants, "bt")
        left, right = st.columns(2)
        first = left.date_input("Desde", today - timedelta(days=90), key="bt_start")
        last = right.date_input("Hasta", today - timedelta(days=30), key="bt_end")
        step = left.number_input("Una decisión cada (días)", min_value=1, value=7, key="bt_step")
        horizon = right.number_input(
            "Comparar con las ventas de los siguientes (días)", 1, 365, 30, key="bt_horizon"
        )
        only_recorded = st.checkbox(
            "Usar solo datos que ya estaban guardados en cada fecha", key="bt_recorded"
        )
        costs = _cost_fields(session, settings, "bt")
        submitted = st.form_submit_button("Simular")
    if not submitted:
        return
    try:
        result = backtesting.backtest_variant(
            session,
            variant_id,
            costs.acquisition(),
            costs.selling(),
            start=local_to_utc(first, None, settings.timezone),
            end=local_to_utc(last, None, settings.timezone),
            step_days=int(step),
            horizon_days=int(horizon),
            condition=condition,
            region=region,
            fee_schedule_id=costs.fee_schedule_id,
            only_recorded=only_recorded,
            config=settings.analysis,
        )
    except (ApplicationError, ValueError) as exc:
        st.error(str(exc))
        return
    _show_backtest(result, settings)


def _show_backtest(result: backtesting.BacktestResult, settings: Settings) -> None:
    metrics = result.report.metrics
    if result.uses_demo_data:
        st.warning("DATOS FICTICIOS de demostración.")
    if metrics.small_sample:
        st.warning(
            f"Muestra insuficiente: {metrics.measured} decisiones comparadas. "
            "No saques conclusiones."
        )

    def rate(value: int | None) -> str:
        return "Sin datos" if value is None else percent(value)

    def euros(value: int | None) -> str:
        return "Sin datos" if value is None else money(value, BASE_CURRENCY)

    first, second = st.columns(3), st.columns(3)
    first[0].metric("Error medio de precio", euros(metrics.mean_absolute_error_minor))
    first[1].metric("Error medio relativo", rate(metrics.mean_absolute_error_basis_points))
    first[2].metric("Estimaciones optimistas", rate(metrics.optimistic_basis_points))
    second[0].metric("Beneficio medio estimado", euros(metrics.mean_estimated_profit_minor))
    second[1].metric(
        "Beneficio medio con el precio posterior", euros(metrics.mean_actual_profit_minor)
    )
    second[2].metric("Decisiones sin datos suficientes", metrics.insufficient)
    st.caption(
        f"De {metrics.reviewed} decisiones con resultado «Revisar» ya comparadas, "
        f"{metrics.reviewed_with_loss} no habrían dejado beneficio."
    )
    st.dataframe(
        [
            {
                "Fecha": local_time(d.as_of, settings.timezone),
                "Resultado": opportunities.RECOMMENDATION_LABELS[d.recommendation],
                "Puntuación": d.score,
                "Precio estimado": money(d.estimated_price_minor, BASE_CURRENCY),
                "Precio posterior": money(d.actual_price_minor, BASE_CURRENCY)
                if d.horizon_complete
                else "Pendiente",
                "Ventas posteriores": d.later_sales,
                "Beneficio estimado": money(d.estimated_profit_minor, BASE_CURRENCY),
                "Beneficio posterior": money(d.actual_profit_minor, BASE_CURRENCY)
                if d.horizon_complete
                else "Pendiente",
            }
            for d in result.report.decisions
        ],
        hide_index=True,
    )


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
    _observation_form(session, settings)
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


def _observation_form(session: Session, settings: Settings) -> None:
    variants = _variants(session)
    if not variants:
        return
    with st.expander("Añadir un precio a mano"), st.form("observation"):
        st.caption("Un anuncio es un precio pedido. Usa «Venta completada» solo si se vendió.")
        variant_id = _variant_select(variants, "obs_variant")
        left, right = st.columns(2)
        source = left.text_input("Fuente", key="obs_source")
        kind = left.selectbox("Tipo", list(ObservationType), format_func=label, key="obs_type")
        price = left.text_input("Precio", key="obs_price")
        currency = left.selectbox("Moneda", list(CURRENCY_EXPONENTS), key="obs_currency")
        condition = right.selectbox(
            "Condición",
            [Condition.NEW, Condition.USED, Condition.UNKNOWN],
            format_func=label,
            key="obs_condition",
        )
        now = datetime.now(settings.timezone)
        day = right.date_input("Fecha", now.date(), key="obs_day")
        hour = right.time_input(f"Hora ({settings.app_timezone})", time(0), key="obs_hour")
        region = right.text_input("Región (vacía si no se conoce)", key="obs_region")
        reference = st.text_input("Enlace o referencia", key="obs_reference")
        if st.form_submit_button("Guardar precio"):

            def save_observation() -> str:
                add_manual_observation(
                    session,
                    variant_id=variant_id,
                    source=source,
                    observed_at=local_to_utc(day, hour, settings.timezone),
                    price_minor=amount(price, "Precio", currency),
                    currency=currency,
                    observation_type=kind,
                    condition=condition,
                    region=region,
                    source_reference=reference,
                )
                return "Precio guardado."

            _submit(session, save_observation)


# --- Tarifas ---------------------------------------------------------------


def _verification_time(day: date | None, settings: Settings) -> datetime | None:
    """Mediodía local, para que sea el mismo día en UTC; nunca en el futuro."""
    noon = local_to_utc(day, time(12), settings.timezone)
    if noon is None or day != datetime.now(settings.timezone).date():
        return noon
    return min(noon, datetime.now(UTC))


def _fees_tab(session: Session, settings: Settings) -> None:
    st.caption(
        "ResellBot no trae ninguna tarifa. Cópialas de la página oficial de cada marketplace "
        "y anota cuándo lo comprobaste."
    )
    current = fees.list_fee_schedules(session)
    if current:
        st.dataframe(
            [
                {
                    "Marketplace": f.marketplace,
                    "Región": f.region,
                    "Comisión": percent(f.fee_basis_points),
                    "Fijo": money(f.fixed_fee_minor, f.currency),
                    "Verificada": f"{f.verified_at.astimezone(settings.timezone):%d/%m/%Y}"
                    if f.verified_at
                    else "Sin verificar",
                    "Fuente": f.source_url,
                }
                for f in current
            ],
            hide_index=True,
            column_config={"Fuente": st.column_config.LinkColumn()},
        )
    else:
        st.info("No hay tarifas guardadas.")
    with st.form("fee"):
        marketplace = st.text_input("Marketplace", key="fee_marketplace")
        region = st.text_input("Región (p. ej. ES)", key="fee_region")
        rate = st.text_input("Comisión (%)", key="fee_rate")
        fixed = st.text_input("Comisión fija (EUR)", "0", key="fee_fixed")
        verified = st.date_input("Comprobada el (vacía si no)", value=None, key="fee_verified")
        url = st.text_input("Página de la tarifa", key="fee_url")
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
                return "Tarifa guardada. Sustituye a la anterior de ese marketplace y región."

            _submit(session, save_fee)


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
        if not inspect(session.get_bind()).has_table("fee_schedules"):
            st.error("La base de datos no está al día. Ejecuta: python scripts/init_db.py")
            st.stop()
        # Hueco fijo: si el aviso apareciera y desapareciera, Streamlit volvería a la
        # primera pestaña.
        notice = st.empty()
        if flash := st.session_state.pop("flash", None):
            notice.success(flash)
        renderers = {
            "Oportunidades": _opportunities_tab,
            "Inventario": _inventory_tab,
            "Lanzamientos": _drops_tab,
            "Productos": _products_tab,
            "Tarifas": _fees_tab,
            "Backtesting": _backtest_tab,
        }
        tabs = st.tabs(list(renderers))
        for tab, render in zip(tabs, renderers.values(), strict=True):
            with tab:
                render(session, settings)


main()
