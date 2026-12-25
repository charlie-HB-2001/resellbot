"""Los primeros pasos: el siguiente en cada página y todos en la guía."""

from __future__ import annotations

from dataclasses import dataclass

import streamlit as st

from app.application.first_steps import FirstStep, next_step
from app.dashboard.common import Page, open_form
from app.dashboard.views import operations, product


@dataclass(frozen=True, slots=True)
class StepText:
    title: str
    text: str
    button: str
    page: str
    form: str | None = None
    tab: tuple[str, str] | None = None  # clave de las pestañas y pestaña que se abre


STEPS = {
    FirstStep.PRODUCT: StepText(
        "Añade un producto y su talla",
        "Marca, nombre y la talla que quieres mirar, por ejemplo EU 42. Cada talla se sigue por "
        "separado, porque cada una tiene su precio.",
        "Añadir producto",
        "Producto",
        "product_expander",
        (product.TABS, product.ADD_DATA),
    ),
    FirstStep.PRICES: StepText(
        "Anota a cuánto se ha vendido",
        "Busca ventas ya hechas de esa talla y apunta {sales} o más, con su fecha. Los anuncios no "
        "bastan: dicen lo que alguien pide, no lo que se paga.",
        "Anotar precios",
        "Producto",
        "paste_expander",
        (product.TABS, product.ADD_DATA),
    ),
    FirstStep.OPPORTUNITY: StepText(
        "Calcula si te sale a cuenta",
        "Escribe lo que te costaría, la comisión y los envíos. Verás el beneficio estimado y "
        "cuánto pagar como máximo.",
        "Ir a calcular",
        "Oportunidades",
        "calculate_section",
    ),
    FirstStep.PURCHASE: StepText(
        "Compra tú y apúntalo",
        "ResellBot no compra. Cuando hayas comprado en la tienda, registra aquí el precio y los "
        "gastos. En simulación puedes anotar una compra inventada para practicar.",
        "Registrar compra",
        "Operaciones",
        "purchase_expander",
        (operations.TABS, operations.PURCHASES),
    ),
    FirstStep.RECEIVE: StepText(
        "Cuando te llegue, márcala como recibida",
        "Entonces pasa a tu inventario y ya puedes apuntar su venta.",
        "Marcar como recibida",
        "Operaciones",
        "purchase_status_expander",
        (operations.TABS, operations.PURCHASES),
    ),
    FirstStep.SALE: StepText(
        "Véndelo y apúntalo",
        "ResellBot no publica ni vende. Registra aquí el anuncio o la venta, con su importe y sus "
        "gastos.",
        "Apuntar la venta",
        "Operaciones",
        "sale_expander",
        (operations.TABS, operations.SALES),
    ),
    FirstStep.COLLECT: StepText(
        "Anota el cobro",
        "Cuando te paguen, marca la venta como completada y después como cobrada. Solo entonces "
        "cuenta como beneficio.",
        "Actualizar la venta",
        "Operaciones",
        "sale_update_expander",
        (operations.TABS, operations.SALES),
    ),
}


def show_next_step(page: Page) -> None:
    """Solo mientras quede algún paso del recorrido."""
    step = next_step(page.session, page.settings)
    if step is None:
        return
    with st.container(border=True):
        st.caption(f"Tu siguiente paso · {list(STEPS).index(step) + 1} de {len(STEPS)}")
        _show(page, step, "next", primary=True)


def show_step_reminder(page: Page) -> None:
    """El mismo paso en una línea, para no tener que volver a «Resumen» a mirarlo."""
    step = next_step(page.session, page.settings)
    if step is None:
        return
    texts = STEPS[step]
    with st.container(
        border=True, horizontal=True, vertical_alignment="center", key="step_reminder"
    ):
        st.markdown(f"**Paso {list(STEPS).index(step) + 1} de {len(STEPS)}.** {texts.title}")
        if st.button(texts.button, key="reminder_go", type="primary"):
            _open(page, texts)


def show_all_steps(page: Page) -> None:
    following = next_step(page.session, page.settings)
    steps = list(STEPS)
    done = len(steps) if following is None else steps.index(following)
    for number, step in enumerate(steps):
        with st.container(border=True):
            if number < done:
                st.badge("Hecho", icon=":material/check:", color="green")
            elif step is following:
                st.badge("Vas por aquí", icon=":material/arrow_forward:", color="blue")
            _show(page, step, "guide", number=number + 1, primary=step is following)


def _show(
    page: Page, step: FirstStep, place: str, *, primary: bool, number: int | None = None
) -> None:
    texts = STEPS[step]
    st.markdown(f"**{f'{number}. ' if number else ''}{texts.title}**")
    st.write(texts.text.format(sales=page.settings.analysis.min_comparable_sales))
    if st.button(
        texts.button, key=f"{place}_{step.value}", type="primary" if primary else "secondary"
    ):
        _open(page, texts)


def _open(page: Page, texts: StepText) -> None:
    if texts.tab:
        key, tab = texts.tab
        st.session_state[key] = tab
    open_form(page, texts.page, texts.form)
