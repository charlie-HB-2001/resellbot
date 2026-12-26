"""Ficha de producto: resumen, comparación, precios, lanzamientos y entrada de datos."""

from __future__ import annotations

import csv
import io
import logging
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import altair as alt
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.application import connectors, drops, opportunities, products
from app.application.alerts import is_web_url
from app.application.errors import PERSISTENCE_MESSAGE, RuleViolation
from app.application.market_data import (
    MAX_REASON,
    ImportReport,
    add_manual_observation,
    discard_observation,
    import_observations,
    list_observations,
)
from app.application.pasted_prices import add_pasted_prices
from app.application.pasted_products import PlannedVariant, add_products, read_products
from app.application.price_watches import set_watch, watch_states
from app.application.summary import upcoming_drops
from app.config import Settings
from app.dashboard.common import (
    LAST_VARIANT,
    SCROLL_TO,
    SIZE_SYSTEMS,
    Page,
    form_expander,
    submit,
    texts,
)
from app.dashboard.components import (
    SERIES_COLORS,
    download_csv,
    empty_state,
    mode_tabs,
    select_row,
    show_chart,
)
from app.dashboard.formatting import (
    amount,
    decimal_amount,
    editable_amount,
    iso_local,
    label,
    local_time,
    local_to_utc,
    money,
)
from app.dashboard.views import comparison
from app.dashboard.views.size_choice import show_size_choice
from app.domain.models import (
    Category,
    Condition,
    ObservationType,
    SourceType,
    WatchDirection,
    size_in_system,
)
from app.domain.money import BASE_CURRENCY, CURRENCY_EXPONENTS
from app.infrastructure.connectors.base import ConnectorError, FetchResult, FetchScope
from app.infrastructure.connectors.manual_csv import (
    EXPECTED_COLUMNS,
    OPTIONAL_COLUMNS,
    ManualCsvConnector,
    decode_csv,
)
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.models import Drop, MarketObservation, Product, Variant

logger = logging.getLogger(__name__)

# Con esta clave, otra página puede abrir la ficha por una pestaña concreta.
TABS = "product_tabs"
ADD_DATA = "Añadir datos"
PASTED = "products_pasted"
MAX_PREVIEW = 20
PRO_TABS = ("Comparar", "Lanzamientos")

# Un color fijo por tipo de precio, en claro y en oscuro.
SERIES = ("Venta completada", "Precio pedido", "Precio oficial")
SERIES_BY_TYPE = {
    ObservationType.COMPLETED_SALE.value: SERIES[0],
    ObservationType.ACTIVE_LISTING.value: SERIES[1],
    ObservationType.ASK.value: SERIES[1],
    ObservationType.OFFICIAL_RETAIL.value: SERIES[2],
}


SOURCE_EXAMPLE = "Dónde lo has visto: Wallapop, StockX…"
SKU_HELP = "El código de modelo que viene en la caja, por ejemplo DD1391-100."
SIMPLE_KINDS = [ObservationType.COMPLETED_SALE, ObservationType.ACTIVE_LISTING]
PERIODS = {
    "30 días": timedelta(days=30),
    "90 días": timedelta(days=90),
    "1 año": timedelta(days=365),
    "Todo": None,
}


def render(page: Page) -> None:
    catalog = products.list_products(page.session)
    if not catalog:
        st.info(
            "Todavía no hay productos. Añade el primero o carga los datos de demostración para "
            "probar."
            if page.simple
            else "Todavía no hay productos. Añade uno, importa un CSV con precios o carga los "
            "datos de demostración."
        )
        _data_entry(page, None, None)
        return
    left, right = st.columns([3, 2])
    with left:
        product = _choose_product(catalog)
    with right:
        variant = _choose_variant(product.variants, product.id, simple=page.simple)
    linked_drops = [d for d in drops.list_drops(page.session) if d.product_id == product.id]
    recorded = list_observations(page.session, variant.id) if variant else []
    observations = _in_use(recorded)
    _heading(page, product, linked_drops)
    names = ["Resumen", "Comparar", "Precios", "Lanzamientos", "Datos", ADD_DATA]
    if page.simple:
        names = [name for name in names if name not in PRO_TABS]
    tabs = mode_tabs(names, TABS)
    with tabs["Resumen"]:
        _summary(page, product, variant)
    if not page.simple:
        with tabs["Comparar"]:
            comparison.render(page, product, _variant_text)
        with tabs["Lanzamientos"]:
            _drops_table(page, linked_drops)
    with tabs["Precios"]:
        if _has_prices(variant, observations):
            _prices(page, variant, observations)
    with tabs["Datos"]:
        if _has_prices(variant, recorded):
            _observations(page, variant, recorded)
    with tabs[ADD_DATA]:
        _data_entry(page, product, variant)


