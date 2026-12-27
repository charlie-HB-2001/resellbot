"""«Vender»: cuánto pedir, qué oferta aceptar y el anuncio listo para copiar. No guarda nada."""

from __future__ import annotations

import streamlit as st

from app.application.calculator import Platform, platforms
from app.application.errors import RuleViolation
from app.application.sale_ad import (
    IN_PERSON,
    AdDetails,
    asking_price,
    profit_of_offer,
    write_ad,
)
from app.dashboard.common import SIZE_SYSTEMS, Page
from app.dashboard.components import remember
from app.dashboard.formatting import (
    amount,
    editable_amount,
    label,
    money,
    percent_to_basis_points,
)
from app.dashboard.views.calculator import OTHER, fee_notes
from app.domain.models import Condition, SizeError, size_in_system
from app.domain.money import BASE_CURRENCY
from app.domain.scoring import percent
from app.infrastructure.database.models import InventoryLot

DEFAULTS = {
    "ad_brand": "",
    "ad_model": "",
    "ad_size": "",
    "ad_system": "EU",
    "ad_sku": "",
    "ad_condition": None,
    "ad_wear": "",
    "ad_box": False,
    "ad_receipt": False,
    "ad_extra": "",
    "ad_cost": "",
    "ad_shipping": "0",
    "ad_wanted": "0",
    "ad_where": None,
    "ad_fee": "",
    "ad_offer": "",
}


def open_for_lot(page: Page, lot: InventoryLot) -> None:
    """Abre la página con los datos de un lote. Lo anterior se olvida: era de otro producto."""
    is_known = lot.condition != Condition.UNKNOWN
    st.session_state.update(
        DEFAULTS
        | {
            "ad_brand": lot.variant.product.brand,
            "ad_model": lot.variant.product.name,
            "ad_size": lot.variant.size,
            "ad_sku": lot.variant.sku or "",
            "ad_condition": Condition(lot.condition) if is_known else None,
            "ad_cost": editable_amount(lot.unit_cost_basis_minor, lot.currency),
        }
    )
    remember(*DEFAULTS)
    st.switch_page(page.pages["Vender"])


def render(page: Page) -> None:
    for key, value in DEFAULTS.items():
        st.session_state.setdefault(key, value)
    remember(*DEFAULTS)
    st.caption("Aquí no se guarda ni se publica nada: copias el texto y lo pegas donde vendas.")
    st.subheader("Cuánto pedir")
    _price(page)
    st.subheader("El anuncio")
    _ad()


# --- Precio -----------------------------------------------------------------------------


def _price(page: Page) -> None:
    left, right = st.columns(2)
    cost = left.text_input(
        "Lo que te costó, con envío (EUR)", key="ad_cost", help="Para una sola unidad."
    )
    wanted = right.text_input("Lo que quieres ganar (EUR)", key="ad_wanted")
    left, right = st.columns(2)
    available = [*platforms(page.session, include_known=True), IN_PERSON]
    by_name = {p.name if p.region else p.marketplace: p for p in available}
    if st.session_state["ad_where"] not in (*by_name, OTHER):
        vinted = next((name for name in by_name if name.startswith("Vinted")), None)
        st.session_state["ad_where"] = vinted or next(iter(by_name))
    where = left.selectbox("Dónde la vendes", [*by_name, OTHER], key="ad_where")
    shipping = "0"
    if where != IN_PERSON.marketplace:
        shipping = right.text_input(
            "Envío que pagas tú (EUR)", key="ad_shipping", help="0 si lo paga quien compra."
        )
    fee = ""
    if where == OTHER:
        fee = st.text_input("Comisión de esa plataforma (%)", key="ad_fee", help="0 si no cobra.")
    if not cost.strip():
        st.info("Escribe lo que te costó para saber cuánto pedir.")
        return
    try:
        platform = by_name.get(where) or Platform(
            OTHER, "", percent_to_basis_points(fee, "Comisión"), 0
        )
        cost_minor = amount(cost, "Lo que te costó")
        shipping_minor = amount(shipping, "Envío")
        config = page.settings.analysis
        price = asking_price(
            platform,
            cost_minor=cost_minor,
            outbound_shipping_minor=shipping_minor,
            wanted_minor=amount(wanted, "Lo que quieres ganar"),
            config=config,
        )
    except ValueError as exc:
        st.error(str(exc))
        return
    if price is None:
        st.error("Con esa comisión no queda nada de la venta.")
        return
    with st.container(border=True):
        row = st.container(horizontal=True, gap="large")
        row.metric("Pide al menos", money(price.asking_minor, BASE_CURRENCY), width="content")
        row.metric(
            "No bajes de",
            money(price.break_even_minor, BASE_CURRENCY),
            width="content",
            help="Por debajo de este precio pierdes dinero.",
        )
        offer = st.text_input("¿Te han hecho una oferta? (EUR)", key="ad_offer")
        if offer.strip():
            _offer(platform, offer, cost_minor, shipping_minor, page)
    st.caption(
        f"Ya descuenta la comisión, el envío y un {percent(config.return_reserve_basis_points)} "
        "por si te lo devuelven. No incluye impuestos sobre tu beneficio. Es lo que necesitas "
        "cobrar, no lo que pagará la gente: mira a cuánto se ha vendido."
    )
    fee_notes([platform], price.asking_minor)


