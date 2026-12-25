"""Oportunidades: filtrar, ordenar, abrir el detalle y calcular."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from app.application import alerts, opportunities, products
from app.application.market_data import data_status
from app.application.opportunities import OpportunityFilter, OpportunityOrder
from app.application.tasks import alert_policy
from app.config import Settings
from app.dashboard.common import (
    LAST_VARIANT,
    SCROLL_TO,
    Page,
    load_variants,
    recommendation_text,
    submit,
)
from app.dashboard.components import (
    download_csv,
    empty_state,
    filter_panel,
    open_row,
    remember,
    select_row,
    show_active_filters,
)
from app.dashboard.costs import cost_fields, target_fields
from app.dashboard.formatting import decimal_amount, iso_local, label
from app.dashboard.views.opportunity_detail import show_detail, show_simple_detail
from app.domain.models import Confidence, OpportunityStatus, SourceType
from app.domain.money import BASE_CURRENCY
from app.domain.scoring import percent
from app.infrastructure.database.models import Opportunity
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
DATA = {None: "Todos", False: "Solo reales", True: "Solo DEMO"}
ORDERS = {
    OpportunityOrder.SCORE: "Puntuación",
    OpportunityOrder.CONSERVATIVE_PROFIT: "Beneficio conservador",
    OpportunityOrder.ROI: "ROI base",
    OpportunityOrder.COMPARABLE_SALES: "Ventas comparables",
    OpportunityOrder.DATA_AGE: "Datos más recientes",
}
# Valor de cada filtro cuando no filtra.
NO_FILTERS = {
    "f_brand": [],
    "f_category": [],
    "f_size": [],
    "f_confidence": [],
    "f_score": 0,
    "f_roi": None,
    "f_age": None,
    "f_data": None,
}
TABLE = "opportunity"


def render(page: Page) -> None:
    now = datetime.now(UTC)
    st.caption(opportunities.ESTIMATE_WARNING)
    everything = opportunities.list_opportunities(page.session, include_closed=True)
    if everything and page.simple:
        _simple_list(page, everything, now)
    elif everything:
        _list(page, everything, now)
    elif data_status(page.session).origins:
        st.info("Ya tienes precios guardados. Calcula aquí debajo tu primera oportunidad.")
    else:
        empty_state(
            page,
            "Todavía no hay oportunidades. Hace falta un producto con su talla y precios de "
            "mercado, que se añaden en «Producto». Después, calcula una en esta página.",
            "Producto",
        )
    _calculate(page)


def _list(page: Page, everything: list[Opportunity], now: datetime) -> None:
    chosen_filter, order, include_closed = _toolbar(everything)
    listed = [o for o in everything if include_closed or o.status in opportunities.OPEN_STATUSES]
    found = opportunities.sort_opportunities(
        [o for o in listed if chosen_filter.matches(o, now)], order, now
    )
    if not listed:
        st.info("No hay oportunidades abiertas. Calcula una o incluye las cerradas.")
        return
    if not found:
        st.info("Ninguna oportunidad cumple los filtros.")
        return
    demo = sum(o.uses_demo_data for o in found)
    st.caption(
        f"Se muestran {len(found)} de {len(listed)}."
        + (f" Con DATOS FICTICIOS de demostración: {demo}." if demo else "")
        + " Marca una fila para abrir su detalle."
    )
    chosen = _table(found, now)
    download_csv(
        "Descargar estas oportunidades (CSV)", "oportunidades", _export(found, now, page.settings)
    )
    if chosen is not None:
        with st.container(border=True, key="opportunity_detail"):
            show_detail(page, chosen, now)
            st.button(
                "Cerrar detalle",
                icon=":material/close:",
                key="close",
                on_click=open_row,
                args=(TABLE, None),
            )


def _simple_list(page: Page, everything: list[Opportunity], now: datetime) -> None:
    """Las abiertas, de mejor a peor, con lo justo para decidir."""
    found = opportunities.sort_opportunities(
        [o for o in everything if o.status in opportunities.OPEN_STATUSES],
        OpportunityOrder.SCORE,
        now,
    )
    if not found:
        st.info("No hay oportunidades abiertas. Calcula una aquí debajo.")
        return
    st.caption("De mejor a peor. Marca una fila para ver por qué y cuánto pagar.")
    chosen = select_row(
        TABLE,
        [o.id for o in found],
        [
            {
                "Producto": products.variant_label(o.variant),
                "Resultado": recommendation_text(o),
                "Beneficio estimado": decimal_amount(o.estimated_profit_minor, BASE_CURRENCY),
                "Te cuesta": decimal_amount(o.estimated_acquisition_cost_minor, BASE_CURRENCY),
                "Datos": "FICTICIOS" if o.uses_demo_data else "Reales",
            }
            for o in found
        ],
        placeholder="Desconocido",
        column_config={
            "Producto": st.column_config.Column(width=190),
            "Beneficio estimado": st.column_config.NumberColumn(format="euro"),
            "Te cuesta": st.column_config.NumberColumn(format="euro"),
        },
    )
    if opened := next((o for o in found if o.id == chosen), None):
        with st.container(border=True, key="opportunity_detail"):
            show_simple_detail(page, opened, now)


def _toolbar(
    everything: list[Opportunity],
) -> tuple[OpportunityFilter, OpportunityOrder, bool]:
    row = st.container(horizontal=True, vertical_alignment="bottom")
    with filter_panel("filters", NO_FILTERS, row):
        chosen_filter = _filters(everything)
    order = row.selectbox(
        "Ordenar por", list(ORDERS), format_func=ORDERS.get, key="order", width=220
    )
    include_closed = row.checkbox("Incluir descartadas y cerradas", key="include_closed")
    remember("order", "include_closed")
    show_active_filters(_active_filters(chosen_filter))
    return chosen_filter, order, include_closed


def _filters(everything: list[Opportunity]) -> OpportunityFilter:
    """Filtros con los valores presentes en los datos, también los de las cerradas."""

    def options(values: set) -> list:
        return sorted(values, key=lambda v: (v is None, str(v)))

    catalog = [o.variant.product for o in everything]
    left, right = st.columns(2)
    brands = left.multiselect(
        "Marca", options({p.brand for p in catalog}), placeholder="Todas", key="f_brand"
    )
    categories = right.multiselect(
        "Categoría",
        options({p.category for p in catalog}),
        format_func=label,
        placeholder="Todas",
        key="f_category",
    )
    sizes = left.multiselect(
        "Talla", options({o.variant.size for o in everything}), placeholder="Todas", key="f_size"
    )
    confidences = right.multiselect(
        "Confianza",
        [c.value for c in Confidence],
        format_func=label,
        placeholder="Todas",
        key="f_confidence",
    )
    score = left.slider("Puntuación mínima", 0, 100, key="f_score")
    roi = right.number_input("ROI mínimo (%)", value=None, step=5, key="f_roi")
    age = left.selectbox(
        "Antigüedad máxima de los datos", list(AGES), format_func=AGES.get, key="f_age"
    )
    demo = right.selectbox("Datos", list(DATA), format_func=DATA.get, key="f_data")
    return OpportunityFilter(
        brands=frozenset(brands),
        categories=frozenset(categories),
        sizes=frozenset(sizes),
        confidences=frozenset(confidences),
        min_score=score or None,
        min_roi_basis_points=None if roi is None else round(roi * 100),
        max_data_age_days=age,
        uses_demo_data=demo,
    )


def _active_filters(chosen: OpportunityFilter) -> list[str]:
    lists = (
        ("Marca", chosen.brands),
        ("Categoría", {label(c) for c in chosen.categories}),
        ("Talla", chosen.sizes),
        ("Confianza", {label(c) for c in chosen.confidences}),
    )
    active = [f"{name}: {', '.join(sorted(values))}" for name, values in lists if values]
    if chosen.min_score is not None:
        active.append(f"Puntuación desde {chosen.min_score}")
    if chosen.min_roi_basis_points is not None:
        active.append(f"ROI desde {percent(chosen.min_roi_basis_points)}")
    if chosen.max_data_age_days is not None:
        active.append(f"Datos de hasta {AGES[chosen.max_data_age_days]}")
    if chosen.uses_demo_data is not None:
        active.append(f"Datos: {DATA[chosen.uses_demo_data].lower()}")
    return active


def _table(found: list[Opportunity], now: datetime) -> Opportunity | None:
    """La lista, y la oportunidad marcada en ella."""
    chosen = select_row(
        TABLE,
        [o.id for o in found],
        [_row(o, now) for o in found],
        placeholder="Desconocido",
        column_config={
            "Producto": st.column_config.Column(width=190),
            **{
                name: st.column_config.NumberColumn(format="euro")
                for name in ("Beneficio conservador", "Beneficio base", "Coste")
            },
            "ROI base": st.column_config.NumberColumn(format="percent", width=100),
            "Puntuación": st.column_config.Column(width=100),
        },
    )
    return next((o for o in found if o.id == chosen), None)


def _row(opportunity: Opportunity, now: datetime) -> dict[str, object]:
    # Los importes van como número para que ordenar por una columna sea correcto.
    roi = opportunity.estimated_roi_basis_points
    return {
        "Producto": products.variant_label(opportunity.variant),
        "Datos": "FICTICIOS" if opportunity.uses_demo_data else "Reales",
        "Resultado": recommendation_text(opportunity),
        "Beneficio conservador": decimal_amount(
            opportunities.conservative_profit(opportunity), BASE_CURRENCY
        ),
        "Beneficio base": decimal_amount(opportunity.estimated_profit_minor, BASE_CURRENCY),
        "ROI base": None if roi is None else roi / 10_000,
        "Puntuación": opportunity.score,
        "Ventas comparables": opportunities.comparable_sales(opportunity),
        "Antigüedad (días)": opportunities.data_age_days(opportunity, now),
        "Confianza": label(opportunity.confidence),
        "Coste": decimal_amount(opportunity.estimated_acquisition_cost_minor, BASE_CURRENCY),
        "Estado": label(opportunity.status),
    }


def _export(found: list[Opportunity], now: datetime, settings: Settings) -> list[dict[str, object]]:
    rows = []
    for o in found:
        variant, roi = o.variant, o.estimated_roi_basis_points
        rows.append(
            {
                "oportunidad": o.id,
                "marca": variant.product.brand,
                "producto": variant.product.name,
                "talla": variant.size,
                "sku": variant.sku or "",
                "datos": label(SourceType.DEMO) if o.uses_demo_data else "Reales",
                "resultado": recommendation_text(o),
                "estado": label(o.status),
                "beneficio_conservador_estimado": decimal_amount(
                    opportunities.conservative_profit(o), o.currency
                ),
                "beneficio_base_estimado": decimal_amount(o.estimated_profit_minor, o.currency),
                "coste_estimado": decimal_amount(o.estimated_acquisition_cost_minor, o.currency),
                "moneda": o.currency,
                "roi_base_porcentaje": "" if roi is None else roi / 100,
                "puntuacion": o.score,
                "confianza": label(o.confidence),
                "ventas_comparables": opportunities.comparable_sales(o),
                "antiguedad_datos_dias": opportunities.data_age_days(o, now),
                "calculada": iso_local(o.calculated_at, settings.timezone),
            }
        )
    return rows


def _calculate(page: Page) -> None:
    session, settings = page.session, page.settings
    variants = load_variants(session)
    if not variants:
        return
    st.subheader("Calcular oportunidad")
    st.caption(
        "Elige qué comprarías y a qué precio. ResellBot lo compara con las ventas que has guardado."
        if page.simple
        else "Sin precio de compra no hay beneficio ni puntuación, pero el detalle dirá cuánto "
        "podrías pagar como máximo."
    )
    with st.container(key="calculate_section"), st.form("calculate"):
        variant_id, condition, region = target_fields(variants, "calc", simple=page.simple)
        costs = cost_fields(session, settings, "calc", simple=page.simple)
        submitted = st.form_submit_button("Calcular")
    if submitted:

        def calculate() -> str:
            opportunity = opportunities.calculate_opportunity(
                session,
                variant_id,
                costs.acquisition(price_required=False),
                costs.selling(),
                condition=condition,
                region=region,
                fee_schedule_id=costs.fee_schedule_id,
                config=settings.analysis,
            )
            session.commit()
            open_row(TABLE, opportunity.id)
            st.session_state[LAST_VARIANT] = variant_id
            st.session_state[SCROLL_TO] = "opportunity_detail"
            outcome = alerts.alert_opportunity(
                session,
                opportunity,
                build_notifier(settings),
                alert_policy(settings),
            )
            message = f"Resultado: {recommendation_text(opportunity).lower()}."
            if opportunity.score is not None and not page.simple:
                message += f" Puntuación {opportunity.score}/100."
            if opportunity.status == OpportunityStatus.DISMISSED:
                reasons = " ".join(opportunity.analysis["reasons"])
                message += f" {reasons}"
                if not page.simple:
                    message += " Marca «Incluir descartadas» para ver el detalle."
            return " ".join(filter(None, (message, ALERT_MESSAGES.get(outcome))))

        submit(session, calculate)
