"""«Cómo funciona»: la guía de la aplicación, escrita para quien empieza."""

from __future__ import annotations

import unicodedata

import streamlit as st

from app.application import opportunities
from app.dashboard.common import Page
from app.dashboard.components import page_link
from app.dashboard.first_steps import show_all_steps
from app.dashboard.formatting import money
from app.dashboard.guide_content import (
    PAGES,
    QUESTIONS,
    RESULT_MEANINGS,
    WORDS,
    show_page_guide,
)
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import AcquisitionCosts, SellingCosts, estimate_profit, max_unit_price
from app.domain.scoring import percent

TABS = "guide_tabs"
# Un ejemplo redondo: 100 € en la tienda y 160 € en la venta, con comisión del 10 %.
EXAMPLE_SALE = 16_000
EXAMPLE_BUYING = AcquisitionCosts(unit_price_minor=10_000, inbound_shipping_minor=500)
EXAMPLE_SELLING = SellingCosts(fee_basis_points=1_000, outbound_shipping_minor=700)


def render(page: Page) -> None:
    start, each_page, numbers, words, questions = st.tabs(
        ["Empezar", "Cada página", "Las cuentas", "Palabras", "Dudas"], key=TABS
    )
    with start:
        _start(page)
    with each_page:
        _pages(page)
    with numbers:
        _numbers(page)
    with words:
        _words()
    with questions:
        for item in QUESTIONS:
            with st.expander(item.question):
                st.markdown(item.answer)


def _start(page: Page) -> None:
    st.subheader("La idea, en un minuto")
    st.markdown(
        "Revender es comprar algo y venderlo más caro. Lo difícil es saber **antes de comprar** si "
        "quedará dinero después de la comisión, los envíos y los imprevistos. ResellBot hace esa "
        "cuenta con ventas reales que tú guardas, y luego lleva el registro de lo que compras y "
        "vendes."
    )
    st.markdown(
        "- **Sí hace:** cuentas, avisos y registro.\n"
        "- **No hace:** comprar, vender ni prometer beneficios."
    )
    st.subheader("Paso a paso")
    show_all_steps(page)
    st.caption(
        "¿Solo quieres probar? Antes de añadir tu primer producto, en «Producto», «Añadir datos», "
        "puedes cargar productos ficticios. "
        "Salen marcados como DEMO."
    )


def _pages(page: Page) -> None:
    st.caption("Lo mismo que ves en el botón «Ayuda», arriba en cada página.")
    for title in PAGES:
        with st.expander(title):
            show_page_guide(title, simple=page.simple)
            page_link(page, title)


def _numbers(page: Page) -> None:
    config = page.settings.analysis
    estimate = estimate_profit(
        EXAMPLE_SALE, EXAMPLE_BUYING, EXAMPLE_SELLING, config.return_reserve_basis_points
    )

    def euros(minor: int | None) -> str:
        return money(minor, BASE_CURRENCY)

    st.subheader("Un ejemplo con números")
    st.write(
        f"Ves unas zapatillas a {euros(EXAMPLE_BUYING.unit_price_minor)} y las últimas se han "
        f"vendido por {euros(EXAMPLE_SALE)}. Parece mucho margen, pero hay que restar los gastos:"
    )
    reserve = percent(config.return_reserve_basis_points)
    st.dataframe(
        [
            {"Concepto": name, "Importe": amount}
            for name, amount in (
                ("Las vendes por", euros(EXAMPLE_SALE)),
                (
                    f"− Comisión de la plataforma ({percent(EXAMPLE_SELLING.fee_basis_points)})",
                    euros(estimate.fees_minor),
                ),
                ("− Envío a quien te compra", euros(EXAMPLE_SELLING.outbound_shipping_minor)),
                (
                    f"− Reserva por si te las devuelven ({reserve})",
                    euros(estimate.return_reserve_minor),
                ),
                ("− Lo que pagaste en la tienda", euros(EXAMPLE_BUYING.unit_price_minor)),
                ("− Envío hasta tu casa", euros(EXAMPLE_BUYING.inbound_shipping_minor)),
                ("= Te quedarían", euros(estimate.profit_minor)),
            )
        ],
        hide_index=True,
    )
    limit = max_unit_price(estimate, EXAMPLE_BUYING)
    st.markdown(
        f"El ROI es lo que ganas sobre lo que has metido: aquí, un "
        f"**{percent(estimate.roi_basis_points)}**. Y el precio máximo para no perder sería "
        f"**{euros(limit)}**."
    )
    st.subheader("De dónde sale el precio de venta")
    st.markdown(
        f"- Se usa el precio central de las ventas completadas de los últimos "
        f"{config.recent_window_days} días. Si son pocas, se miran los últimos "
        f"{config.sales_window_days}.\n"
        f"- Con menos de {config.min_comparable_sales} ventas, el resultado es siempre «Datos "
        "insuficientes».\n"
        "- También se calcula con un precio de los más bajos, para ver qué pasa si se vende barato."
    )
    st.subheader("Qué significa cada resultado")
    for result, meaning in RESULT_MEANINGS.items():
        st.markdown(f"- **{opportunities.RECOMMENDATION_LABELS[result]}:** {meaning}")
    if not page.simple:
        st.markdown(
            f"La puntuación va de 0 a 100: desde {config.review_min_score} puede salir «Revisar» "
            f"y por debajo de {config.watch_min_score}, «Descartar». Suma el margen "
            f"({config.margin_points}), la demanda ({config.demand_points}), la rapidez de venta "
            f"({config.liquidity_points}), la calidad de los datos ({config.quality_points}) y el "
            f"riesgo ({config.risk_points})."
        )
    st.caption("Son ayudas para decidir, no una promesa. La última palabra es tuya.")


def _plain(text: str) -> str:
    """Sin tildes ni mayúsculas, para buscar."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _words() -> None:
    wanted = _plain(
        st.text_input("Buscar una palabra", placeholder="Por ejemplo, ROI", key="guide_word")
    ).strip()
    found = {
        word: text
        for word, text in sorted(WORDS.items(), key=lambda item: _plain(item[0]))
        if wanted in _plain(f"{word} {text}")
    }
    if not found:
        st.info("No está en la lista. Prueba con otra palabra.")
    for word, text in found.items():
        st.markdown(f"**{word}.** {text}")
