"""Lanzamientos y fuentes."""

from __future__ import annotations

import streamlit as st

from app.application import drops, products
from app.dashboard.common import Page, form_expander, submit, texts
from app.dashboard.formatting import amount, label, local_time, local_to_utc, money
from app.domain.models import ReleaseStatus, SourceType


def render(page: Page) -> None:
    session, settings = page.session, page.settings
    confirmed_only = st.checkbox("Solo confirmados", key="confirmed_only")
    found = drops.list_drops(session, confirmed_only=confirmed_only)
    if found:
        st.dataframe(
            [
                {
                    "Producto": f"{d.product.brand} {d.product.name}",
                    "Fecha": local_time(d.release_at, settings.timezone),
                    "Estado": label(d.release_status),
                    "Precio oficial": money(d.retail_price_minor, d.currency),
                    "Fuente": d.source.name,
                    "Verificado": local_time(d.last_verified_at, settings.timezone),
                    "Enlace": d.official_url,
                }
                for d in found
            ],
            hide_index=True,
            column_config={"Enlace": st.column_config.LinkColumn()},
        )
    else:
        st.info("No hay lanzamientos.")

    with form_expander("Añadir una fuente", "source_expander"), st.form("source"):
        name = st.text_input("Nombre", key="source_name")
        kind = st.selectbox(
            "Tipo",
            [SourceType.OFFICIAL, SourceType.MARKETPLACE, SourceType.MANUAL_IMPORT],
            format_func=label,
            key="source_type",
        )
        if st.form_submit_button("Guardar fuente"):

            def save_source() -> str:
                drops.create_source(session, name=name, source_type=kind)
                return "Fuente guardada."

            submit(session, save_source)

    catalog = {p.id: p for p in products.list_products(session)}
    sources = {s.id: s for s in drops.list_sources(session)}
    if not catalog or not sources:
        st.info("Para añadir un lanzamiento hacen falta un producto y una fuente.")
        return
    with form_expander("Añadir un lanzamiento", "drop_expander"), st.form("drop"):
        product_id = st.selectbox(
            "Producto",
            list(catalog),
            format_func=texts(catalog, lambda i: f"{catalog[i].brand} {catalog[i].name}"),
            key="drop_product",
        )
        source_id = st.selectbox(
            "Fuente",
            list(sources),
            format_func=texts(sources, lambda i: sources[i].name),
            key="drop_source",
        )
        status = st.selectbox("Estado", list(ReleaseStatus), format_func=label, key="drop_status")
        day = st.date_input("Fecha (vacía si no se conoce)", value=None, key="drop_day")
        hour = st.time_input(f"Hora ({settings.app_timezone})", value=None, key="drop_hour")
        price = st.text_input("Precio oficial en EUR (vacío si no se conoce)", key="drop_price")
        url = st.text_input("Enlace oficial", key="drop_url")
        if st.form_submit_button("Guardar lanzamiento"):

            def save_drop() -> str:
                drops.create_drop(
                    session,
                    product_id=product_id,
                    source_id=source_id,
                    release_status=status,
                    release_at=local_to_utc(day, hour, settings.timezone),
                    retail_price_minor=amount(price, "Precio oficial") if price.strip() else None,
                    official_url=url.strip() or None,
                )
                return "Lanzamiento guardado."

            submit(session, save_drop)
