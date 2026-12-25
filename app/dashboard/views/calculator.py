"""Calculadora rápida: si una compra saldría a cuenta, sin dar de alta el producto."""

from __future__ import annotations

import streamlit as st

from app.application.calculator import Quote, quote_sale
from app.dashboard.common import Page
from app.dashboard.components import page_link, remember
from app.dashboard.formatting import amount, money, optional_amount, percent_to_basis_points
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.domain.scoring import percent
from app.domain.sizes import CHARTS

IMPOSSIBLE = "Ni gratis"


def render(page: Page) -> None:
    if page.simple:
        _simple(page)
    else:
        _quick(page)
    st.divider()
    _sizes()


def _sizes() -> None:
    st.subheader("Convertidor de tallas")
    left, middle, right = st.columns(3)
    chart = left.selectbox("Marca", list(CHARTS), key="size_brand")
    rows = CHARTS[chart]
    systems = {
        "EU": lambda row: row.eu,
        "US de hombre": lambda row: row.us_men,
        "US de mujer": lambda row: row.us_women,
        "UK": lambda row: row.uk,
    }
    if rows[0].us_women is None:
        del systems["US de mujer"]
    system = middle.selectbox("Sistema", list(systems), key="size_system")
    value = systems[system]
    size = right.selectbox(
        "Talla",
        list(dict.fromkeys(map(value, rows))),
        index=None,
        placeholder="Elige una",
        key="size_value",
    )
    remember("size_brand", "size_system", "size_value")
    st.dataframe(
        [
            {name: read(row) for name, read in systems.items()}
            for row in rows
            if size is None or value(row) == size
        ],
        hide_index=True,
    )
    st.caption(
        "Tallas de adulto según la guía de cada marca. En otras marcas cambian: mira la etiqueta. "
        "En una variante escribe la US con su letra, como «US 8.5 M» o «US 10 W»."
    )


def _simple(page: Page) -> None:
    """Las mismas cuentas con cinco datos y una respuesta directa."""
    left, right = st.columns(2)
    price = left.text_input("Lo que te cuesta (EUR)", key="quick_price")
    sale = right.text_input("Por cuánto la venderías (EUR)", key="quick_sale")
    left, right = st.columns(2)
    inbound = left.text_input("Envío e impuestos al comprar (EUR)", "0", key="quick_inbound")
    outbound = right.text_input("Envío que pagas al vender (EUR)", "0", key="quick_outbound")
    fee = st.text_input(
        "Comisión de la plataforma (%)",
        key="quick_fee",
        help="Lo que se queda la web donde vendes. Tus tarifas guardadas se comparan solas.",
    )
    remember("quick_price", "quick_sale", "quick_inbound", "quick_outbound", "quick_fee")
    st.caption(
        "Pon el precio al que se ha vendido de verdad, no el que piden los anuncios. "
        "Aquí no se guarda nada."
    )
    quotes = _quotes(page, price, sale, inbound, outbound, fee, target=0)
    if not quotes:
        return
    best = quotes[0]
    profit = best.estimate.profit_minor
    limit = _limit(best.break_even_minor)
    with st.container(border=True):
        if profit is None:
            st.markdown("**Hasta aquí puedes pagar**")
        elif profit > 0:
            st.success("Con estos datos, ganarías dinero.", icon=":material/check:")
        elif profit < 0:
            st.error("Con estos datos, perderías dinero.", icon=":material/close:")
        else:
            st.warning("Con estos datos, ni ganas ni pierdes.")
        row = st.container(horizontal=True, gap="large")
        if profit is not None:
            row.metric("Te quedaría", money(profit, BASE_CURRENCY), width="content")
        row.metric("Paga como máximo", limit, width="content")
        st.text(f"Vendiendo en: {best.name}. Si pagas más que el máximo, pierdes dinero.")
    if len(quotes) > 1:
        st.markdown("**Según dónde la vendas**")
        st.dataframe(
            [
                {
                    "Dónde": q.name,
                    "Te quedaría": "—"
                    if q.estimate.profit_minor is None
                    else money(q.estimate.profit_minor, BASE_CURRENCY),
                    "Paga como máximo": _limit(q.break_even_minor),
                }
                for q in quotes
            ],
            hide_index=True,
        )
    reserve = percent(page.settings.analysis.return_reserve_basis_points)
    st.caption(
        f"Es una estimación. Ya guarda un {reserve} de la venta por si te devuelven el producto. "
        "No incluye impuestos sobre tu beneficio."
    )


