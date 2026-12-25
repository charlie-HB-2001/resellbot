"""Piezas visuales que comparten varias páginas."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal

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


def mode_tabs(names: Sequence[str], key: str) -> dict[str, DeltaGenerator]:
    """Pestañas que dependen del modo: si la abierta ya no está, se vuelve a la primera."""
    if st.session_state.get(key) not in names:
        st.session_state.pop(key, None)
    return dict(zip(names, st.tabs(names, key=key, on_change="rerun"), strict=True))


# --- Listas con detalle -------------------------------------------------------------------


def open_row(name: str, record_id: int | None) -> None:
    """Marca una fila de ``select_row`` desde fuera de la tabla, o cierra su detalle."""
    st.session_state[f"open_{name}"] = record_id
    st.session_state[f"{name}_version"] = st.session_state.get(f"{name}_version", 0) + 1


def select_row(
    name: str, ids: Sequence[int], rows: Sequence[Mapping[str, object]], **options: object
) -> int | None:
    """Una tabla, y el id de la fila marcada en ella.

    Streamlit recuerda la posición de la fila marcada, no su contenido. Por eso la tabla se
    renueva cuando cambian las filas o su orden, con el mismo registro marcado si sigue en ella.
    También se conserva al cambiar de página.
    """
    opened, default = f"open_{name}", f"{name}_default"
    key = f"{name}_{st.session_state.get(f'{name}_version', 0)}_{'_'.join(map(str, ids))}"
    if key not in st.session_state:
        chosen = st.session_state.get(opened)
        st.session_state[default] = [ids.index(chosen)] if chosen in ids else []
    selection = st.dataframe(
        rows,
        hide_index=True,
        key=key,
        on_select="rerun",
        selection_mode="single-row",
        selection_default={"selection": {"rows": st.session_state[default]}},
        **options,
    )
    marked = selection["selection"]["rows"]
    st.session_state[opened] = ids[marked[0]] if marked else None
    return st.session_state[opened]


# --- Filtros ----------------------------------------------------------------------------

KEPT = "kept_widgets"  # claves de los filtros que sobreviven a un cambio de página


def remember(*keys: str) -> None:
    """Conserva el valor de estos controles aunque se cambie de página."""
    st.session_state.setdefault(KEPT, set()).update(keys)


def restore_remembered() -> None:
    """Streamlit olvida los controles que no se dibujan: hay que renovarlos en cada ejecución."""
    for key in st.session_state.get(KEPT, ()):
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


@contextmanager
def filter_panel(
    key: str, no_filters: Mapping[str, object], row: DeltaGenerator | None = None
) -> Iterator[int]:
    """Desplegable de filtros con su botón de limpiar. Devuelve cuántos hay activos.

    ``no_filters`` tiene el valor de cada filtro cuando no filtra.
    """
    remember(*no_filters)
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
    """Como lo espera Excel en español: punto y coma entre columnas y coma decimal."""
    text = io.StringIO()
    writer = csv.DictWriter(text, list(rows[0]), delimiter=";")
    writer.writeheader()
    writer.writerows({name: _csv_cell(value) for name, value in row.items()} for row in rows)
    return text.getvalue().encode("utf-8-sig")  # con marca, para que Excel lea las tildes


def _csv_cell(value: object) -> object:
    if isinstance(value, Decimal | float):
        return str(value).replace(".", ",")
    if isinstance(value, str) and value.startswith(FORMULA_STARTS):
        return f"'{value}"
    return value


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
