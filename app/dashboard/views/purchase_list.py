"""Pegar de golpe las compras que ya se tienen en casa."""

from __future__ import annotations

from collections.abc import Iterable

import streamlit as st

from app.application.pasted_purchases import PlannedPurchase, add_purchases, read_purchases
from app.dashboard.common import SIZE_SYSTEMS, Page, form_expander, submit
from app.dashboard.formatting import label, local_time, money
from app.dashboard.views.operation_forms import IGNORE_LIMITS
from app.domain.models import Category, Condition
from app.domain.money import BASE_CURRENCY

PASTED = "purchase_list_pasted"
MAX_PREVIEW = 10


def purchase_list_form(page: Page) -> None:
    session, settings = page.session, page.settings
    with form_expander("Apuntar varias compras de una lista", "purchase_list_expander"):
        st.caption(
            "Para lo que ya tienes en casa. Una compra por línea: marca; nombre; SKU; talla; "
            "precio por unidad; fecha; unidades; tienda. Desde la fecha se puede dejar sin poner. "
            "También puedes copiar esas columnas de una hoja de cálculo. En el precio, incluye el "
            "envío y los impuestos que pagaste."
        )
        text = st.text_area(
            "Compras",
            key=f"purchase_list_text_{st.session_state.get(PASTED, 0)}",
            height=160,
            placeholder="Nike; Dunk Low; DD1391-100; 42; 119,99; 15/11/2026; 1; Nike\n"
            "adidas; Samba OG; ; 41; 95",
        )
        columns = st.columns(3)
        system = columns[0].selectbox(
            "Numeración",
            list(SIZE_SYSTEMS),
            format_func=SIZE_SYSTEMS.get,
            key="purchase_list_system",
            help="La de las tallas que son solo un número.",
        )
        condition = columns[1].selectbox(
            "Condición", list(Condition), format_func=label, key="purchase_list_condition"
        )
        category = columns[2].selectbox(
            "Categoría de los nuevos",
            [None, *Category],
            format_func=label,
            key="purchase_list_category",
        )
        st.button("Revisar la lista", key="review_purchase_list")
        if not text.strip():
            return
        reading = {
            "system": system,
            "timezone": settings.timezone,
            "simulation": settings.simulation_mode,
        }
        found = read_purchases(session, text, **reading)
        if found.errors:
            st.error("  \n".join(found.errors[:MAX_PREVIEW]))
            return
        _preview(page, found.planned)
        if not found.new:
            st.info("Todo lo de la lista ya está apuntado.")
            return
        st.markdown(
            f"**Unidades nuevas: {found.units}. Coste: {money(found.cost_minor, BASE_CURRENCY)}.** "
            "Entran en tu inventario como recibidas"
            f"{', en simulación' if settings.simulation_mode else ''}."
        )
        ignore = st.checkbox(IGNORE_LIMITS, key="purchase_list_ignore_limits")
        if st.button(f"Guardar compras: {len(found.new)}", key="save_purchase_list"):

            def save() -> str:
                saved = add_purchases(
                    session,
                    text,
                    **reading,
                    condition=condition,
                    category=category,
                    limits=settings.capital,
                    ignore_limits=ignore,
                )
                st.session_state[PASTED] = st.session_state.get(PASTED, 0) + 1
                return f"Compras apuntadas: {saved}. Ya están en tu inventario."

            submit(session, save)


def _preview(page: Page, planned: Iterable[PlannedPurchase]) -> None:
    planned = list(planned)
    for purchase in planned[:MAX_PREVIEW]:
        item, day = purchase.item, purchase.purchase_at
        parts = [
            f"{item.brand} {item.name}, {item.size}",
            f"{purchase.quantity} × {money(purchase.unit_price_minor, BASE_CURRENCY)}",
            local_time(day, page.settings.timezone)[:10] if day else "sin fecha: cuenta desde hoy",
        ]
        if purchase.exists:
            parts.append("ya estaba")
        st.text(" · ".join(parts))
    if len(planned) > MAX_PREVIEW:
        st.caption(f"… y {len(planned) - MAX_PREVIEW} más.")
