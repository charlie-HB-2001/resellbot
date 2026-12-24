"""Piezas visuales que comparten varias páginas."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime

import altair as alt
import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from app.dashboard.common import Page

# Venta, precio pedido y precio oficial. Se distinguen también sin ver bien los colores.
SERIES_COLORS = {
    "light": ("#257de0", "#f47230", "#00b894"),
    "dark": ("#338ced", "#e76624", "#00a888"),
}
# Un texto que empieza así se ejecutaría como fórmula al abrir el CSV en una hoja de cálculo.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def chart_theme() -> str:
    return "dark" if st.context.theme.type == "dark" else "light"


def show_chart(chart: alt.TopLevelMixin) -> None:
    """Gráfico con los números como en el resto del panel: coma decimal y punto de miles."""
    numbers = alt.NumberLocale(decimal=",", thousands=".", grouping=[3], currency=["", " €"])
    st.altair_chart(chart.configure(locale=alt.Locale(number=numbers)))


def data_badge(is_demo: bool, row: DeltaGenerator | None = None) -> None:
    place = st if row is None else row
    if is_demo:
        place.badge("DATOS FICTICIOS", icon=":material/science:", color="yellow")
    else:
        place.badge("Datos reales", icon=":material/database:", color="blue")


def state_column(name: str, colors: Mapping[str, str]) -> object:
    """Columna de estados como etiquetas. El color acompaña al texto, nunca lo sustituye."""
    return st.column_config.MultiselectColumn(
        name, options=list(colors), color=list(colors.values())
    )


# --- Navegación -------------------------------------------------------------------------


def page_link(page: Page, title: str) -> None:
    st.page_link(page.pages[title], label=f"Abrir {title}", icon=":material/arrow_forward:")


def empty_state(page: Page, text: str, title: str) -> None:
    """Qué falta para que haya algo que ver, y el enlace a la página donde se añade."""
    st.info(text)
    page_link(page, title)


def product_button(
    page: Page, product_id: int, key: str, row: DeltaGenerator | None = None
) -> None:
    place = st if row is None else row
    if place.button("Ver ficha del producto", icon=":material/open_in_full:", key=key):
        st.switch_page(page.pages["Producto"], query_params={"producto": str(product_id)})


# --- Filtros ----------------------------------------------------------------------------


@contextmanager
def filter_panel(
    key: str, no_filters: Mapping[str, object], row: DeltaGenerator | None = None
) -> Iterator[int]:
    """Desplegable de filtros con su botón de limpiar. Devuelve cuántos hay activos.

    ``no_filters`` tiene el valor de cada filtro cuando no filtra.
    """
    active = sum(st.session_state.get(name, empty) != empty for name, empty in no_filters.items())
    # Con la clave fija, el panel de filtros no se cierra al cambiar el número del título.
    with (st if row is None else row).popover(
        f"Filtros ({active})" if active else "Filtros", icon=":material/filter_list:", key=key
    ):
        yield active
        # Dentro del panel: con él cerrado, Streamlit no entera al navegador y el filtro vuelve.
        st.button(
            "Limpiar filtros",
            icon=":material/filter_list_off:",
            key=f"clear_{key}",
            on_click=st.session_state.update,
            args=(no_filters,),
            disabled=not active,
        )


def list_filters[T](
    items: Sequence[T], fields: Sequence[tuple[str, str, str, Callable[[T], str]]]
) -> tuple[list[T], list[str]]:
    """Un filtro por campo ``(clave, título, texto vacío, valor)``: lo que queda y qué se aplicó."""
    found, applied = list(items), []
    for key, title, placeholder, value in fields:
        options = sorted({value(item) for item in items})
        if chosen := st.multiselect(title, options, placeholder=placeholder, key=key):
            found = [item for item in found if value(item) in chosen]
            applied.append(f"{title}: {', '.join(chosen)}")
    return found, applied


def show_active_filters(applied: Sequence[str]) -> None:
    if applied:
        st.text(f"Filtros activos: {' · '.join(applied)}")


# --- Exportación --------------------------------------------------------------------------


def csv_bytes(rows: Sequence[Mapping[str, object]]) -> bytes:
    text = io.StringIO()
    writer = csv.DictWriter(text, list(rows[0]))
    writer.writeheader()
    writer.writerows(
        {
            name: f"'{value}"
            if isinstance(value, str) and value.startswith(FORMULA_STARTS)
            else value
            for name, value in row.items()
        }
        for row in rows
    )
    return text.getvalue().encode("utf-8-sig")  # con marca, para que Excel lea las tildes


def download_csv(label: str, name: str, rows: Sequence[Mapping[str, object]]) -> None:
    """Descarga justo las filas que se ven. No cambia nada en la base de datos."""
    st.download_button(
        label,
        csv_bytes(rows),
        f"{name}_{datetime.now(UTC):%Y-%m-%d}.csv",
        "text/csv",
        icon=":material/download:",
        on_click="ignore",
        key=f"download_{name}",
    )