def _in_use(observations: Iterable[MarketObservation]) -> list[MarketObservation]:
    return [o for o in observations if o.discard_reason is None]


def _choose_product(catalog: list[Product]) -> Product:
    by_id = {p.id: p for p in catalog}
    if (created := st.session_state.pop("created_product", None)) in by_id:
        # Se deja abierto lo siguiente: sus precios o, si se guardó sin talla, la primera.
        sized = bool(by_id[created].variants)
        st.session_state.update(
            {
                "product": created,
                TABS: ADD_DATA,
                "product_expander": False,
                "variant_expander": not sized,
                "paste_expander": sized,
                SCROLL_TO: "paste_expander" if sized else "variant_expander",
            }
        )
    linked = st.query_params.get("producto")
    unknown = False
    if "product" not in st.session_state:
        # Al cambiar de página se borra el parámetro: se recuerda aparte el último producto visto.
        for wanted in filter(None, (linked, st.session_state.get("last_product"))):
            if wanted.isdecimal() and int(wanted) in by_id:
                st.session_state["product"] = int(wanted)
                break
            unknown = unknown or wanted == linked

    def option(product_id: int) -> str:
        product = by_id[product_id]
        # Con el SKU en el texto, el buscador de la lista también lo encuentra.
        skus = sorted({v.sku for v in product.variants if v.sku})
        return " · ".join([f"{product.brand} {product.name}", *skus])

    product = by_id[
        st.selectbox(
            "Producto",
            list(by_id),
            format_func=texts(by_id, option),
            key="product",
            help="Escribe parte de la marca, del nombre o del SKU para buscarlo.",
        )
    ]
    if unknown:
        st.warning(
            "El enlace apunta a un producto que no existe en esta base de datos. "
            f"Se muestra {product.brand} {product.name}."
        )
    st.query_params["producto"] = st.session_state["last_product"] = str(product.id)
    return product


def _choose_variant(variants: list[Variant], product_id: int, *, simple: bool) -> Variant | None:
    """La variante elegida vale para todas las pestañas."""
    if not variants:
        return None
    by_id = {v.id: v for v in variants}
    key = f"sheet_variant_{product_id}"
    if (created := st.session_state.pop("created_variant", None)) in by_id:
        st.session_state[key] = created
    variant_id = st.selectbox(
        "Talla" if simple else "Variante",
        list(by_id),
        format_func=texts(by_id, lambda i: _variant_text(by_id[i])),
        key=key,
        help="Vale para «Precios», «Datos» y «Añadir un precio a mano».",
    )
    st.session_state[LAST_VARIANT] = variant_id
    return by_id[variant_id]


def _variant_text(variant: Variant) -> str:
    return " · ".join(filter(None, (variant.size, variant.colorway, variant.sku, variant.region)))


def _heading(page: Page, product: Product, linked_drops: list[Drop]) -> None:
    st.subheader(f"{product.brand} {product.name}")
    coming = [d for d in upcoming_drops(page.session) if d.product_id == product.id]
    skus = sorted({v.sku for v in product.variants if v.sku})
    facts = {
        "Categoría": label(product.category) if product.category else "sin indicar",
        "SKU": ", ".join(skus) or "sin indicar",
        "Variantes": str(len(product.variants)),
        "Próximo lanzamiento": (
            f"{drops.release_text(coming[0], page.settings.timezone)} "
            f"({label(coming[0].release_status).lower()})"
            if coming
            else "ninguno con fecha"
        ),
    }
    if page.simple:
        # Lo vacío y lo que lleva a páginas del modo Pro solo ocupa sitio.
        facts = {"Categoría": facts["Categoría"], "SKU": facts["SKU"]}
        facts = {name: value for name, value in facts.items() if value != "sin indicar"}
    if facts:
        st.text(" · ".join(f"{name}: {value}" for name, value in facts.items()))
    urls = [d.official_url for d in (*coming, *linked_drops) if is_web_url(d.official_url)]
    if urls:
        st.link_button("Abrir la página oficial", urls[0], icon=":material/open_in_new:")