def _offer(platform: Platform, offer: str, cost_minor: int, shipping: int, page: Page) -> None:
    try:
        profit = profit_of_offer(
            platform,
            amount(offer, "La oferta"),
            cost_minor=cost_minor,
            outbound_shipping_minor=shipping,
            config=page.settings.analysis,
        )
    except (ValueError, RuleViolation) as exc:
        st.error(str(exc))
        return
    if profit > 0:
        st.success(f"Te quedarían {money(profit, BASE_CURRENCY)}.", icon=":material/check:")
    elif profit < 0:
        st.error(
            f"Si la aceptas, el resultado es {money(profit, BASE_CURRENCY)}: pierdes dinero.",
            icon=":material/close:",
        )
    else:
        st.warning("Ni ganas ni pierdes.")


# --- Texto ------------------------------------------------------------------------------


def _ad() -> None:
    left, right = st.columns(2)
    brand = left.text_input("Marca", key="ad_brand", max_chars=60)
    model = right.text_input("Modelo", key="ad_model", max_chars=120)
    left, right = st.columns(2)
    size = left.text_input("Talla", key="ad_size", max_chars=20, placeholder="42")
    system = right.selectbox(
        "Si es solo un número, es",
        list(SIZE_SYSTEMS),
        format_func=SIZE_SYSTEMS.get,
        key="ad_system",
    )
    left, right = st.columns(2)
    condition = left.segmented_control(
        "Estado", [Condition.NEW, Condition.USED], format_func=label, key="ad_condition"
    )
    sku = right.text_input("Código del modelo (opcional)", key="ad_sku", max_chars=60)
    wear = st.text_input(
        "Cómo está",
        key="ad_wear",
        max_chars=300,
        placeholder="Dos usos, suela limpia y una marca en la puntera izquierda",
        help="Obligatorio si es usado. Cuenta también los defectos.",
    )
    row = st.container(horizontal=True)
    box = row.checkbox("Tengo la caja original", key="ad_box")
    receipt = row.checkbox("Tengo el ticket de compra", key="ad_receipt")
    extra = st.text_input("Algo más (opcional)", key="ad_extra", max_chars=300)
    if not (brand.strip() and model.strip() and size.strip() and condition):
        st.info("Escribe la marca, el modelo, la talla y el estado para tener el anuncio.")
        return
    try:
        ad = write_ad(
            AdDetails(
                brand=brand,
                model=model,
                size=size_in_system(size, system),
                condition=Condition(condition),
                wear=wear,
                sku=sku,
                has_box=box,
                has_receipt=receipt,
                extra=extra,
            )
        )
    except (SizeError, RuleViolation) as exc:
        st.error(str(exc))
        return
    st.markdown("**Título**")
    st.code(ad.title, language=None, wrap_lines=True)
    st.markdown("**Descripción**")
    st.code(ad.description, language=None, wrap_lines=True)
    st.caption(
        "El botón de copiar sale arriba a la derecha de cada texto. Léelo antes de publicarlo: "
        "responde de él quien vende. En StockX y GOAT no hace falta, allí solo pones el precio."
    )
    with st.expander("Qué fotos hacer"):
        st.markdown(
            "- El par entero, de lado y desde arriba, con luz natural.\n"
            "- Las dos suelas.\n"
            "- La etiqueta de dentro, donde se leen la talla y el código.\n"
            "- La caja con su etiqueta, si la tienes.\n"
            "- Cada defecto, de cerca."
        )
