"""Calculadora rápida: si una compra saldría a cuenta, sin dar de alta el producto."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlencode, urlsplit

import streamlit as st

from app.application.calculator import BY_HAND, Platform, Quote, platforms, quote_sale
from app.application.fees import KNOWN_FEES_AT, charges_minimum
from app.dashboard.access import is_cloud_address, is_local_host
from app.dashboard.common import Page
from app.dashboard.components import page_link, remember
from app.dashboard.formatting import (
    amount,
    editable_amount,
    money,
    optional_amount,
    percent_to_basis_points,
)
from app.domain.money import BASE_CURRENCY
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.domain.scoring import percent
from app.domain.sizes import CHARTS

IMPOSSIBLE = "Ni gratis"
OTHER = "Otra plataforma"
# Los campos de la cuenta y su nombre en un enlace compartido. Nada de esto identifica a nadie.
LINK_FIELDS = {
    "quick_price": "compra",
    "quick_sale": "venta",
    "quick_inbound": "gastos",
    "quick_outbound": "envio",
    "quick_where": "en",
    "quick_fee": "comision",
}
LINK_NAMES = tuple(LINK_FIELDS.values())
MAX_LINK_VALUE = 40


def render(page: Page) -> None:
    _read_link()
    for key in ("quick_inbound", "quick_outbound"):
        st.session_state.setdefault(key, "0")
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


def fill_and_open(page: Page, *, price_minor: int, sale_minor: int, outbound_minor: int) -> None:
    """Abre la calculadora con una cuenta ya escrita, para cambiar solo lo que haga falta."""
    st.session_state["quick_price"] = editable_amount(price_minor, BASE_CURRENCY)
    st.session_state["quick_sale"] = editable_amount(sale_minor, BASE_CURRENCY)
    st.session_state["quick_inbound"] = "0"
    st.session_state["quick_outbound"] = editable_amount(outbound_minor, BASE_CURRENCY)
    remember(*LINK_FIELDS)
    st.switch_page(page.pages["Calculadora"])


def _read_link() -> None:
    """Rellena la cuenta con lo que trae un enlace compartido, una vez por enlace."""
    written = {name: st.query_params[name] for name in LINK_NAMES if name in st.query_params}
    if not written or st.session_state.get("quick_link") == written:
        return
    st.session_state["quick_link"] = written
    for key, name in LINK_FIELDS.items():
        if name in written:
            st.session_state[key] = written[name][:MAX_LINK_VALUE]


def _public_address(page: Page) -> str | None:
    """Dirección del panel que otra persona puede abrir, o ``None`` si solo está en este equipo."""
    address = page.settings.dashboard_url
    if address is not None:
        return None if is_local_host(urlsplit(address).netloc) else address.rstrip("/")
    if not is_cloud_address(st.context.url):
        return None
    # La app publicada se dibuja en una dirección interna: vale solo la del sitio.
    return f"https://{urlsplit(st.context.url).netloc}"


def _share(page: Page) -> None:
    address = _public_address(page)
    if address is None:
        return
    values = {name: st.session_state.get(key) for key, name in LINK_FIELDS.items()}
    query = urlencode({name: text for name, text in values.items() if text})
    with st.expander("Compartir esta cuenta", icon=":material/share:"):
        st.code(f"{address}/calculadora?{query}", language=None, wrap_lines=True)
        st.caption("Quien lo abra ve la cuenta hecha y puede cambiar los números.")


def _simple(page: Page) -> None:
    """Las mismas cuentas con cinco datos y una respuesta directa."""
    left, right = st.columns(2)
    price = left.text_input("Lo que te cuesta (EUR)", key="quick_price")
    sale = right.text_input("Por cuánto la venderías (EUR)", key="quick_sale")
    left, right = st.columns(2)
    inbound = left.text_input("Envío e impuestos al comprar (EUR)", key="quick_inbound")
    outbound = right.text_input("Envío que pagas al vender (EUR)", key="quick_outbound")
    available = platforms(page.session, include_known=True)
    names = [p.name for p in available]
    if st.session_state.get("quick_where") not in (*names, OTHER):
        st.session_state["quick_where"] = next((n for n in names if n.startswith("StockX")), OTHER)
    left, right = st.columns(2)
    where = left.selectbox("Dónde la venderías", [*names, OTHER], key="quick_where")
    fee = ""
    if where == OTHER:
        fee = right.text_input(
            "Comisión de esa plataforma (%)",
            key="quick_fee",
            help="Lo que se queda la web donde vendes. 0 si no cobra.",
        )
    remember(*LINK_FIELDS)
    st.caption(
        "Pon el precio al que se ha vendido de verdad, no el que piden los anuncios. "
        "Aquí no se guarda nada."
    )
    if where == OTHER and not fee.strip():
        st.info("Falta la comisión de esa plataforma.")
        return
    quotes = _quotes(page, price, sale, inbound, outbound, fee, target=0)
    if not quotes:
        return
    chosen = next(q for q in quotes if q.name == (BY_HAND if where == OTHER else where))
    _verdict(chosen, where)
    if len(quotes) > 1:
        st.markdown("**Si la vendieras por lo mismo en otro sitio**")
        st.dataframe(
            [
                {
                    "Dónde": OTHER if q.name == BY_HAND else q.name,
                    "Te quedaría": "—"
                    if q.estimate.profit_minor is None
                    else money(q.estimate.profit_minor, BASE_CURRENCY),
                    "Paga como máximo": _limit(q.break_even_minor),
                }
                for q in quotes
            ],
            hide_index=True,
        )
        st.caption(
            "En cada sitio se vende a un precio distinto. Mira el de cada uno antes de elegir."
        )
    fee_notes(available, quotes[0].estimate.sale_price_minor)
    reserve = percent(page.settings.analysis.return_reserve_basis_points)
    st.caption(
        f"Es una estimación. Ya guarda un {reserve} de la venta por si te devuelven el producto. "
        "No incluye impuestos sobre tu beneficio."
    )
    _share(page)


def _verdict(quote: Quote, where: str) -> None:
    profit = quote.estimate.profit_minor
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
        row.metric("Paga como máximo", _limit(quote.break_even_minor), width="content")
        st.text(f"Vendiendo en: {where}. Si pagas más que el máximo, pierdes dinero.")


def fee_notes(available: Sequence[Platform], sale_price_minor: int) -> None:
    """De dónde salen las comisiones que el usuario no ha escrito, y lo que no incluyen."""
    known = [p.marketplace for p in available if p.is_known]
    if known:
        st.caption(
            f"Comisiones de {', '.join(known)} para vender desde España, leídas en su página el "
            f"{KNOWN_FEES_AT:%d/%m/%Y}. En «Tarifas» está el detalle y puedes poner las tuyas."
        )
    for platform in available:
        if charges_minimum(platform.marketplace, sale_price_minor):
            st.caption(
                f"{platform.marketplace} cobra una comisión mínima que esta cuenta no incluye: con "
                "un precio de venta tan bajo te quedaría algo menos."
            )


def _quick(page: Page) -> None:
    left, right = st.columns(2)
    price = left.text_input("Lo que te cuesta (EUR)", key="quick_price")
    sale = right.text_input("Por cuánto la venderías (EUR)", key="quick_sale")
    # Una fila por pareja: en el móvil salen primero los dos precios.
    left, right = st.columns(2)
    inbound = left.text_input("Envío e impuestos al comprar (EUR)", key="quick_inbound")
    outbound = right.text_input("Envío que pagas al vender (EUR)", key="quick_outbound")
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
        help="Opcional, para otra plataforma. Las conocidas y tus tarifas se comparan solas.",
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
    fee_notes(platforms(page.session, include_known=True), quotes[0].estimate.sale_price_minor)
    reserve = percent(page.settings.analysis.return_reserve_basis_points)
    st.caption(
        f"Estimación, no beneficio realizado. Descuenta un {reserve} de la venta como reserva por "
        "devoluciones, igual que las oportunidades. No incluye impuestos sobre tu beneficio."
    )
    _share(page)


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
            include_known=True,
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