def _summary(page: Page, product: Product, variant: Variant | None) -> None:
    if product.description or not page.simple:
        st.text(product.description or "Sin descripción.")
    if not product.variants:
        st.info(f"Este producto no tiene tallas. Añade la primera en «{ADD_DATA}».")
        return
    observations = [o for v in product.variants for o in _in_use(v.observations)]
    sales = [o for o in observations if o.observation_type == ObservationType.COMPLETED_SALE]
    row = st.container(horizontal=True, gap="medium")
    row.metric("Precios guardados", len(observations), width="content")
    row.metric("De ellos, ventas completadas", len(sales), width="content")
    row.metric("Precio más reciente", _last_date(page, observations), width="content")
    st.markdown("**Tallas**" if page.simple else "**Variantes**")
    st.dataframe(
        [
            {
                "Talla": v.size,
                "SKU": v.sku or "—",
                **(
                    {}
                    if page.simple
                    else {
                        "Color": v.colorway or "Desconocido",
                        "Región": v.region or "Desconocida",
                    }
                ),
                "Precios": len(_in_use(v.observations)),
                "Precio más reciente": _last_date(page, _in_use(v.observations)),
            }
            for v in product.variants
        ],
        hide_index=True,
    )
    show_size_choice(page, product)
    if variant:
        _watch_form(page, variant)


def _watch_form(page: Page, variant: Variant) -> None:
    """A qué precio avisar de esta talla: uno para comprar y otro para vender."""
    states = {
        s.watch.direction: s
        for s in watch_states(page.session, datetime.now(UTC), variant_id=variant.id)
    }

    def saved(direction: WatchDirection) -> str:
        state = states.get(direction)
        return "" if state is None else editable_amount(state.watch.target_minor, BASE_CURRENCY)

    st.markdown("**Avísame de esta talla**")
    st.text(products.variant_label(variant))
    for state in states.values():
        if state.reached:
            verb = "Lo piden por" if state.watch.direction == WatchDirection.BELOW else "Lo pagan a"
            price = money(state.best.price_minor, state.best.currency)
            st.success(f"Precio alcanzado. {verb} {price} en {state.best.source.name}.")
    with st.form(f"watch_{variant.id}"):
        left, right = st.columns(2)
        below = left.text_input(
            "Si la piden por este precio o menos (EUR)",
            saved(WatchDirection.BELOW),
            key=f"watch_below_{variant.id}",
        )
        above = right.text_input(
            "Si la pagan a este precio o más (EUR)",
            saved(WatchDirection.ABOVE),
            key=f"watch_above_{variant.id}",
        )
        st.caption(
            "Vacío: sin aviso. Cuentan los precios de artículos nuevos guardados en las últimas "
            "48 horas, sin envío ni comisiones."
            + ("" if page.settings.telegram_enabled else " Sin Telegram, sale solo en «Resumen».")
        )
        if st.form_submit_button("Guardar avisos"):

            def save() -> str:
                for direction, text in (
                    (WatchDirection.BELOW, below),
                    (WatchDirection.ABOVE, above),
                ):
                    target = amount(text, "El precio") if text.strip() else None
                    set_watch(page.session, variant.id, direction, target)
                return f"Avisos guardados: {products.variant_label(variant)}."

            submit(page.session, save)


def _last_date(page: Page, observations: list[MarketObservation]) -> str:
    if not observations:
        return "Ninguno"
    last = max(o.observed_at for o in observations)
    return f"{last.astimezone(page.settings.timezone):%d/%m/%Y}"


def _drops_table(page: Page, linked_drops: list[Drop]) -> None:
    if not linked_drops:
        empty_state(
            page,
            "Este producto no tiene lanzamientos. Se registran en «Lanzamientos».",
            "Lanzamientos",
        )
        return
    st.dataframe(
        [
            {
                "Fecha": drops.release_text(d, page.settings.timezone),
                "Estado": label(d.release_status),
                "Precio oficial": money(d.retail_price_minor, d.currency),
                "Fuente": d.source.name,
                "Tienda oficial": d.official_url if is_web_url(d.official_url) else "",
            }
            for d in linked_drops
        ],
        hide_index=True,
        column_config={"Tienda oficial": st.column_config.LinkColumn()},
    )


def _has_prices(variant: Variant | None, observations: list[MarketObservation]) -> bool:
    """Explica qué falta cuando todavía no hay precios que enseñar."""
    if variant is None:
        st.info(f"Los precios se guardan por talla. Añade la primera en «{ADD_DATA}».")
    elif not observations:
        st.info(f"No hay precios de {_variant_text(variant)}. Anótalos en «{ADD_DATA}».")
    elif any(o.source.source_type == SourceType.DEMO for o in observations):
        st.warning("Incluye DATOS FICTICIOS de demostración.")
    return bool(observations)


