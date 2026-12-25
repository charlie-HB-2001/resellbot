"""Detalle de una oportunidad: solo muestra lo que se guardó al calcularla."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import altair as alt
import streamlit as st

from app.application import decisions, opportunities
from app.application.alerts import is_web_url
from app.dashboard.common import Page, draft_key, open_form, recommendation_text, submit
from app.dashboard.components import (
    DOT_COLUMNS,
    data_badge,
    product_button,
    sales_dots,
    show_chart,
)
from app.dashboard.formatting import decimal_amount, editable_amount, label, local_time, money
from app.dashboard.guide_content import RESULT_MEANINGS
from app.dashboard.views import operations
from app.domain.models import HypotheticalDecision, OpportunityStatus, Recommendation
from app.domain.pricing import PriceBasis
from app.domain.profitability import Scenario
from app.domain.scoring import percent
from app.infrastructure.database.models import MarketObservation, Opportunity

# Verde para lo que sirve de guía y gris para lo que no debe usarse al decidir.
CHART_COLORS = {"main": "#3ecf8e", "muted": "#6b7280", "text": "#ededed"}
CHART_LABELS = {
    Scenario.CONSERVATIVE: "Conservador",
    Scenario.BASE: "Base",
    Scenario.OPTIMISTIC: "Optimista (no usar)",
}
STATUS_ACTIONS = {
    OpportunityStatus.WATCH: (
        ("Marcar para revisar", OpportunityStatus.REVIEW),
        ("Descartar", OpportunityStatus.DISMISSED),
    ),
    OpportunityStatus.REVIEW: (
        ("Pasar a seguimiento", OpportunityStatus.WATCH),
        ("Descartar", OpportunityStatus.DISMISSED),
    ),
    OpportunityStatus.DISMISSED: (("Recuperar en seguimiento", OpportunityStatus.WATCH),),
}


def show_detail(page: Page, opportunity: Opportunity, now: datetime) -> None:
    inputs = json.loads(opportunity.calculation_inputs or "{}")
    analysis = opportunity.analysis
    _heading(page, opportunity, inputs)
    if analysis is None:
        st.info("Cálculo de una fórmula anterior. Vuelve a calcularlo para ver los escenarios.")
    else:
        for reason in analysis["reasons"]:
            st.markdown(f"- {reason}")
        if warnings := opportunities.data_warnings(opportunity, now):
            st.warning(" ".join(warnings))
        _figures(opportunity, analysis)
        if any(s["profit_minor"] is not None for s in analysis["scenarios"].values()):
            _scenarios(analysis["scenarios"], opportunity.currency)
            _sales(opportunity)
        _max_price(opportunity)
    costs, score, prices, risks, explanation = st.tabs(
        ["Costes", "Puntuación", "Precios usados", "Riesgos", "Explicación completa"]
    )
    with costs:
        _costs(page, opportunity, inputs)
    with score:
        _score(opportunity, analysis)
    with prices:
        _prices(page, opportunity, now)
    with risks:
        _risks(analysis)
    with explanation:
        st.text(opportunity.explanation or "Sin explicación guardada")
    _actions(page, opportunity)


def show_simple_detail(page: Page, opportunity: Opportunity, now: datetime) -> None:
    """Qué hacer y por qué, sin escenarios ni puntuaciones. El modo Pro tiene el resto."""
    analysis, currency = opportunity.analysis, opportunity.currency
    _heading(page, opportunity, json.loads(opportunity.calculation_inputs or "{}"))
    if analysis is None:
        st.info("Este cálculo es antiguo. Vuelve a calcularlo aquí debajo.")
        return
    st.markdown(f"**{RESULT_MEANINGS[Recommendation(opportunity.recommendation)]}**")
    for reason in analysis["reasons"]:
        st.markdown(f"- {reason}")
    if warnings := opportunities.data_warnings(opportunity, now):
        st.warning(" ".join(warnings))
    _simple_max_price(opportunity)
    scenarios = analysis["scenarios"]
    if scenarios:
        row = st.container(horizontal=True, gap="large")
        row.metric(
            "Beneficio si se vende como siempre",
            money(scenarios[Scenario.BASE]["profit_minor"], currency),
            width="content",
        )
        row.metric(
            "Beneficio si se vende barato",
            money(scenarios[Scenario.CONSERVATIVE]["profit_minor"], currency),
            help="Con un precio de venta de los más bajos que has guardado y más gastos.",
            width="content",
        )
        if analysis["price"]["basis"] == PriceBasis.ASKING_PRICES:
            st.caption("Sin ventas guardadas: sale de un anuncio, que es solo lo que piden.")
    with st.expander("Qué podría salir mal", key="simple_risks"):
        _risks(analysis)
    _actions(page, opportunity)


def _simple_max_price(opportunity: Opportunity) -> None:
    if not opportunities.comparable_sales(opportunity) or _selling_costs_unknown(opportunity):
        return
    limit = opportunities.max_purchase_prices(opportunity)[Scenario.CONSERVATIVE]
    if limit is None:
        st.markdown("**No compensa a ningún precio** si al final se vende barato.")
        return
    with st.container(key="price_hero"):
        st.metric("Paga como máximo", money(limit, opportunity.currency), width="content")
        st.write("Por debajo no perderías ni vendiendo barato, según las ventas guardadas.")
        _sales(opportunity)


def _sales(opportunity: Opportunity) -> None:
    if spread := opportunities.sales_spread(opportunity, DOT_COLUMNS):
        sales_dots(spread, opportunity.currency)


def _selling_costs_unknown(opportunity: Opportunity) -> bool:
    return all(
        s["fees_minor"] is None or s["shipping_minor"] is None
        for s in opportunity.analysis["scenarios"].values()
    )


def _heading(page: Page, opportunity: Opportunity, inputs: dict[str, Any]) -> None:
    variant = opportunity.variant
    st.subheader(f"{variant.product.brand} {variant.product.name}")
    row = st.container(horizontal=True)
    to_review = opportunity.recommendation == Recommendation.REVIEW
    row.badge(
        f"Resultado: {recommendation_text(opportunity)}", color="blue" if to_review else "gray"
    )
    row.badge(f"Estado: {label(opportunity.status)}", color="gray")
    if opportunity.uses_demo_data:
        data_badge(True, row)
    facts = {
        "Talla": variant.size,
        "SKU": variant.sku or "Desconocido",
        "Condición": label(inputs.get("condition")),
        "Región": inputs.get("region") or "Sin indicar",
        "Calculada": local_time(opportunity.calculated_at, page.settings.timezone),
    }
    st.text(" · ".join(f"{name}: {value}" for name, value in facts.items()))
    product_button(page, variant.product_id, "opportunity_product_sheet")


def _figures(opportunity: Opportunity, analysis: dict[str, Any]) -> None:
    scenarios, price = analysis["scenarios"], analysis["price"]
    if not scenarios:
        return
    currency = opportunity.currency
    roi = opportunity.estimated_roi_basis_points
    # En fila y sin ancho fijo: si no caben, bajan de línea en vez de cortar el importe.
    row = st.container(horizontal=True, gap="medium")
    row.metric(
        "Beneficio estimado, conservador",
        money(scenarios[Scenario.CONSERVATIVE]["profit_minor"], currency),
        width="content",
    )
    row.metric(
        "Beneficio estimado, base",
        money(scenarios[Scenario.BASE]["profit_minor"], currency),
        width="content",
    )
    row.metric(
        "ROI estimado, base", "No calculable" if roi is None else percent(roi), width="content"
    )
    row.metric(
        "Puntuación",
        "Sin puntuar" if opportunity.score is None else f"{opportunity.score}/100",
        help="Ordena oportunidades según los datos. No es una probabilidad de éxito.",
        width="content",
    )
    row.metric("Ventas comparables", opportunities.comparable_sales(opportunity), width="content")
    if price["basis"] == PriceBasis.ASKING_PRICES:
        st.caption(
            "Sin ventas completadas: el precio de referencia sale del anuncio más barato, "
            "que es un precio pedido y no una venta."
        )
    elif price["q1_minor"] is not None:
        st.caption(
            f"La mitad central de las ventas va de {money(price['q1_minor'], currency)} "
            f"a {money(price['q3_minor'], currency)}."
        )


def _max_price(opportunity: Opportunity) -> None:
    if not opportunities.comparable_sales(opportunity):
        return
    st.markdown("**Cuánto pagar como máximo por unidad**")
    target = st.number_input(
        "ROI que quieres conseguir (%)",
        min_value=0,
        max_value=1000,
        value=20,
        step=5,
        key="target_roi",
        width=220,
    )
    no_loss = opportunities.max_purchase_prices(opportunity)
    with_roi = opportunities.max_purchase_prices(opportunity, target * 100)

    def shown(price: int | None) -> str:
        return (
            "No compensa a ningún precio" if price is None else money(price, opportunity.currency)
        )

    if _selling_costs_unknown(opportunity):
        st.caption("Para calcularlo hacen falta la comisión y el envío de salida.")
        return
    st.dataframe(
        [
            {
                "Escenario": CHART_LABELS[name],
                "Para no perder dinero": shown(no_loss[name]),
                f"Para un ROI del {target} %": shown(with_roi[name]),
            }
            for name in no_loss
        ],
        hide_index=True,
    )
    st.caption(
        "Precio de la unidad, sin su envío, impuestos ni otros costes, que ya están descontados. "
        "Es una estimación con las ventas guardadas en este cálculo."
    )


def _scenarios(scenarios: dict[str, Any], currency: str) -> None:
    st.markdown("**Beneficio estimado según el escenario**")
    rows = [
        {
            "Escenario": text,
            "Beneficio": float(decimal_amount(scenarios[name]["profit_minor"], currency)),
            "Texto": money(scenarios[name]["profit_minor"], currency),
        }
        for name, text in CHART_LABELS.items()
    ]
    amounts = [0.0, *(row["Beneficio"] for row in rows)]
    margin = (max(amounts) - min(amounts) or 1.0) * 0.6  # sitio para el importe
    domain = [min(amounts) - margin if min(amounts) < 0 else 0, max(amounts) + margin]
    base = alt.Chart(alt.Data(values=rows)).encode(
        y=alt.Y(
            "Escenario:N",
            sort=[row["Escenario"] for row in rows],
            title=None,
            axis=alt.Axis(ticks=False, domain=False, labelLimit=0),
        ),
        x=alt.X("Beneficio:Q", title=None, axis=None, scale=alt.Scale(domain=domain, nice=False)),
        tooltip=[alt.Tooltip("Texto:N", title="Beneficio estimado")],
    )
    bars = base.mark_bar(size=18, cornerRadiusEnd=4).encode(
        color=alt.condition(
            f"datum.Escenario == '{CHART_LABELS[Scenario.OPTIMISTIC]}'",
            alt.value(CHART_COLORS["muted"]),
            alt.value(CHART_COLORS["main"]),
        )
    )
    gains = base.transform_filter("datum.Beneficio >= 0").mark_text(
        align="left", dx=6, color=CHART_COLORS["text"], fontSize=13
    )
    losses = base.transform_filter("datum.Beneficio < 0").mark_text(
        align="right", dx=-6, color=CHART_COLORS["text"], fontSize=13
    )
    chart = bars + gains.encode(text="Texto:N") + losses.encode(text="Texto:N")
    show_chart(chart.properties(height=150))
    st.dataframe(
        [
            {
                "Escenario": opportunities.SCENARIO_LABELS[name],
                "Precio de venta": money(scenarios[name]["sale_price_minor"], currency),
                "Beneficio": money(scenarios[name]["profit_minor"], currency),
                "ROI": "No calculable"
                if scenarios[name]["roi_basis_points"] is None
                else percent(scenarios[name]["roi_basis_points"]),
            }
            for name in (Scenario.CONSERVATIVE, Scenario.BASE, Scenario.OPTIMISTIC)
        ],
        hide_index=True,
    )


def _costs(page: Page, opportunity: Opportunity, inputs: dict[str, Any]) -> None:
    currency = opportunity.currency
    buying = inputs.get("acquisition", {})
    left, right = st.columns(2, gap="medium")
    with left:
        st.markdown("**Al comprar**")
        _amounts(
            {
                "Precio de compra": buying.get("unit_price_minor"),
                "Envío de entrada": buying.get("inbound_shipping_minor"),
                "Impuestos": buying.get("taxes_minor"),
                "Otros costes": buying.get("other_costs_minor"),
                "Coste total": opportunity.estimated_acquisition_cost_minor,
            },
            currency,
        )
    with right:
        st.markdown("**Al vender, en el escenario base**")
        _amounts(
            {
                "Comisión": opportunity.estimated_fees_minor,
                "Envío de salida": opportunity.estimated_shipping_minor,
                "Otros costes": opportunity.estimated_other_costs_minor,
                "Reserva para devoluciones": opportunity.estimated_return_reserve_minor,
            },
            currency,
        )
    fee = inputs.get("fee")
    if fee is None:
        return
    origin = f"tarifa de {fee['marketplace']} ({fee['region']})" if fee["marketplace"] else "a mano"
    checked = (
        local_time(datetime.fromisoformat(fee["verified_at"]), page.settings.timezone)
        if fee["verified_at"]
        else "sin verificar"
    )
    st.text(f"Comisión: {origin}. Comprobada: {checked}.")
    _marketplaces(page, opportunity)


def _marketplaces(page: Page, opportunity: Opportunity) -> None:
    options = opportunities.marketplace_options(page.session, opportunity)
    if len(options) < 2:
        return
    currency = opportunity.currency
    st.markdown("**Dónde te quedaría más**")
    st.dataframe(
        [
            {
                "Marketplace": f"{o.fee.marketplace} ({o.fee.region})",
                "Comisión": money(o.base.fees_minor, currency),
                "Beneficio base": money(o.base.profit_minor, currency),
                "Beneficio conservador": money(o.conservative.profit_minor, currency),
                "Compra máxima para no perder": "No compensa a ningún precio"
                if o.max_unit_price_minor is None
                else money(o.max_unit_price_minor, currency),
            }
            for o in options
        ],
        hide_index=True,
    )
    st.caption(
        "Con tus tarifas guardadas y el mismo precio de venta y envío en todos. En la práctica "
        "cada sitio vende a un precio distinto: compruébalo antes de elegir. La compra máxima es "
        "la del escenario conservador."
    )


def _amounts(rows: dict[str, int | None], currency: str) -> None:
    st.dataframe(
        [{"Concepto": name, "Importe": money(value, currency)} for name, value in rows.items()],
        hide_index=True,
    )


def _score(opportunity: Opportunity, analysis: dict[str, Any] | None) -> None:
    if analysis is None or opportunity.score is None:
        st.write("Sin puntuación: faltan datos para calcularla.")
        return
    st.dataframe(
        [
            {
                "Componente": c["name"],
                "Puntos": f"{c['points']}/{c['max_points']}",
                "Motivo": c["reason"],
            }
            for c in analysis["components"]
        ],
        hide_index=True,
    )
    if analysis["summary"]:
        st.markdown(analysis["summary"])
    st.caption("La puntuación ordena oportunidades. No es una probabilidad de éxito.")


def _prices(page: Page, opportunity: Opportunity, now: datetime) -> None:
    used, others = opportunities.split_observations(opportunity)
    if not used and not others:
        st.write("Este cálculo no tenía observaciones de mercado.")
        return
    if used:
        age = opportunities.data_age_days(opportunity, now)
        st.markdown(
            f"**Fijan el precio estimado: {len(used)}.** El más reciente, de hace {age} días."
        )
        _observations(page, used)
    else:
        st.write("Ninguna observación guardada sirve para estimar el precio.")
    if others:
        st.markdown(f"**No fijan el precio: {len(others)}**")
        st.caption("Son de otro tipo, fecha, condición, región o moneda.")
        _observations(page, others)


def _observations(page: Page, observations: list[dict[str, Any]]) -> None:
    rows = []
    for item in sorted(observations, key=lambda o: o["observed_at"], reverse=True):
        stored = page.session.get(MarketObservation, item["id"])
        reference = stored.source_reference if stored else None
        rows.append(
            {
                "Tipo": label(item["type"]),
                "Precio": money(item["price_minor"], item["currency"]),
                "Fecha": local_time(
                    datetime.fromisoformat(item["observed_at"]), page.settings.timezone
                ),
                "Fuente": item["source"],
                "Condición": label(item["condition"]),
                "Región": item["region"] or "Desconocida",
                "Enlace": reference if is_web_url(reference) else "",
            }
        )
    st.dataframe(
        rows,
        hide_index=True,
        column_config={"Enlace": st.column_config.LinkColumn()},
    )


def _risks(analysis: dict[str, Any] | None) -> None:
    if analysis is None:
        st.write("Este cálculo no guardó sus riesgos.")
        return
    groups = (
        ("Vistos en estos datos", [r for r in analysis["risks"] if r["detected"]]),
        ("Comunes a cualquier compra", [r for r in analysis["risks"] if not r["detected"]]),
    )
    for title, risks in groups:
        if risks:
            st.markdown(f"**{title}**")
            st.markdown("\n".join(f"- {risk['message']}" for risk in risks))


def _bought(page: Page, opportunity: Opportunity) -> None:
    """Abre el registro de la compra con lo que ya se escribió al calcular."""
    if not st.button("La he comprado: apuntarla", icon=":material/receipt_long:", key="bought"):
        return
    acquisition = json.loads(opportunity.calculation_inputs or "{}").get("acquisition", {})
    fields = {
        "purchase_price": "unit_price_minor",
        "purchase_inbound": "inbound_shipping_minor",
        "purchase_taxes": "taxes_minor",
        "purchase_other": "other_costs_minor",
    }
    for key, name in fields.items():
        if (minor := acquisition.get(name)) is not None:
            st.session_state[key] = editable_amount(minor, opportunity.currency)
    st.session_state["purchase_quantity"] = acquisition.get("quantity", 1)
    st.session_state["purchase_variant"] = opportunity.variant_id
    st.session_state.pop(draft_key("purchase"), None)
    st.session_state[operations.TABS] = operations.PURCHASES
    open_form(page, "Operaciones", "purchase_expander")


def _actions(page: Page, opportunity: Opportunity) -> None:
    if page.settings.simulation_mode and not page.simple:
        _hypothetical_decision(page, opportunity)
    actions = STATUS_ACTIONS.get(OpportunityStatus(opportunity.status))
    if not actions:
        st.caption("Esta oportunidad ya está cerrada y no cambia de estado.")
        return
    _bought(page, opportunity)
    st.markdown("**Seguimiento**")
    row = st.container(horizontal=True)
    for text, status in actions:
        if row.button(text, key=f"set_{status.value}"):

            def change(status: OpportunityStatus = status) -> str:
                opportunities.set_opportunity_status(page.session, opportunity.id, status)
                return f"Estado cambiado a «{label(status.value)}»."

            submit(page.session, change)


def _hypothetical_decision(page: Page, opportunity: Opportunity) -> None:
    """¿Qué harías? Solo en simulación, para medir después si acertaste."""
    st.markdown("**Decisión hipotética**")
    if (
        opportunity.estimated_profit_minor is None
        or opportunity.recommendation == Recommendation.INSUFFICIENT_DATA
    ):
        st.caption("Con datos insuficientes no hay estimación que comprobar después.")
        return
    st.caption("Solo se anota para comprobar en «Backtesting» si acertabas. No registra compras.")
    row = st.container(horizontal=True)
    for text, choice in (
        ("Compraría", HypotheticalDecision.BUY),
        ("No compraría", HypotheticalDecision.SKIP),
    ):
        if row.button(text, key=f"decide_{choice.value}"):

            def decide(choice: HypotheticalDecision = choice) -> str:
                decisions.record_decision(page.session, opportunity.id, choice, simulation=True)
                return "Decisión simulada anotada. Verás si acertaste en «Backtesting»."

            submit(page.session, decide)
