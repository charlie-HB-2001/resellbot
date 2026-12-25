"""«¿Qué talla compro?»: con el precio de la tienda, qué tallas dejan dinero."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime

import streamlit as st

from app.application.fees import list_fee_schedules
from app.application.size_profits import SizeProfit, size_names, size_profits
from app.dashboard.common import Page
from app.dashboard.components import empty_state
from app.dashboard.formatting import amount, money
from app.dashboard.views import operations
from app.domain.models import ObservationType
from app.domain.money import BASE_CURRENCY, MoneyError
from app.domain.profitability import AcquisitionCosts
from app.domain.scoring import percent
from app.infrastructure.database.models import Product

FEW_SALES = 3


def show_size_choice(page: Page, product: Product) -> None:
    sold = any(
        o.observation_type == ObservationType.COMPLETED_SALE and o.discard_reason is None
        for v in product.variants
        for o in v.observations
    )
    if not sold:
        return
    st.markdown("**¿Qué talla compro?**")
    if not any(fee.currency == BASE_CURRENCY for fee in list_fee_schedules(page.session)):
        empty_state(page, "Para calcularlo hace falta la comisión de donde vendes.", "Tarifas")
        return
    columns = st.columns(3)
    price = columns[0].text_input("Precio en la tienda (EUR)", key=f"size_price_{product.id}")
    inbound = columns[1].text_input("Envío al comprar (EUR)", "0", key="size_inbound")
    outbound = columns[2].text_input(
        "Envío al vender (EUR)",
        key="size_outbound",
        help="Lo que pagarías tú por enviarla. 0 si lo paga quien compra.",
    )
    if not price.strip() or not outbound.strip():
        st.caption("Escribe el precio y el envío al vender para ver qué deja cada talla.")
        return
    try:
        acquisition = AcquisitionCosts(amount(price, "Precio"), amount(inbound, "Envío al comprar"))
        shipping = amount(outbound, "Envío al vender")
    except MoneyError as exc:
        st.error(str(exc))
        return
    found = size_profits(
        page.session,
        product,
        acquisition=acquisition,
        outbound_shipping_minor=shipping,
        config=page.settings.analysis,
        now=datetime.now(UTC),
    )
    if not found:
        st.info("Ninguna talla tiene ventas recientes en euros con las que calcular.")
        return
    _verdict(found)
    rows = zip(size_names(found), found, strict=True)
    st.dataframe([_row(name, size, simple=page.simple) for name, size in rows], hide_index=True)
    st.caption(
        "Con la mediana de las ventas de los últimos "
        f"{page.settings.analysis.sales_window_days} días, tu tarifa que más deja y una reserva "
        "por devoluciones. Es una estimación con artículos nuevos: con pocas ventas, fíate menos."
    )
    _bought(page, found, acquisition)


def _bought(page: Page, found: list[SizeProfit], acquisition: AcquisitionCosts) -> None:
    ids = [size.variants[0].id for size in found]
    sizes = dict(zip(ids, size_names(found), strict=True))
    with st.container(horizontal=True, vertical_alignment="bottom"):
        chosen = st.selectbox(
            "Talla que has comprado",
            list(sizes),
            format_func=sizes.get,
            key=f"size_bought_{found[0].variants[0].product_id}",
        )
        if st.button("Apuntar la compra", icon=":material/receipt_long:", key="size_buy"):
            operations.open_purchase(page, chosen, asdict(acquisition), BASE_CURRENCY)


def _verdict(found: list[SizeProfit]) -> None:
    winning = [size for size in found if size.profit_minor > 0]
    demo = "DATOS FICTICIOS. " if any(size.is_demo for size in found) else ""
    if not winning:
        st.warning(f"{demo}A ese precio no ganarías con ninguna talla.")
        return
    best = winning[0]
    sales = "1 venta" if best.sales == 1 else f"{best.sales} ventas"
    few = f" Ojo: solo hay {sales}." if best.sales < FEW_SALES else ""
    profit = f"{size_names(found)[0]}: {money(best.profit_minor, BASE_CURRENCY)}"
    if len(found) == 1:
        st.success(f"{demo}Ganarías con la talla {profit}.{few}")
        return
    st.success(
        f"{demo}Ganarías con {len(winning)} de {len(found)} tallas. "
        f"La que más deja es {profit}.{few}"
    )


def _row(name: str, size: SizeProfit, *, simple: bool) -> dict[str, object]:
    row = {
        "Talla": name,
        "Ganarías": money(size.profit_minor, BASE_CURRENCY),
        "Se vende por": money(size.sale_price_minor, BASE_CURRENCY),
        "Ventas": size.sales,
        "Paga como mucho": "Nada"
        if size.max_price_minor is None
        else money(size.max_price_minor, BASE_CURRENCY),
    }
    if not simple:
        row["ROI"] = "—" if size.roi_basis_points is None else percent(size.roi_basis_points)
        row["Vendiendo en"] = size.where
        colors = {f"{v.colorway or ''} {v.sku or ''}".strip() for v in size.variants}
        row["Color y SKU"] = ", ".join(sorted(filter(None, colors))) or "—"
    return row