def _prices(page: Page, variant: Variant, observations: list[MarketObservation]) -> None:
    st.markdown(f"**Histórico de precios de {_variant_text(variant)}**")
    controls = st.container(horizontal=True, gap="medium")
    period = controls.segmented_control(
        "Periodo", list(PERIODS), default="Todo", required=True, key="price_period"
    )
    currencies = sorted({o.currency for o in observations})
    currency = currencies[0]
    if len(currencies) > 1:
        currency = controls.segmented_control(
            "Moneda",
            currencies,
            default=currency,
            required=True,
            key=f"sheet_currency_{variant.id}",
            help="Cada moneda se muestra por separado. No se convierten.",
        )
    since = datetime.now(UTC) - PERIODS[period] if PERIODS[period] else None
    shown = [
        o
        for o in observations
        if o.currency == currency and (since is None or o.observed_at >= since)
    ]
    drawn = [o for o in shown if o.observation_type in SERIES_BY_TYPE]
    if drawn:
        counts = Counter(SERIES_BY_TYPE[o.observation_type] for o in drawn)
        detail = ", ".join(f"{kind}: {counts[kind]}" for kind in SERIES if counts[kind])
        last = drawn[0]  # vienen de la más reciente a la más antigua
        st.caption(
            f"Puntos en {currency}: {len(drawn)} ({detail}). Último: "
            f"{local_time(last.observed_at, page.settings.timezone)}, "
            f"{money(last.price_minor, last.currency)}, "
            f"{SERIES_BY_TYPE[last.observation_type].lower()}."
        )
        _price_chart(page, drawn, currency)
        st.caption(
            "Solo «Venta completada» es un precio al que se vendió. Un precio pedido no lo es. "
            "Los puntos no se unen porque pueden ser de fuentes o condiciones distintas."
        )
    else:
        st.info(f"No hay precios en {currency} que dibujar en este periodo. Prueba con «Todo».")
    if bids := len(shown) - len(drawn):
        st.caption(f"Pujas sin dibujar: {bids}. Están en «Datos».")


def _origin(observation: MarketObservation) -> dict[str, str]:
    reference = observation.source_reference
    return {
        "Región": observation.region or "Desconocida",
        "Origen": label(observation.source.source_type),
        "Verificado": "Sí" if observation.is_verified else "No",
        "Enlace original": reference if is_web_url(reference) else "",
        "Referencia": reference or "—",
    }


def _observations(page: Page, variant: Variant, observations: list[MarketObservation]) -> None:
    st.markdown(f"**De dónde salen los precios de {_variant_text(variant)}**")
    by_source: dict[str, list[MarketObservation]] = {}
    for o in _in_use(observations):
        by_source.setdefault(o.source.name, []).append(o)
    st.dataframe(
        [
            {
                "Fuente": name,
                "Origen": label(found[0].source.source_type),
                "Precios": len(found),
                "Más reciente": _last_date(page, found),
            }
            for name, found in by_source.items()
        ],
        hide_index=True,
    )
    st.markdown("**Precios guardados**")
    st.caption("Marca una fila para descartar un precio mal anotado, o para recuperarlo.")
    chosen = select_row(
        "observation",
        [o.id for o in observations],
        [
            {
                "Fecha": local_time(o.observed_at, page.settings.timezone),
                "Tipo": label(o.observation_type),
                "Precio": money(o.price_minor, o.currency),
                "Estado": "En uso" if o.discard_reason is None else "Descartado",
                "Condición": label(o.condition),
                "Fuente": o.source.name,
                **({} if page.simple else _origin(o)),
            }
            for o in observations
        ],
        column_config={
            "Estado": st.column_config.Column(width=100),
            "Enlace original": st.column_config.LinkColumn(),
        },
    )
    if chosen is not None:
        _discard_form(page, next(o for o in observations if o.id == chosen))
    download_csv(
        "Descargar estos precios (CSV)",
        f"precios_variante_{variant.id}",
        [
            {
                "marca": variant.product.brand,
                "producto": variant.product.name,
                "talla": variant.size,
                "sku": variant.sku or "",
                "fecha": iso_local(o.observed_at, page.settings.timezone),
                "tipo": label(o.observation_type),
                "precio": decimal_amount(o.price_minor, o.currency),
                "moneda": o.currency,
                "condicion": label(o.condition),
                "region": o.region or "",
                "fuente": o.source.name,
                "origen": label(o.source.source_type),
                "verificado": "Sí" if o.is_verified else "No",
                "referencia": o.source_reference or "",
                "descartado_por": o.discard_reason or "",
            }
            for o in observations
        ],
    )


