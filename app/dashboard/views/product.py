"""Ficha de producto, histórico de precios y entrada de datos."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import altair as alt
import streamlit as st
from sqlalchemy.orm import Session

from app.application import connectors, drops, products
from app.application.alerts import is_web_url
from app.application.market_data import (
    add_manual_observation,
    import_observations,
    list_observations,
)
from app.config import Settings
from app.dashboard.common import Page, form_expander, load_variants, submit, texts, variant_select
from app.dashboard.formatting import amount, label, local_time, local_to_utc, money
from app.domain.models import Category, Condition, ObservationType, SourceType
from app.domain.money import CURRENCY_EXPONENTS, Money
from app.infrastructure.connectors.base import FetchScope
from app.infrastructure.connectors.manual_csv import ManualCsvConnector
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.models import MarketObservation, Product, Variant

# Un color fijo por tipo de precio, en claro y en oscuro.
SERIES = ("Venta completada", "Precio pedido", "Precio oficial")
COLORS = {"light": ("#257de0", "#f47230", "#00b894"), "dark": ("#338ced", "#e76624", "#00a888")}
SERIES_BY_TYPE = {
    ObservationType.COMPLETED_SALE.value: SERIES[0],
    ObservationType.ACTIVE_LISTING.value: SERIES[1],
    ObservationType.ASK.value: SERIES[1],
    ObservationType.OFFICIAL_RETAIL.value: SERIES[2],
}


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    catalog = products.list_products(session)
    if catalog:
        _product_sheet(page, catalog)
    else:
        st.info("No hay productos. Añade uno o carga los datos de demostración.")
    st.subheader("Añadir productos y datos")
    _data_entry(session, settings, catalog)


def _product_sheet(page: Page, catalog: list[Product]) -> None:
    by_id = {p.id: p for p in catalog}
    # Al cambiar de página se borra el parámetro: se recuerda aparte el último producto visto.
    wanted = st.query_params.get("producto") or st.session_state.get("last_product", "")
    if "product" not in st.session_state and wanted.isdigit() and int(wanted) in by_id:
        st.session_state["product"] = int(wanted)
    product = by_id[
        st.selectbox(
            "Producto",
            list(by_id),
            format_func=texts(by_id, lambda i: f"{by_id[i].brand} {by_id[i].name}"),
            key="product",
        )
    ]
    st.query_params["producto"] = st.session_state["last_product"] = str(product.id)
    st.subheader(f"{product.brand} {product.name}")
    st.write(f"Categoría: {label(product.category)}")
    if product.description:
        st.write(product.description)
    _variants_table(product.variants)
    _drops_table(page, product)
    if product.variants:
        _market_data(page, product.variants)


def _variants_table(variants: list[Variant]) -> None:
    st.markdown("**Variantes**")
    if not variants:
        st.write("Sin variantes.")
        return
    st.dataframe(
        [
            {
                "Talla": v.size,
                "SKU": v.sku or "—",
                "Color": v.colorway or "Desconocido",
                "Región": v.region or "Desconocida",
            }
            for v in variants
        ],
        hide_index=True,
    )


def _drops_table(page: Page, product: Product) -> None:
    st.markdown("**Lanzamientos**")
    found = [d for d in drops.list_drops(page.session) if d.product_id == product.id]
    if not found:
        st.write("Sin lanzamientos.")
        return
    st.dataframe(
        [
            {
                "Fecha": local_time(d.release_at, page.settings.timezone),
                "Estado": label(d.release_status),
                "Precio oficial": money(d.retail_price_minor, d.currency),
                "Fuente": d.source.name,
                "Tienda oficial": d.official_url,
            }
            for d in found
        ],
        hide_index=True,
        column_config={"Tienda oficial": st.column_config.LinkColumn()},
    )


def _market_data(page: Page, variants: list[Variant]) -> None:
    by_id = {v.id: v for v in variants}
    variant_id = st.selectbox(
        "Talla",
        list(by_id),
        format_func=texts(by_id, lambda i: " · ".join(filter(None, (by_id[i].size, by_id[i].sku)))),
        key=f"sheet_variant_{variants[0].product_id}",
    )
    observations = list_observations(page.session, variant_id)
    st.markdown("**Histórico de precios**")
    if not observations:
        st.write("Sin observaciones de esta variante.")
        return
    if any(o.source.source_type == SourceType.DEMO.value for o in observations):
        st.warning("Incluye DATOS FICTICIOS de demostración.")
    currencies = sorted({o.currency for o in observations})
    currency = currencies[0]
    if len(currencies) > 1:
        currency = st.selectbox("Moneda", currencies, key=f"sheet_currency_{variant_id}")
    _price_chart(page, [o for o in observations if o.currency == currency], currency)
    st.markdown("**Observaciones**")
    st.dataframe(
        [
            {
                "Fecha": local_time(o.observed_at, page.settings.timezone),
                "Tipo": label(o.observation_type),
                "Precio": money(o.price_minor, o.currency),
                "Condición": label(o.condition),
                "Región": o.region or "Desconocida",
                "Fuente": o.source.name,
                "Enlace original": o.source_reference if is_web_url(o.source_reference) else None,
                "Referencia": o.source_reference or "—",
            }
            for o in observations
        ],
        hide_index=True,
        column_config={"Enlace original": st.column_config.LinkColumn()},
    )


def _price_chart(page: Page, observations: list[MarketObservation], currency: str) -> None:
    points = [
        {
            "Fecha": o.observed_at.astimezone(page.settings.timezone).isoformat(),
            "Precio": float(Money(o.price_minor, o.currency).to_decimal()),
            "Tipo": SERIES_BY_TYPE[o.observation_type],
            "Fuente": o.source.name,
        }
        for o in observations
        if o.observation_type in SERIES_BY_TYPE
    ]
    if not points:
        return
    theme = "dark" if st.context.theme.type == "dark" else "light"
    chart = (
        alt.Chart(alt.Data(values=points))
        .mark_point(filled=True, size=90, opacity=0.9)
        .encode(
            x=alt.X("Fecha:T", title=None, axis=alt.Axis(format="%d/%m/%y", grid=False)),
            y=alt.Y("Precio:Q", title=f"Precio ({currency})", scale=alt.Scale(zero=False)),
            color=alt.Color(
                "Tipo:N",
                scale=alt.Scale(domain=SERIES, range=COLORS[theme]),
                legend=alt.Legend(orient="top", title=None),
            ),
            shape=alt.Shape(
                "Tipo:N", scale=alt.Scale(domain=SERIES, range=["circle", "triangle-up", "square"])
            ),
            tooltip=[
                alt.Tooltip("Fecha:T", format="%d/%m/%Y"),
                alt.Tooltip("Precio:Q", format=".2f"),
                "Tipo:N",
                "Fuente:N",
            ],
        )
        .properties(height=280)
    )
    st.altair_chart(chart)
    st.caption("Solo «Venta completada» es un precio al que se vendió. Un precio pedido no lo es.")


def _data_entry(session: Session, settings: Settings, catalog: list[Product]) -> None:
    with form_expander("Añadir un producto", "product_expander"), st.form("product_form"):
        brand = st.text_input("Marca", key="product_brand")
        name = st.text_input("Nombre", key="product_name")
        category = st.selectbox(
            "Categoría", [None, *Category], format_func=label, key="product_category"
        )
        if st.form_submit_button("Guardar producto"):

            def save_product() -> str:
                products.create_product(session, brand=brand, name=name, category=category)
                return "Producto guardado."

            submit(session, save_product)
    if catalog:
        by_id = {p.id: p for p in catalog}
        with st.expander("Añadir una variante"), st.form("variant"):
            product_id = st.selectbox(
                "Producto",
                list(by_id),
                format_func=texts(by_id, lambda i: f"{by_id[i].brand} {by_id[i].name}"),
                key="variant_product",
            )
            size = st.text_input("Talla con su sistema (p. ej. EU 42)", key="variant_size")
            sku = st.text_input("SKU", key="variant_sku")
            color = st.text_input("Color", key="variant_color")
            if st.form_submit_button("Guardar variante"):

                def save_variant() -> str:
                    products.create_variant(session, product_id, size=size, sku=sku, colorway=color)
                    return "Variante guardada."

                submit(session, save_variant)

    st.markdown("**Datos de mercado**")
    _observation_form(session, settings)
    uploaded = st.file_uploader("Importar observaciones desde CSV", type="csv", key="csv")
    if uploaded is not None and st.button("Importar", key="import_csv"):

        def import_csv() -> str:
            connector = ManualCsvConnector(uploaded.getvalue().decode("utf-8"))
            return import_observations(session, connector.fetch(FetchScope())).summary()

        submit(session, import_csv)
    for key, connector in build_connectors().items():
        info = connector.info
        st.markdown(f"**{info.source_name}**: {info.permission_note}.")
        if st.button("Cargar datos de esta fuente", key=f"run_{key}"):

            def run(connector=connector, key=key) -> str:
                minutes = settings.connector_intervals_minutes.get(key)
                interval = timedelta(minutes=minutes) if minutes else None
                return connectors.run_connector(session, connector, interval=interval).message

            submit(session, run)


def _observation_form(session: Session, settings: Settings) -> None:
    variants = load_variants(session)
    if not variants:
        return
    with st.expander("Añadir un precio a mano"), st.form("observation"):
        st.caption("Un anuncio es un precio pedido. Usa «Venta completada» solo si se vendió.")
        variant_id = variant_select(variants, "obs_variant")
        left, right = st.columns(2)
        source = left.text_input("Fuente", key="obs_source")
        kind = left.selectbox("Tipo", list(ObservationType), format_func=label, key="obs_type")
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
        hour = right.time_input(f"Hora ({settings.app_timezone})", time(0), key="obs_hour")
        region = right.text_input("Región (vacía si no se conoce)", key="obs_region")
        reference = st.text_input("Enlace o referencia", key="obs_reference")
        if st.form_submit_button("Guardar precio"):

            def save_observation() -> str:
                add_manual_observation(
                    session,
                    variant_id=variant_id,
                    source=source,
                    observed_at=local_to_utc(day, hour, settings.timezone),
                    price_minor=amount(price, "Precio", currency),
                    currency=currency,
                    observation_type=kind,
                    condition=condition,
                    region=region,
                    source_reference=reference,
                )
                return "Precio guardado."

            submit(session, save_observation)
