"""Cuánto se equivocan las estimaciones: decisiones anotadas y análisis repetido en el pasado."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import altair as alt
import streamlit as st

from app.application import backtesting, decisions, opportunities, products
from app.application.errors import ApplicationError
from app.config import Settings
from app.dashboard.common import Page, load_variants
from app.dashboard.costs import cost_fields, target_fields
from app.dashboard.formatting import label, local_time, local_to_utc, money
from app.dashboard.views.product import COLORS
from app.domain.backtesting import MIN_MEASURED_DECISIONS, BacktestDecision
from app.domain.models import HypotheticalDecision, Recommendation
from app.domain.money import BASE_CURRENCY, Money
from app.domain.scoring import percent

RESULT = "bt_result"  # último informe calculado; se conserva al filtrar o cambiar de página
MIN_CHART_POINTS = 5
ESTIMATED, LATER = "Precio estimado", "Precio posterior"
RIGHT, WRONG = "Acierto", "Error"
PENDING, NOT_COMPARABLE = "Pendiente", "Sin poder comprobar"
COMPARED, NO_SALES, INSUFFICIENT = "Comparada", "Sin ventas posteriores", "Datos insuficientes"
# El color acompaña al texto, nunca lo sustituye.
OUTCOMES = {RIGHT: "green", WRONG: "red", PENDING: "blue", NOT_COMPARABLE: "gray"}
SITUATIONS = {COMPARED: "green", PENDING: "blue", NO_SALES: "gray", INSUFFICIENT: "orange"}
REAL, DEMO = "Reales", "FICTICIOS"
# Valor de cada filtro cuando no filtra.
NO_FILTERS = {"bd_outcome": [], "bd_choice": [], "bd_product": [], "bd_data": []}


@dataclass(frozen=True, slots=True)
class Run:
    """Un informe con lo que se pidió y cuándo se calculó."""

    result: backtesting.BacktestResult
    executed_at: datetime
    target: str
    period: str
    step_days: int
    horizon: timedelta
    only_recorded: bool


def render(page: Page) -> None:
    if not page.settings.simulation_mode:
        _backtest(page)
        return
    past, own = st.tabs(["Repetir el pasado", "Tus decisiones"], key="backtest_tabs")
    with past:
        _backtest(page)
    with own:
        _decisions(page)


def _data_badge(is_demo: bool) -> None:
    if is_demo:
        st.badge("DATOS FICTICIOS", icon=":material/science:", color="yellow")
    else:
        st.badge("Datos reales", icon=":material/database:", color="blue")


def _state_column(name: str, colors: dict[str, str]) -> object:
    return st.column_config.MultiselectColumn(
        name, options=list(colors), color=list(colors.values())
    )


# --- Decisiones anotadas --------------------------------------------------------


def _decisions(page: Page) -> None:
    now = datetime.now(UTC)
    days = decisions.HORIZON.days
    st.subheader("Tus decisiones simuladas")
    results = decisions.evaluate_decisions(page.session, now)
    if not results:
        st.info(
            "Aún no has anotado ninguna. En «Oportunidades», indica si comprarías o no y aquí "
            f"verás, {days} días después, si acertaste."
        )
        return
    st.caption(
        f"Cada decisión se compara con las ventas de los {days} días siguientes. Calculado el "
        f"{local_time(now, page.settings.timezone)}."
    )
    for is_demo in (False, True):
        group = [r for r in results if r.decision.opportunity.uses_demo_data is is_demo]
        if group:
            _decision_summary(page, group, is_demo, now)
    st.caption(
        "Aciertas si comprarías y el precio posterior habría dejado beneficio, o si no comprarías "
        "y no lo habría dejado. No es beneficio realizado: no has comprado ni vendido nada."
    )
    _decision_table(page, results, now)


def _outcome(result: decisions.DecisionResult, now: datetime) -> str:
    if result.was_right is not None:
        return RIGHT if result.was_right else WRONG
    return PENDING if result.decision.decided_at + decisions.HORIZON > now else NOT_COMPARABLE


def _reason(page: Page, result: decisions.DecisionResult, now: datetime) -> str:
    """Por qué una decisión no se puede comprobar, o todavía no."""
    outcome = _outcome(result, now)
    if outcome == PENDING:
        due = result.decision.decided_at + decisions.HORIZON
        return f"Se podrá comprobar el {due.astimezone(page.settings.timezone):%d/%m/%Y}"
    if outcome == NOT_COMPARABLE:
        if not result.later_sales:
            return "No hay ventas comparables en su plazo"
        return "Mezcla de datos reales y ficticios"
    return "—"


def _decision_summary(
    page: Page, group: list[decisions.DecisionResult], is_demo: bool, now: datetime
) -> None:
    right, measured = decisions.hit_rate(group)
    outcomes = [_outcome(r, now) for r in group]
    timezone = page.settings.timezone
    dates = [r.decision.decided_at.astimezone(timezone) for r in group]
    with st.container(border=True):
        _data_badge(is_demo)
        st.text(f"Decididas entre el {min(dates):%d/%m/%Y} y el {max(dates):%d/%m/%Y}")
        row = st.container(horizontal=True, gap="large")
        row.metric("Evaluadas", measured, width="content")
        row.metric("Aciertos", right, width="content")
        row.metric("Errores", outcomes.count(WRONG), width="content")
        row.metric("Pendientes", outcomes.count(PENDING), width="content")
        if blocked := outcomes.count(NOT_COMPARABLE):
            row.metric(NOT_COMPARABLE, blocked, width="content")
        if measured < MIN_MEASURED_DECISIONS:
            st.warning(
                f"Muestra pequeña: {measured} de las {MIN_MEASURED_DECISIONS} decisiones "
                "evaluadas que hacen falta. No saques conclusiones."
            )


def _decision_table(page: Page, results: list[decisions.DecisionResult], now: datetime) -> None:
    rows = [
        {
            "Fecha": local_time(r.decision.decided_at, page.settings.timezone),
            "Producto": products.variant_label(r.decision.opportunity.variant),
            "Decisión": "Compraría"
            if r.decision.decision == HypotheticalDecision.BUY.value
            else "No compraría",
            "Resultado": [_outcome(r, now)],
            "Por qué no se puede comprobar": _reason(page, r, now),
            ESTIMATED: money(r.decision.opportunity.estimated_sale_price_minor, BASE_CURRENCY),
            LATER: "—"
            if r.actual_price_minor is None
            else money(r.actual_price_minor, BASE_CURRENCY),
            "Beneficio con el precio posterior": "—"
            if r.actual_profit_minor is None
            else money(r.actual_profit_minor, BASE_CURRENCY),
            "Datos": DEMO if r.decision.opportunity.uses_demo_data else REAL,
        }
        for r in results
    ]
    found = _filtered(rows)
    st.caption(f"Se muestran {len(found)} de {len(rows)}.")
    if not found:
        st.info("Ninguna decisión cumple los filtros.")
        return
    st.dataframe(
        found,
        hide_index=True,
        column_config={
            "Producto": st.column_config.Column(width=190),
            "Resultado": _state_column("Resultado", OUTCOMES),
            "Por qué no se puede comprobar": st.column_config.Column(width=250),
        },
    )


def _filtered(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    fields: tuple[tuple[str, str, str, Callable[[dict], object]], ...] = (
        ("bd_outcome", "Resultado", "Todos", lambda r: r["Resultado"][0]),
        ("bd_choice", "Decisión", "Todas", lambda r: r["Decisión"]),
        ("bd_product", "Producto", "Todos", lambda r: r["Producto"]),
        ("bd_data", "Datos", "Todos", lambda r: r["Datos"]),
    )
    active = sum(st.session_state.get(key, empty) != empty for key, empty in NO_FILTERS.items())
    found, applied = rows, []
    # Con la clave fija, el panel de filtros no se cierra al cambiar el número del título.
    with st.popover(
        f"Filtros ({active})" if active else "Filtros",
        icon=":material/filter_list:",
        key="decision_filters",
    ):
        for key, title, placeholder, value in fields:
            options = sorted({value(r) for r in rows})
            if chosen := st.multiselect(title, options, placeholder=placeholder, key=key):
                found = [r for r in found if value(r) in chosen]
                applied.append(f"{title}: {', '.join(chosen)}")
        # Dentro del panel: con él cerrado, Streamlit no entera al navegador y el filtro vuelve.
        st.button(
            "Limpiar filtros",
            icon=":material/filter_list_off:",
            key="clear_decision_filters",
            on_click=st.session_state.update,
            args=(NO_FILTERS,),
            disabled=not active,
        )
    if applied:
        st.text(f"Filtros activos: {' · '.join(applied)}")
    return found


# --- Análisis repetido en el pasado -----------------------------------------------


def _backtest(page: Page) -> None:
    session, settings = page.session, page.settings
    st.subheader("Repetir decisiones pasadas")
    st.caption(backtesting.BACKTEST_WARNING)
    variants = load_variants(session)
    if not variants:
        st.info("Primero crea un producto con una variante o importa datos en «Producto».")
        return
    today = datetime.now(settings.timezone).date()
    with st.form("backtest"):
        st.markdown("**Qué analizar**")
        variant_id, condition, region = target_fields(variants, "bt")
        st.markdown("**Periodo**")
        left, right = st.columns(2)
        first = left.date_input(
            "Desde", today - timedelta(days=90), format="DD/MM/YYYY", key="bt_start"
        )
        last = right.date_input(
            "Hasta", today - timedelta(days=30), format="DD/MM/YYYY", key="bt_end"
        )
        step = left.number_input("Una decisión cada (días)", min_value=1, value=7, key="bt_step")
        horizon = right.number_input(
            "Comparar con las ventas de los siguientes (días)", 1, 365, 30, key="bt_horizon"
        )
        only_recorded = st.checkbox(
            "Usar solo datos que ya estaban guardados en cada fecha",
            key="bt_recorded",
            help="Es la prueba más estricta. Deja fuera los precios importados después.",
        )
        st.markdown("**Costes**")
        costs = cost_fields(session, settings, "bt")
        submitted = st.form_submit_button("Simular")
    if submitted:
        st.session_state.pop(RESULT, None)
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
        st.session_state[RESULT] = Run(
            result=result,
            executed_at=datetime.now(UTC),
            target=" · ".join(
                filter(
                    None,
                    (products.variant_label(variants[variant_id]), label(condition), region),
                )
            ),
            period=f"{first:%d/%m/%Y} a {last:%d/%m/%Y}",
            step_days=int(step),
            horizon=timedelta(days=int(horizon)),
            only_recorded=only_recorded,
        )
    if run := st.session_state.get(RESULT):
        _report(run, settings)


def _situation(decision: BacktestDecision) -> str:
    """Cada decisión está en una sola situación, y «Comparada» coincide con el servicio."""
    if decision.is_measurable:
        return COMPARED
    if decision.recommendation is Recommendation.INSUFFICIENT_DATA:
        return INSUFFICIENT
    return NO_SALES if decision.horizon_complete else PENDING


def _report(run: Run, settings: Settings) -> None:
    metrics = run.result.report.metrics
    made = run.result.report.decisions
    situations = [_situation(d) for d in made]
    st.subheader("Informe")
    # Sin ningún precio no hay datos que llamar reales.
    if any(d.estimated_price_minor is not None or d.later_sales for d in made):
        _data_badge(run.result.uses_demo_data)
    every = "día" if run.step_days == 1 else f"{run.step_days} días"
    st.text(
        f"{run.target}\n"
        f"Periodo: {run.period}, una decisión cada {every}\n"
        f"Comparadas con las ventas de los {run.horizon.days} días siguientes"
        + ("\nSolo con datos ya guardados en cada fecha" if run.only_recorded else "")
    )
    st.caption(f"Ejecutado el {local_time(run.executed_at, settings.timezone)}.")
    if run.result.uses_demo_data:
        st.warning("DATOS FICTICIOS de demostración: no dicen nada del mercado real.")
    if metrics.small_sample:
        st.warning(
            f"Muestra insuficiente: {metrics.measured} decisiones comparadas de las "
            f"{MIN_MEASURED_DECISIONS} que hacen falta. No saques conclusiones."
        )

    def euros(value: int | None) -> str:
        return "Sin datos" if value is None else money(value, BASE_CURRENCY)

    with st.container(border=True):
        row = st.container(horizontal=True, gap="large")
        row.metric("Decisiones", metrics.decisions, width="content")
        row.metric("Comparadas", metrics.measured, width="content")
        row.metric("Pendientes", situations.count(PENDING), width="content")
        row.metric(NO_SALES, situations.count(NO_SALES), width="content")
        row.metric(INSUFFICIENT, metrics.insufficient, width="content")
    with st.container(border=True):
        row = st.container(horizontal=True, gap="large")
        row.metric(
            "Error medio de precio",
            euros(metrics.mean_absolute_error_minor),
            width="content",
            help="Diferencia media, hacia arriba o hacia abajo, entre el precio estimado y el "
            "posterior.",
        )
        # Con pocos casos, un porcentaje parece más sólido de lo que es.
        if not metrics.small_sample:
            row.metric(
                "Error medio relativo",
                percent(metrics.mean_absolute_error_basis_points),
                width="content",
            )
            row.metric(
                "Estimaciones optimistas",
                percent(metrics.optimistic_basis_points),
                width="content",
                help="Veces en que el precio estimado quedó por encima del posterior.",
            )
        row.metric(
            "Beneficio medio estimado", euros(metrics.mean_estimated_profit_minor), width="content"
        )
        row.metric(
            "Beneficio medio con el precio posterior",
            euros(metrics.mean_actual_profit_minor),
            width="content",
        )
        st.caption(
            f"De {metrics.reviewed} decisiones con resultado «Revisar» ya comparadas, "
            f"{metrics.reviewed_with_loss} no habrían dejado beneficio. Son cálculos sobre precios "
            "pasados, no beneficio realizado."
        )
    _chart([d for d in made if d.is_measurable], settings)
    _report_table(made, situations, run.horizon, settings)


def _chart(measured: Sequence[BacktestDecision], settings: Settings) -> None:
    if len(measured) < MIN_CHART_POINTS:
        st.caption(f"El gráfico aparece a partir de {MIN_CHART_POINTS} decisiones comparadas.")
        return
    points = [
        {
            "Fecha": d.as_of.astimezone(settings.timezone).isoformat(),
            "Precio": float(Money(price, BASE_CURRENCY).to_decimal()),
            "Serie": name,
        }
        for d in measured
        for name, price in ((ESTIMATED, d.estimated_price_minor), (LATER, d.actual_price_minor))
    ]
    sold, asked, _ = COLORS["dark" if st.context.theme.type == "dark" else "light"]
    names = [ESTIMATED, LATER]
    chart = (
        alt.Chart(alt.Data(values=points))
        .mark_line(point=alt.OverlayMarkDef(filled=True, size=70), strokeWidth=2)
        .encode(
            x=alt.X(
                "Fecha:T", title=None, axis=alt.Axis(format="%d/%m/%y", grid=False, labelBound=True)
            ),
            y=alt.Y("Precio:Q", title=f"Precio ({BASE_CURRENCY})", scale=alt.Scale(zero=False)),
            color=alt.Color(
                "Serie:N",
                scale=alt.Scale(domain=names, range=[asked, sold]),
                legend=alt.Legend(orient="top", title=None, columns=2),
            ),
            shape=alt.Shape(
                "Serie:N", scale=alt.Scale(domain=names, range=["triangle-up", "circle"])
            ),
            tooltip=[
                alt.Tooltip("Fecha:T", title="Fecha de la decisión", format="%d/%m/%Y"),
                "Serie:N",
                alt.Tooltip("Precio:Q", title=f"Precio ({BASE_CURRENCY})", format=".2f"),
            ],
        )
        .properties(height=280)
    )
    st.markdown("**Precio estimado y precio posterior, por fecha de decisión**")
    st.altair_chart(chart)


def _report_table(
    made: Sequence[BacktestDecision],
    situations: list[str],
    horizon: timedelta,
    settings: Settings,
) -> None:
    present = [s for s in SITUATIONS if s in situations]
    chosen = []
    if len(present) > 1:
        chosen = st.pills(
            "Ver solo", present, selection_mode="multi", key=f"bt_show_{'_'.join(present)}"
        )
    reasons = {
        NO_SALES: "No hubo ventas comparables en su plazo",
        INSUFFICIENT: "Faltan costes, o precios anteriores a esa fecha",
    }

    def reason(decision: BacktestDecision, situation: str) -> str:
        if situation == PENDING:
            due = (decision.as_of + horizon).astimezone(settings.timezone)
            return f"Se podrá comparar el {due:%d/%m/%Y}"
        return reasons.get(situation, "—")

    rows = [
        {
            "Fecha": f"{d.as_of.astimezone(settings.timezone):%d/%m/%Y}",
            "Situación": [situation],
            "Por qué no se compara": reason(d, situation),
            "Resultado": opportunities.RECOMMENDATION_LABELS[d.recommendation],
            "Puntuación": "—" if d.score is None else str(d.score),
            ESTIMATED: money(d.estimated_price_minor, BASE_CURRENCY),
            LATER: "—"
            if d.actual_price_minor is None
            else money(d.actual_price_minor, BASE_CURRENCY),
            "Ventas posteriores": d.later_sales,
            "Beneficio estimado": money(d.estimated_profit_minor, BASE_CURRENCY),
            "Beneficio posterior": "—"
            if d.actual_profit_minor is None
            else money(d.actual_profit_minor, BASE_CURRENCY),
        }
        for d, situation in zip(made, situations, strict=True)
        if not chosen or situation in chosen
    ]
    st.dataframe(
        rows,
        hide_index=True,
        column_config={
            "Situación": _state_column("Situación", SITUATIONS),
            "Por qué no se compara": st.column_config.Column(width=250),
        },
    )