def _discard_form(page: Page, observation: MarketObservation) -> None:
    session, discarded = page.session, observation.discard_reason is not None
    price = money(observation.price_minor, observation.currency)
    with st.container(border=True), st.form(f"discard_{observation.id}", border=False):
        st.markdown(
            f"**{price}, {label(observation.observation_type).lower()} del "
            f"{local_time(observation.observed_at, page.settings.timezone)}**"
        )
        if discarded:
            st.text(f"Descartado: {observation.discard_reason}")
            st.caption("Al recuperarlo vuelve a contar en las estimaciones.")
            reason, button = None, "Recuperar este precio"
        else:
            st.caption(
                "Dejará de contar en las estimaciones. No se borra: seguirá en esta lista y podrás "
                "recuperarlo."
            )
            reason = st.text_input(
                "Motivo", max_chars=MAX_REASON, key=f"discard_reason_{observation.id}"
            )
            button = "Descartar este precio"
        if st.form_submit_button(button):

            def save() -> str:
                discard_observation(session, observation.id, reason)
                changed = opportunities.recalculate_variant(
                    session, observation.variant_id, page.settings.analysis
                )
                done = "recuperado" if discarded else "descartado"
                return f"Precio de {price} {done}. Oportunidades que cambian: {changed}."

            submit(session, save)


def _price_chart(page: Page, observations: list[MarketObservation], currency: str) -> None:
    points = [
        {
            "Fecha": o.observed_at.astimezone(page.settings.timezone).isoformat(),
            "Precio": float(decimal_amount(o.price_minor, o.currency)),
            "Tipo": SERIES_BY_TYPE[o.observation_type],
            "Condición": label(o.condition),
            "Región": o.region or "Desconocida",
            "Fuente": o.source.name,
        }
        for o in observations
    ]
    chart = (
        alt.Chart(alt.Data(values=points))
        .mark_point(filled=True, size=90, opacity=0.9)
        .encode(
            x=alt.X(
                "Fecha:T", title=None, axis=alt.Axis(format="%d/%m/%y", grid=False, labelBound=True)
            ),
            y=alt.Y("Precio:Q", title=f"Precio ({currency})", scale=alt.Scale(zero=False)),
            color=alt.Color(
                "Tipo:N",
                scale=alt.Scale(domain=SERIES, range=SERIES_COLORS),
                legend=alt.Legend(orient="top", title=None, columns=2),
            ),
            shape=alt.Shape(
                "Tipo:N", scale=alt.Scale(domain=SERIES, range=["circle", "triangle-up", "square"])
            ),
            tooltip=[
                alt.Tooltip("Fecha:T", format="%d/%m/%Y"),
                alt.Tooltip("Precio:Q", title=f"Precio ({currency})", format=".2f"),
                "Tipo:N",
                "Condición:N",
                "Región:N",
                "Fuente:N",
            ],
        )
        .properties(height=280)
    )
    show_chart(chart)


def _data_entry(page: Page, product: Product | None, variant: Variant | None) -> None:
    session = page.session
    with form_expander("Añadir un producto", "product_expander"), st.form("product_form"):
        brand = st.text_input("Marca", key="product_brand")
        name = st.text_input("Nombre", key="product_name")
        read_size = _size_fields("product")
        sku = st.text_input("SKU (opcional)", key="product_sku", help=SKU_HELP)
        category = st.selectbox(
            "Categoría", [None, *Category], format_func=label, key="product_category"
        )
        if st.form_submit_button("Guardar producto"):

            def save_product() -> str:
                size = read_size()
                if sku.strip() and not size:
                    raise ValueError("El SKU se guarda con la talla: escribe también la talla")
                new = products.create_product(session, brand=brand, name=name, category=category)
                saved = f"Producto guardado: {new.brand} {new.name}"
                if size:
                    products.create_variant(session, new.id, size=size, sku=sku)
                st.session_state["created_product"] = new.id
                if size:
                    return f"{saved}, talla {size}. Ahora anota a cuánto se ha vendido."
                return f"{saved}. Ahora añade su primera talla."

            submit(session, save_product)
    _products_form(session)
    if product:
        _variant_form(session, product, simple=page.simple)
    if variant:
        _observation_form(session, page.settings, variant, simple=page.simple)
        _paste_form(session, page.settings, variant, simple=page.simple)
    if product:
        _edit_product(session, product)
    if variant:
        _edit_variant(session, variant, simple=page.simple)
    if not page.simple:
        _csv_import(session, page.settings)
    # En Sencillo, los ficticios son para probar antes de empezar, no para mezclarlos con lo tuyo.
    _connector_data(session, page.settings, product, demo=not page.simple or product is None)


def _size_fields(form: str) -> Callable[[], str]:
    """Los campos de la talla, y cómo leerla al guardar. Vacía si no se ha escrito."""
    left, right = st.columns(2)
    size = left.text_input("Talla", key=f"{form}_size", placeholder="42")
    system = right.selectbox(
        "Numeración",
        list(SIZE_SYSTEMS),
        format_func=SIZE_SYSTEMS.get,
        key=f"{form}_system",
        help="Solo cuenta si la talla es un número. También puedes escribir XL, ONE SIZE o US 9 M.",
    )
    return lambda: size_in_system(size, system) if size.strip() else ""