def _quick(page: Page) -> None:
    left, right = st.columns(2)
    price = left.text_input("Lo que te cuesta (EUR)", key="quick_price")
    sale = right.text_input("Por cuánto la venderías (EUR)", key="quick_sale")
    # Una fila por pareja: en el móvil salen primero los dos precios.
    left, right = st.columns(2)
    inbound = left.text_input("Envío e impuestos al comprar (EUR)", "0", key="quick_inbound")
    outbound = right.text_input("Envío que pagas al vender (EUR)", "0", key="quick_outbound")
    left, right = st.columns(2)
    target = left.number_input(
        "ROI que quieres conseguir (%)",
        min_value=0,
        max_value=1000,
        value=20,
        step=5,
        key="quick_roi",
    )
    fee = right.text_input(
        "Comisión a mano (%)",
        key="quick_fee",
        help="Opcional. Las tarifas que tengas guardadas se comparan solas.",
    )
    remember(
        "quick_price", "quick_sale", "quick_inbound", "quick_outbound", "quick_roi", "quick_fee"
    )
    st.caption(
        "Usa como precio de venta el de ventas completadas, no el de anuncios. Sin precio de "
        "compra verás cuánto podrías pagar como máximo. Aquí no se guarda nada."
    )
    quotes = _quotes(page, price, sale, inbound, outbound, fee, target)
    if not quotes:
        return
    _best(quotes[0])
    _table(quotes, target)
    reserve = percent(page.settings.analysis.return_reserve_basis_points)
    st.caption(
        f"Estimación, no beneficio realizado. Descuenta un {reserve} de la venta como reserva por "
        "devoluciones, igual que las oportunidades. No incluye impuestos sobre tu beneficio."
    )


def _quotes(
    page: Page, price: str, sale: str, inbound: str, outbound: str, fee: str, target: int
) -> list[Quote]:
    """Las cuentas con lo escrito. Si falta algo o está mal, lo dice y no devuelve nada."""
    if not sale.strip():
        st.info("Escribe por cuánto la venderías.")
        return []
    try:
        acquisition = AcquisitionCosts(
            unit_price_minor=optional_amount(price, "Lo que te cuesta"),
            inbound_shipping_minor=amount(inbound, "Envío e impuestos al comprar"),
        )
        selling = SellingCosts(
            fee_basis_points=percent_to_basis_points(fee, "Comisión") if fee.strip() else None,
            outbound_shipping_minor=amount(outbound, "Envío que pagas al vender"),
        )
        quotes = quote_sale(
            page.session,
            sale_price_minor=amount(sale, "Por cuánto la venderías"),
            acquisition=acquisition,
            selling=selling,
            roi_basis_points=target * 100,
            config=page.settings.analysis,
        )
    except ValueError as exc:
        st.error(str(exc))
        return []
    if not quotes:
        st.info("Falta la comisión: escríbela a mano o guarda una tarifa.")
        page_link(page, "Tarifas")
    return quotes


def _best(quote: Quote) -> None:
    """La opción que más deja, para verla de un vistazo en el móvil."""
    estimate = quote.estimate
    with st.container(border=True):
        st.text(f"Donde más te quedaría: {quote.name}")
        row = st.container(horizontal=True, gap="large")
        if estimate.profit_minor is not None:
            row.metric(
                "Beneficio estimado", money(estimate.profit_minor, BASE_CURRENCY), width="content"
            )
        if estimate.roi_basis_points is not None:
            row.metric("ROI estimado", percent(estimate.roi_basis_points), width="content")
        row.metric(
            "Paga como máximo, para no perder", _limit(quote.break_even_minor), width="content"
        )


def _limit(minor: int | None) -> str:
    return IMPOSSIBLE if minor is None else money(minor, BASE_CURRENCY)


def _table(quotes: list[Quote], target: int) -> None:
    st.dataframe(
        [
            {
                "Marketplace": q.name,
                "Comisión": money(q.estimate.fees_minor, BASE_CURRENCY),
                "Beneficio": "—"
                if q.estimate.profit_minor is None
                else money(q.estimate.profit_minor, BASE_CURRENCY),
                "ROI": "—"
                if q.estimate.roi_basis_points is None
                else percent(q.estimate.roi_basis_points),
                "Compra máxima, sin perder": _limit(q.break_even_minor),
                f"Compra máxima, ROI del {target} %": _limit(q.target_minor),
            }
            for q in quotes
        ],
        hide_index=True,
    )
