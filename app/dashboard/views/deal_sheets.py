"""«Fichas»: ejemplos con la cuenta ya hecha y las fichas propias, listas para publicar."""

from __future__ import annotations

import streamlit as st

from app.application.deal_sheets import (
    ADIDAS_TERMS_URL,
    CHECKED_ON,
    FEE_BASIS_POINTS,
    FEE_URL,
    MIN_SALES,
    NIKE_TERMS_URL,
    RATE_URL,
    SHIPPING_MINOR,
    SHIPPING_URL,
    USD_PER_EUR,
    SheetResult,
    SizeResult,
    Verdict,
    evaluate_sheets,
    filter_sheets,
    sheet_sizes,
)
from app.application.own_sheets import list_sheets
from app.dashboard.common import Page
from app.dashboard.components import remember
from app.dashboard.formatting import money, optional_amount
from app.dashboard.views import calculator, own_sheets
from app.domain.money import BASE_CURRENCY
from app.domain.scoring import percent

VERDICTS = {
    Verdict.BUY: ("Compensa", "green", ":material/check:"),
    Verdict.TIGHT: ("Muy justo", "orange", ":material/warning:"),
    Verdict.SKIP: ("No compensa", "red", ":material/close:"),
}


EXAMPLES, OWN = "Ejemplos", "Tus fichas"


def render(page: Page) -> None:
    st.warning(
        "**Nike y adidas prohíben comprar en sus tiendas online para revender.** Pueden anular el "
        "pedido; Nike también puede cerrarte la cuenta y adidas, negarte la devolución. Antes de "
        "comprar, mira las condiciones de la tienda: "
        f"[Nike]({NIKE_TERMS_URL}) y [adidas]({ADIDAS_TERMS_URL}), "
        f"consultadas el {CHECKED_ON:%d/%m/%Y}.",
        icon=":material/warning:",
    )
    saved = list_sheets(page.session)
    examples, own = st.tabs([EXAMPLES, OWN], key="sheet_tabs", default=OWN if saved else EXAMPLES)
    with examples:
        _examples(page)
    with own:
        own_sheets.show(page, saved)


def _examples(page: Page) -> None:
    results = evaluate_sheets(page.settings.analysis.return_reserve_basis_points)
    st.info(
        "**Son ejemplos, no avisos de hoy.** Los precios de tienda y de reventa están publicados "
        "y enlazados, pero puede que ya no encuentres estos pares a ese precio.",
        icon=":material/info:",
    )
    left, right = st.columns(2)
    size = left.selectbox("Talla", sheet_sizes(), index=None, placeholder="Todas", key="sheet_size")
    budget = right.text_input(
        "Lo máximo que quieres gastar (EUR)", placeholder="Sin límite", key="sheet_budget"
    )
    remember("sheet_size", "sheet_budget")
    try:
        found = filter_sheets(results, size, optional_amount(budget, "Lo máximo"))
    except ValueError as exc:
        st.error(str(exc))
        return
    if not found:
        st.info("Ningún ejemplo tiene esa talla por ese precio.")
    for result in found:
        with st.container(border=True, key=f"sheet_{result.sheet.sku}"):
            _sheet(page, result)
    _method(page)


def _euros(minor: int | None) -> str:
    return "Ni gratis" if minor is None else money(minor, BASE_CURRENCY)


def _sheet(page: Page, result: SheetResult) -> None:
    sheet, best = result.sheet, result.best
    text, color, icon = VERDICTS[result.verdict]
    st.subheader(sheet.name, anchor=False)
    row = st.container(horizontal=True, vertical_alignment="center")
    row.badge(text, color=color, icon=icon)
    row.caption(f"SKU {sheet.sku}")
    st.markdown(_answer(result))
    facts = st.container(horizontal=True, gap="large")
    facts.metric("En tienda", _euros(sheet.retail_minor), width="content")
    facts.metric(f"Se vende a ({best.size})", _euros(best.resale_minor), width="content")
    facts.metric("Te quedaría", _euros(best.profit_minor), width="content")
    facts.metric("Si se vende barato", _euros(best.low_profit_minor), width="content")
    st.markdown(f"**Riesgo principal.** {sheet.risk}")
    with st.expander("Talla por talla"):
        st.dataframe([_row(size) for size in result.sizes], hide_index=True)
    if st.button(
        "Hacer la cuenta con mi precio", icon=":material/calculate:", key=f"calc_{sheet.sku}"
    ):
        calculator.fill_and_open(
            page,
            price_minor=sheet.retail_minor,
            sale_minor=best.resale_minor,
            outbound_minor=SHIPPING_MINOR,
        )
    st.caption(
        f"Tienda: [{sheet.shop}]({sheet.shop_url}). Reventa: ventas en GOAT de 90 días, según "
        f"[SneakerPulse]({sheet.resale_url}), a {sheet.resale_as_of:%d/%m/%Y}."
    )


def _answer(result: SheetResult) -> str:
    best = result.best
    if result.verdict is Verdict.BUY:
        return (
            f"**Tallas que compensan:** {', '.join(result.good_sizes)}. En la {best.size}, paga "
            f"como máximo **{_euros(best.limit_minor)}** para no perder ni vendiendo barato."
        )
    if result.verdict is Verdict.TIGHT:
        return (
            f"A precio de tienda, el margen no cubre un imprevisto. En la {best.size} tendría "
            f"sentido por debajo de **{_euros(best.limit_minor)}**."
        )
    if len(result.sizes) == 1:
        return (
            f"A precio de tienda pierdes dinero con la {best.size}. Solo tendría sentido por "
            f"debajo de **{_euros(best.limit_minor)}**."
        )
    return (
        f"A precio de tienda pierdes dinero en todas las tallas. La que menos pierde, la "
        f"{best.size}, solo tendría sentido por debajo de **{_euros(best.limit_minor)}**."
    )


def _row(size: SizeResult) -> dict[str, object]:
    return {
        "Talla": size.size,
        "Resultado": VERDICTS[size.verdict][0],
        "Te quedaría": _euros(size.profit_minor),
        "Si se vende barato": _euros(size.low_profit_minor),
        "Paga como máximo": _euros(size.limit_minor),
        "Se vende a": _euros(size.resale_minor),
        "Ventas": size.sales,
    }


def _method(page: Page) -> None:
    reserve = percent(page.settings.analysis.return_reserve_basis_points)
    rate = str(USD_PER_EUR).replace(".", ",")
    with st.expander("Cómo está hecha la cuenta"):
        st.markdown(
            f"- **Precio de venta:** el central de las ventas en GOAT, en dólares, pasado a euros "
            f"con el [cambio del BCE]({RATE_URL}) del 24/12/2026 (1 € = {rate} $). GOAT mezcla "
            "pares nuevos y usados, y en Europa el precio puede ser otro.\n"
            f"- **Gastos:** {percent(FEE_BASIS_POINTS)} de comisión, como un vendedor nuevo en "
            f"[StockX]({FEE_URL}), {_euros(SHIPPING_MINOR)} de envío y un {reserve} de reserva "
            f"por devoluciones. El envío es la [tarifa base estimada por StockX]({SHIPPING_URL}) "
            f"desde España, a {CHECKED_ON:%d/%m/%Y}: puede variar.\n"
            "- **Si se vende barato:** la misma cuenta con un precio un 10 % más bajo.\n"
            f"- **Compensa** si no pierdes ni vendiendo barato y hay al menos {MIN_SALES} ventas "
            "de esa talla. Si solo queda dinero al precio central, es **muy justo**.\n"
            "- No incluye impuestos sobre tu beneficio. Es una estimación: puedes perder dinero."
        )