def _products_form(session: Session) -> None:
    with form_expander("Añadir varios productos de una lista", "products_expander"):
        st.caption(
            "Un producto por línea: marca; nombre; SKU; tallas. También puedes copiar esas cuatro "
            "columnas de una hoja de cálculo. El SKU se puede dejar vacío. Si el producto ya está "
            "guardado, basta con su SKU y las tallas. De 40 a 45 se escribe 40-45."
        )
        text = st.text_area(
            "Productos y tallas",
            key=f"products_text_{st.session_state.get(PASTED, 0)}",
            height=160,
            placeholder="Nike; Dunk Low; DD1391-100; 40-42 42.5\nadidas; Samba OG; B75806; 41 42",
        )
        left, right = st.columns(2)
        system = left.selectbox(
            "Numeración",
            list(SIZE_SYSTEMS),
            format_func=SIZE_SYSTEMS.get,
            key="products_system",
            help="La de las tallas que son solo un número.",
        )
        category = right.selectbox(
            "Categoría de los nuevos", [None, *Category], format_func=label, key="products_category"
        )
        st.button("Revisar la lista", key="review_products")
        if not text.strip():
            return
        found = read_products(session, text, system=system)
        if found.errors:
            st.error("  \n".join(found.errors[:MAX_PREVIEW]))
            return
        _products_preview(found.planned)
        if not found.new:
            st.info("Todo lo de la lista ya está guardado.")
            return
        if st.button(f"Guardar tallas nuevas: {len(found.new)}", key="save_products"):

            def save() -> str:
                created, sizes = add_products(session, text, system=system, category=category)
                st.session_state[PASTED] = st.session_state.get(PASTED, 0) + 1
                return f"Lista guardada. Productos nuevos: {created}. Tallas nuevas: {sizes}."

            submit(session, save)


def _products_preview(planned: Iterable[PlannedVariant]) -> None:
    lines: dict[str, dict[bool, list[str]]] = {}
    for item in planned:
        title = " · ".join(filter(None, (f"{item.brand} {item.name}", item.sku)))
        lines.setdefault(title, {False: [], True: []})[item.exists].append(item.size)
    for title, sizes in list(lines.items())[:MAX_PREVIEW]:
        parts = [f"nuevas {', '.join(sizes[False])}"] if sizes[False] else []
        parts += [f"ya estaban {', '.join(sizes[True])}"] if sizes[True] else []
        st.text(f"{title}: {'; '.join(parts)}")
    if len(lines) > MAX_PREVIEW:
        st.caption(f"… y {len(lines) - MAX_PREVIEW} productos más.")


def _variant_form(session: Session, product: Product, *, simple: bool) -> None:
    title = f"{product.brand} {product.name}"
    noun = "talla" if simple else "variante"
    with form_expander(f"Añadir una {noun}", "variant_expander"), st.form("variant"):
        st.text(f"Se añade a: {title}")
        read_size = _size_fields("variant")
        sku = st.text_input("SKU (opcional)", key="variant_sku", help=SKU_HELP)
        color = st.text_input("Color (opcional)", key="variant_color")
        if st.form_submit_button(f"Guardar {noun}"):

            def save_variant() -> str:
                new = products.create_variant(
                    session, product.id, size=read_size(), sku=sku, colorway=color
                )
                st.session_state["created_variant"] = new.id
                return f"{noun.capitalize()} guardada en {title}: {_variant_text(new)}."

            submit(session, save_variant)


def _edit_product(session: Session, product: Product) -> None:
    key = f"edit_product_{product.id}"
    with form_expander("Corregir este producto", "edit_product_expander"), st.form(key):
        st.caption("El cambio se ve también en sus compras, ventas y oportunidades.")
        brand = st.text_input("Marca", product.brand, key=f"{key}_brand")
        name = st.text_input("Nombre", product.name, key=f"{key}_name")
        categories = [None, *Category]
        category = st.selectbox(
            "Categoría",
            categories,
            index=categories.index(product.category) if product.category else 0,
            format_func=label,
            key=f"{key}_category",
        )
        description = st.text_area("Descripción", product.description or "", key=f"{key}_text")
        if st.form_submit_button("Guardar cambios del producto"):

            def save() -> str:
                changes = {
                    "brand": brand,
                    "name": name,
                    "category": category,
                    "description": description.strip() or None,
                }
                changed = products.update_product(session, product.id, changes)
                return f"Producto corregido: {changed.brand} {changed.name}."

            submit(session, save)


