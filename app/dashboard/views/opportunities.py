"""Oportunidades: filtros, cálculo y decisiones hipotéticas."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import streamlit as st

from app.application import alerts, decisions, opportunities, products
from app.application.alerts import is_web_url
from app.application.tasks import alert_policy
from app.dashboard.common import Page, load_variants, recommendation_text, submit, texts
from app.dashboard.costs import cost_fields, target_fields
from app.dashboard.formatting import label, local_time, money
from app.domain.models import Confidence, HypotheticalDecision, OpportunityStatus
from app.domain.scoring import percent
from app.infrastructure.database.models import MarketObservation, Opportunity
from app.infrastructure.telegram.client import build_notifier

ALERT_MESSAGES = {
    alerts.AlertOutcome.SENT: "Alerta enviada por Telegram.",
    alerts.AlertOutcome.FAILED: "No se pudo enviar la alerta; queda pendiente.",
    alerts.AlertOutcome.BLOCKED: "Telegram rechaza la credencial: revísala en «Fuentes y sistema».",
    alerts.AlertOutcome.COOLDOWN: "Ya se avisó de esta variante en las últimas 24 horas.",
    alerts.AlertOutcome.UNCHANGED: "Ya se avisó de este mismo resultado.",
    alerts.AlertOutcome.RATE_LIMITED: "Se alcanzó el máximo de avisos por hora; queda pendiente.",
}
AGES = {None: "Cualquiera", 7: "7 días", 14: "14 días", 30: "30 días", 60: "60 días"}


def _show_analysis(opportunity: Opportunity) -> None:
    """Destaca los escenarios conservador y base; el optimista queda como nota."""
    analysis = opportunity.analysis
    if analysis is None:
        st.info("Cálculo de una fórmula anterior. Vuelve a calcularlo para ver los escenarios.")
        return
    currency = opportunity.currency
    st.markdown(f"**{recommendation_text(opportunity)}**")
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


def _filters(found: list[Opportunity]) -> opportunities.OpportunityFilter:
    """Una fila de filtros con los valores presentes en los datos."""

    def options(values: set) -> list:
        return sorted(values, key=lambda v: (v is None, str(v)))

    with st.expander("Filtros"):
        first, second = st.columns(4), st.columns(3)
        catalog = [o.variant.product for o in found]
        brands = first[0].multiselect("Marca", options({p.brand for p in catalog}), key="f_brand")
        categories = first[1].multiselect(
            "Categoría", options({p.category for p in catalog}), format_func=label, key="f_category"
        )
        sizes = first[2].multiselect(
            "Talla", options({o.variant.size for o in found}), key="f_size"
        )
        confidences = first[3].multiselect(
            "Confianza", [c.value for c in Confidence], format_func=label, key="f_confidence"
        )
        score = second[0].slider("Puntuación mínima", 0, 100, 0, key="f_score")
        roi = second[1].number_input("ROI mínimo (%)", value=None, step=5, key="f_roi")
        age = second[2].selectbox(
            "Antigüedad máxima de los datos", list(AGES), format_func=AGES.get, key="f_age"
        )
    return opportunities.OpportunityFilter(
        brands=frozenset(brands),
        categories=frozenset(categories),
        sizes=frozenset(sizes),
        confidences=frozenset(confidences),
        min_score=score or None,
        min_roi_basis_points=None if roi is None else round(roi * 100),
        max_data_age_days=age,
    )


def _show_sources(page: Page, opportunity: Opportunity) -> None:
    inputs = json.loads(opportunity.calculation_inputs or "{}")
    observations = inputs.get("observations", [])
    if not observations:
        st.write("Este cálculo no tenía observaciones de mercado.")
        return
    rows = []
    for item in sorted(observations, key=lambda o: o["observed_at"], reverse=True):
        stored = page.session.get(MarketObservation, item["id"])
        reference = stored.source_reference if stored else None
        rows.append(
            {
                "Fuente": item["source"],
                "Tipo": label(item["type"]),
                "Precio": money(item["price_minor"], item["currency"]),
                "Fecha": local_time(
                    datetime.fromisoformat(item["observed_at"]), page.settings.timezone
                ),
                "Condición": label(item["condition"]),
                "Región": item["region"] or "Desconocida",
                "Enlace": reference if is_web_url(reference) else None,
            }
        )
    st.dataframe(rows, hide_index=True, column_config={"Enlace": st.column_config.LinkColumn()})


def _decision_buttons(page: Page, opportunity: Opportunity) -> None:
    """¿Qué harías? Solo en simulación, para medir después si acertaste."""
    buy, skip, dismiss = st.columns(3)
    if page.settings.simulation_mode and opportunity.estimated_profit_minor is not None:
        for column, text, choice in (
            (buy, "Compraría", HypotheticalDecision.BUY),
            (skip, "No compraría", HypotheticalDecision.SKIP),
        ):
            if column.button(text, key=f"decide_{choice.value}"):

                def decide(choice: HypotheticalDecision = choice) -> str:
                    decisions.record_decision(page.session, opportunity.id, choice, simulation=True)
                    return "Decisión simulada anotada. Verás si acertaste en «Backtesting»."

                submit(page.session, decide)
    if opportunity.status in opportunities.OPEN_STATUSES and dismiss.button(
        "Descartar esta oportunidad", key="dismiss"
    ):

        def discard() -> str:
            opportunities.set_opportunity_status(
                page.session, opportunity.id, OpportunityStatus.DISMISSED
            )
            return "Oportunidad descartada."

        submit(page.session, discard)


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    now = datetime.now(UTC)
    st.caption(opportunities.ESTIMATE_WARNING)
    include_closed = st.checkbox("Incluir descartadas y cerradas", key="include_closed")
    everything = opportunities.list_opportunities(session, include_closed=include_closed)
    chosen_filter = _filters(everything)
    found = [o for o in everything if chosen_filter.matches(o, now)]
    if everything and not found:
        st.info("Ninguna oportunidad cumple los filtros.")
    elif found:
        st.dataframe(
            [
                {
                    "Resultado": recommendation_text(o),
                    "Puntuación": o.score,
                    "Producto": products.variant_label(o.variant),
                    "Coste": money(o.estimated_acquisition_cost_minor, o.currency),
                    "Venta estimada": money(o.estimated_sale_price_minor, o.currency),
                    "Beneficio conservador": money(_conservative_profit(o), o.currency),
                    "Beneficio base": money(o.estimated_profit_minor, o.currency),
                    "ROI base": "No calculable"
                    if o.estimated_roi_basis_points is None
                    else percent(o.estimated_roi_basis_points),
                    "Confianza": label(o.confidence),
                    "Antigüedad de los datos (días)": opportunities.data_age_days(o, now),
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
            format_func=texts(
                by_id,
                lambda i: (
                    f"{products.variant_label(by_id[i].variant)} · "
                    f"{local_time(by_id[i].calculated_at, settings.timezone)}"
                ),
            ),
            key="opportunity",
        )
        _show_analysis(by_id[chosen])
        with st.expander("Explicación completa"):
            st.text(by_id[chosen].explanation or "Sin explicación guardada")
        with st.expander("Fuentes usadas"):
            _show_sources(page, by_id[chosen])
        _decision_buttons(page, by_id[chosen])
    else:
        st.info("No hay oportunidades abiertas. Calcula una con el formulario.")

    st.subheader("Calcular oportunidad")
    variants = load_variants(session)
    if not variants:
        st.info("Primero crea un producto con una variante o importa datos en «Productos».")
        return
    with st.form("calculate"):
        variant_id, condition, region = target_fields(variants, "calc")
        costs = cost_fields(session, settings, "calc")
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
                alert_policy(settings),
            )
            message = f"Resultado: {recommendation_text(opportunity).lower()}."
            if opportunity.score is not None:
                message += f" Puntuación {opportunity.score}/100."
            if opportunity.status == OpportunityStatus.DISMISSED:
                reasons = " ".join(opportunity.analysis["reasons"])
                message += f" {reasons} Marca «Incluir descartadas» para ver el detalle."
            return " ".join(filter(None, (message, ALERT_MESSAGES.get(outcome))))

        submit(session, calculate)


def _conservative_profit(opportunity: Opportunity) -> int | None:
    analysis = opportunity.analysis
    if not analysis or not analysis["scenarios"]:
        return None
    return analysis["scenarios"]["conservative"]["profit_minor"]
