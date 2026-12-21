"""Backtesting y acierto de las decisiones hipotéticas."""

from __future__ import annotations

from datetime import datetime, timedelta

import streamlit as st

from app.application import backtesting, decisions, opportunities, products
from app.application.errors import ApplicationError
from app.config import Settings
from app.dashboard.common import Page, load_variants
from app.dashboard.costs import cost_fields, target_fields
from app.dashboard.formatting import local_time, local_to_utc, money
from app.domain.models import HypotheticalDecision
from app.domain.money import BASE_CURRENCY
from app.domain.scoring import percent


def render(page: Page) -> None:
    if page.settings.simulation_mode:
        _decisions(page)
        st.subheader("Repetir decisiones pasadas")
    _backtest(page)


def _decisions(page: Page) -> None:
    st.subheader("Tus decisiones simuladas")
    results = decisions.evaluate_decisions(page.session)
    if not results:
        st.info(
            "Aún no has anotado ninguna. En «Oportunidades», indica si comprarías o no y aquí "
            "verás, 30 días después, si acertaste."
        )
        return
    right, measured = decisions.hit_rate(results)
    st.metric("Decisiones acertadas", f"{right} de {measured}" if measured else "Sin comprobar")
    if measured < 30:
        st.caption("Con menos de 30 decisiones comprobadas, el resultado es anecdótico.")

    def outcome(result: decisions.DecisionResult) -> str:
        if result.was_right is None:
            return "Pendiente o sin ventas posteriores"
        return "Acierto" if result.was_right else "Error"

    st.dataframe(
        [
            {
                "Fecha": local_time(r.decision.decided_at, page.settings.timezone),
                "Producto": products.variant_label(r.decision.opportunity.variant),
                "Decisión": "Compraría"
                if r.decision.decision == HypotheticalDecision.BUY.value
                else "No compraría",
                "Precio estimado": money(
                    r.decision.opportunity.estimated_sale_price_minor, BASE_CURRENCY
                ),
                "Precio posterior": "Pendiente"
                if r.actual_price_minor is None
                else money(r.actual_price_minor, BASE_CURRENCY),
                "Beneficio con el precio posterior": "Pendiente"
                if r.actual_profit_minor is None
                else money(r.actual_profit_minor, BASE_CURRENCY),
                "Resultado": outcome(r),
                "Datos": "FICTICIOS" if r.decision.opportunity.uses_demo_data else "Reales",
            }
            for r in results
        ],
        hide_index=True,
    )


def _backtest(page: Page) -> None:
    session, settings = page.session, page.settings
    st.caption(backtesting.BACKTEST_WARNING)
    variants = load_variants(session)
    if not variants:
        st.info("Primero crea un producto con una variante o importa datos en «Productos».")
        return
    today = datetime.now(settings.timezone).date()
    with st.form("backtest"):
        variant_id, condition, region = target_fields(variants, "bt")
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
        costs = cost_fields(session, settings, "bt")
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