def _edit_variant(session: Session, variant: Variant, *, simple: bool) -> None:
    key = f"edit_variant_{variant.id}"
    noun = "talla" if simple else "variante"
    with form_expander(f"Corregir esta {noun}", "edit_variant_expander"), st.form(key):
        st.text(f"Se corrige: {products.variant_label(variant)}")
        st.caption(
            "Para una errata. Sus precios y operaciones se conservan: si es otra talla distinta, "
            f"añade una {noun} nueva."
        )
        fields = {
            "size": ("Talla con su sistema (p. ej. EU 42)", variant.size),
            "sku": ("SKU", variant.sku),
            "colorway": ("Color", variant.colorway),
            "region": ("Región (vacía si no se conoce)", variant.region),
        }
        changes = {
            name: st.text_input(title, value or "", key=f"{key}_{name}")
            for name, (title, value) in fields.items()
        }
        if st.form_submit_button(f"Guardar cambios de la {noun}"):

            def save() -> str:
                changed = products.update_variant(session, variant.id, changes)
                return f"{noun.capitalize()} corregida: {products.variant_label(changed)}."

            submit(session, save)


def _csv_import(session: Session, settings: Settings) -> None:
    with form_expander("Importar un CSV", "csv_expander"):
        st.caption(
            "Sirve para muchos precios a la vez, de cualquier producto. Primero verás qué filas "
            "son válidas. Lo ya guardado no se borra ni se cambia. Las fechas, como 31/12/2026 o "
            "31/12/2026 18:30."
        )
        template = io.StringIO()
        csv.writer(template, delimiter=";").writerow((*EXPECTED_COLUMNS, *OPTIONAL_COLUMNS))
        st.download_button(
            "Descargar plantilla vacía",
            template.getvalue().encode("utf-8-sig"),
            "plantilla_observaciones.csv",
            "text/csv",
            icon=":material/download:",
            on_click="ignore",
        )
        # Tras importar cambia la clave, y con ella se vacía el selector de archivos.
        attempt = st.session_state.get("csv_imports", 0)
        uploaded = st.file_uploader(
            "Importar observaciones desde CSV", type="csv", key=f"csv_{attempt}"
        )
        if uploaded is None:
            return
        try:
            text = decode_csv(uploaded.getvalue())
            connector = ManualCsvConnector(text, timezone=settings.timezone)
            parsed = connector.fetch(FetchScope())
        except (ConnectorError, ValueError) as exc:
            st.error(f"No se puede importar el archivo. {exc}")
            return
        try:
            preview = _preview_import(session, parsed)
        except SQLAlchemyError:
            logger.exception("No se pudo previsualizar el CSV")
            st.error(PERSISTENCE_MESSAGE)
            return
        _show_preview(parsed, preview, settings.timezone)
        if preview.imported and st.button(
            f"Importar filas válidas ({preview.imported})", key="import_csv", type="primary"
        ):

            def import_csv() -> str:
                report = import_observations(session, parsed)
                st.session_state["csv_imports"] = attempt + 1
                result = f"Guardadas: {report.imported}. Rechazadas: {len(report.rejected)}."
                return f"CSV importado. {result}\n{report.summary()}".replace("\n", "  \n")

            submit(session, import_csv)


def _preview_import(session: Session, parsed: FetchResult) -> ImportReport:
    """Hace la importación de verdad y la deshace: así avisa también de los duplicados."""
    try:
        return import_observations(session, parsed)
    finally:
        session.rollback()


def _show_preview(parsed: FetchResult, preview: ImportReport, timezone: ZoneInfo) -> None:
    st.markdown("**Previsualización. Todavía no se ha guardado nada.**")
    row = st.container(horizontal=True, gap="medium")
    row.metric("Filas válidas", preview.imported, width="content")
    row.metric("Filas rechazadas", len(preview.rejected), width="content")
    rejected = {error.row_number for error in preview.rejected}
    if preview.imported:
        created = {
            "Productos nuevos": preview.created_products,
            "Variantes nuevas": preview.created_variants,
            "Fuentes nuevas": ", ".join(preview.created_sources),
        }
        if new := " · ".join(f"{name}: {value}" for name, value in created.items() if value):
            st.text(new)
        st.dataframe(
            [
                {
                    "Fila": number,
                    "Producto": f"{o.brand} {o.product_name}",
                    "Talla": o.size,
                    "Fecha": local_time(o.observed_at, timezone),
                    "Tipo": label(o.observation_type),
                    "Precio": money(o.price_minor, o.currency),
                    "Fuente": o.source,
                }
                for number, o in parsed.rows
                if number not in rejected
            ],
            hide_index=True,
        )
    if rejected:
        st.warning("Las filas rechazadas no se guardarán. Corrígelas y vuelve a subir el archivo.")
        st.dataframe(
            [
                {"Fila": error.row_number, "Motivo": "; ".join(error.reasons)}
                for error in sorted(preview.rejected, key=lambda e: e.row_number)
            ],
            hide_index=True,
        )
    elif not preview.imported:
        st.info("El archivo no tiene filas con datos.")


def _connector_data(
    session: Session, settings: Settings, product: Product | None, *, demo: bool
) -> None:
    for key, connector in build_connectors(settings).items():
        info = connector.info
        if info.source_type == SourceType.DEMO and not demo:
            continue
        st.markdown(f"**{info.source_name}**: {info.permission_note}.")
        if st.button("Cargar datos de esta fuente", key=f"run_{key}"):

            def run(connector=connector, key=key) -> str:
                minutes = settings.connector_intervals_minutes.get(key)
                interval = timedelta(minutes=minutes) if minutes else None
                return connectors.run_connector(
                    session,
                    connector,
                    interval=interval,
                    product_id=product.id if product else None,
                ).message

            submit(session, run)


def _observation_form(
    session: Session, settings: Settings, variant: Variant, *, simple: bool
) -> None:
    title = products.variant_label(variant)
    with form_expander("Añadir un precio a mano", "price_expander"), st.form("observation"):
        st.text(f"Se guarda en: {title}")
        st.caption("Un anuncio es un precio pedido. Usa «Venta completada» solo si se vendió.")
        left, right = st.columns(2)
        source = left.text_input("Fuente", key="obs_source", placeholder=SOURCE_EXAMPLE)
        kinds = SIMPLE_KINDS if simple else list(ObservationType)
        kind = left.selectbox("Tipo", kinds, format_func=label, key="obs_type")
        price = left.text_input("Precio", key="obs_price")
        currency = left.selectbox("Moneda", list(CURRENCY_EXPONENTS), key="obs_currency")
        condition = right.selectbox(
            "Condición",
            [Condition.NEW, Condition.USED, Condition.UNKNOWN],
            format_func=label,
            key="obs_condition",
        )
        now = datetime.now(settings.timezone)
        day = right.date_input("Fecha", now.date(), key="obs_day")
        hour, region, reference = time(0), "", ""
        if not simple:
            hour = right.time_input(f"Hora ({settings.app_timezone})", time(0), key="obs_hour")
            region = right.text_input("Región (vacía si no se conoce)", key="obs_region")
            reference = st.text_input("Enlace o referencia", key="obs_reference")
        if st.form_submit_button("Guardar precio"):

            def save_observation() -> str:
                saved = add_manual_observation(
                    session,
                    variant_id=variant.id,
                    source=source,
                    observed_at=local_to_utc(day, hour, settings.timezone),
                    price_minor=amount(price, "Precio", currency),
                    currency=currency,
                    observation_type=kind,
                    condition=condition,
                    region=region,
                    source_reference=reference,
                )
                price_text = money(saved.price_minor, saved.currency)
                return f"Precio guardado en {title}: {price_text}, {label(kind).lower()}."

            submit(session, save_observation)


def _paste_form(session: Session, settings: Settings, variant: Variant, *, simple: bool) -> None:
    title = products.variant_label(variant)
    with form_expander("Pegar varios precios", "paste_expander"), st.form("paste"):
        st.text(f"Se guardan en: {title}")
        st.caption(
            "Uno por línea, en euros, con la fecha delante. La hora es opcional. Los que ya estén "
            "guardados se saltan; si hubo dos ventas iguales el mismo día, pon la hora de cada una."
        )
        text = st.text_area(
            "Fechas y precios",
            # Una por variante: lo pegado para una talla no debe acabar en otra.
            key=f"paste_text_{variant.id}",
            height=180,
            placeholder="31/12/2026 189,50\n30/12/2026 18:30 192",
        )
        left, right = st.columns(2)
        source = left.text_input("Fuente", key="paste_source", placeholder=SOURCE_EXAMPLE)
        kind = left.selectbox(
            "Tipo",
            [ObservationType.COMPLETED_SALE, ObservationType.ACTIVE_LISTING],
            index=None,
            placeholder="Elige uno",
            format_func=label,
            key="paste_type",
        )
        condition = right.selectbox(
            "Condición", [Condition.NEW, Condition.USED], format_func=label, key="paste_condition"
        )
        region = ""
        if not simple:
            region = right.text_input("Región (vacía si no se conoce)", key="paste_region")
        if st.form_submit_button("Guardar precios"):

            def save() -> str:
                if kind is None:
                    raise RuleViolation("Indica si son ventas completadas o anuncios")
                result = add_pasted_prices(
                    session,
                    text,
                    variant_id=variant.id,
                    source=source,
                    observation_type=kind,
                    condition=condition,
                    region=region,
                    timezone=settings.timezone,
                )
                message = f"Precios guardados en {title}: {result.saved}."
                return message + (f" Repetidos: {result.repeated}." if result.repeated else "")

            submit(session, save)
