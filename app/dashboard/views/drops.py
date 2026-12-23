"""Lanzamientos: una agenda con lo confirmado primero, y el alta de fuentes y lanzamientos."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

import streamlit as st

from app.application import drops, products
from app.application.alerts import is_web_url
from app.dashboard.common import Page, form_expander, submit, texts
from app.dashboard.formatting import amount, label, local_time, local_to_utc, money
from app.domain.models import ReleaseStatus, SourceType
from app.infrastructure.database.models import Drop


class Group(StrEnum):
    """Apartados de la agenda, en el orden en que se muestran."""

    THIS_WEEK = "Esta semana"
    NEXT_DAYS = "Próximos 30 días"
    LATER = "Más adelante"
    UNCONFIRMED = "Sin fecha confirmada"
    PAST = "Pasados, lanzados y cancelados"


NOTES = {
    Group.THIS_WEEK: "Confirmados hasta el domingo.",
    Group.NEXT_DAYS: "Confirmados después de esta semana.",
    Group.LATER: "Confirmados para dentro de más de 30 días.",
    Group.UNCONFIRMED: "Rumores, fechas esperadas y lanzamientos sin fecha conocida.",
}
# El icono y el color acompañan al texto del estado, nunca lo sustituyen.
BADGES = {
    ReleaseStatus.RUMOR: (":material/help:", "orange"),
    ReleaseStatus.EXPECTED: (":material/schedule:", "blue"),
    ReleaseStatus.CONFIRMED: (":material/event_available:", "green"),
    ReleaseStatus.RELEASED: (":material/check:", "gray"),
    ReleaseStatus.CANCELLED: (":material/block:", "gray"),
}
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MAX_CARDS = 20  # por apartado
# Valor de cada filtro cuando no filtra.
NO_FILTERS = {"d_brand": [], "d_product": [], "d_status": [], "d_range": ()}


def render(page: Page) -> None:
    everything = drops.list_drops(page.session)
    if everything:
        _agenda(page, everything)
    else:
        st.info("No hay lanzamientos. Añade aquí los que conozcas, con su fuente.")
    _forms(page)


def group_of(drop: Drop, today: date, timezone: ZoneInfo) -> Group:
    """Solo lo confirmado y con fecha entra en los apartados por fecha.

    Se compara el día, no la hora: lo que sale hoy sigue en la agenda hasta medianoche.
    """
    if drop.release_status in (ReleaseStatus.RELEASED, ReleaseStatus.CANCELLED):
        return Group.PAST
    day = _local_day(drop, timezone)
    if day is not None and day < today:
        return Group.PAST
    if day is None or drop.release_status != ReleaseStatus.CONFIRMED:
        return Group.UNCONFIRMED
    if day <= today + timedelta(days=6 - today.weekday()):
        return Group.THIS_WEEK
    return Group.NEXT_DAYS if day <= today + timedelta(days=30) else Group.LATER


def _local_day(drop: Drop, timezone: ZoneInfo) -> date | None:
    return None if drop.release_at is None else drop.release_at.astimezone(timezone).date()


# --- Agenda -------------------------------------------------------------------


def _agenda(page: Page, everything: list[Drop]) -> None:
    timezone = page.settings.timezone
    today = datetime.now(UTC).astimezone(timezone).date()
    found = _filtered(everything, timezone)
    st.caption(
        f"Se muestran {len(found)} de {len(everything)}. Horas en {page.settings.app_timezone}."
    )
    if not found:
        st.info("Ningún lanzamiento cumple los filtros.")
        return
    groups: dict[Group, list[Drop]] = {group: [] for group in Group}
    for drop in found:
        groups[group_of(drop, today, timezone)].append(drop)
    past = groups.pop(Group.PAST)
    for group, members in groups.items():
        if not members and group is Group.LATER:
            continue
        st.subheader(f"{group.value} ({len(members)})")
        st.caption(NOTES[group])
        if not members:
            st.text("Ninguno.")
        for drop in members[:MAX_CARDS]:
            _card(page, drop, today)
        if len(members) > MAX_CARDS:
            st.caption(f"Se muestran los {MAX_CARDS} primeros. Usa los filtros para ver el resto.")
    if past:
        with st.expander(f"{Group.PAST.value} ({len(past)})", key="past_drops"):
            _past_table(page, past)


def _filtered(everything: list[Drop], timezone: ZoneInfo) -> list[Drop]:
    catalog = {d.product_id: f"{d.product.brand} {d.product.name}" for d in everything}
    active = sum(st.session_state.get(key, empty) != empty for key, empty in NO_FILTERS.items())
    row = st.container(horizontal=True)
    # Con la clave fija, el panel de filtros no se cierra al cambiar el número del título.
    with row.popover(
        f"Filtros ({active})" if active else "Filtros",
        icon=":material/filter_list:",
        key="drop_filters",
    ):
        brands = st.multiselect(
            "Marca",
            sorted({d.product.brand for d in everything}),
            placeholder="Todas",
            key="d_brand",
        )
        chosen = st.multiselect(
            "Producto",
            sorted(catalog, key=catalog.__getitem__),
            format_func=texts(catalog, catalog.__getitem__),
            placeholder="Todos",
            key="d_product",
        )
        statuses = st.multiselect(
            "Estado",
            [s.value for s in ReleaseStatus],
            format_func=label,
            placeholder="Todos",
            key="d_status",
        )
        days = st.date_input(
            "Entre estas fechas",
            value=(),
            format="DD/MM/YYYY",
            key="d_range",
            help="Elige el primer día y el último. Deja fuera los que no tienen fecha conocida.",
        )
        # Dentro del panel: con él cerrado, Streamlit no entera al navegador y el filtro vuelve.
        st.button(
            "Limpiar filtros",
            icon=":material/filter_list_off:",
            key="clear_drop_filters",
            on_click=st.session_state.update,
            args=(NO_FILTERS,),
            disabled=not active,
        )
    lists = (
        ("Marca", brands),
        ("Producto", [catalog[i] for i in chosen]),
        ("Estado", [label(s) for s in statuses]),
        # Con un solo día elegido, el rango está a medias: cuenta desde ese día.
        ("Fechas", [" a ".join(f"{day:%d/%m/%Y}" for day in days)] if days else []),
    )
    if active:
        texts_shown = [f"{name}: {', '.join(values)}" for name, values in lists if values]
        st.text(f"Filtros activos: {' · '.join(texts_shown)}")

    def matches(drop: Drop) -> bool:
        day = _local_day(drop, timezone)
        return (
            (not brands or drop.product.brand in brands)
            and (not chosen or drop.product_id in chosen)
            and (not statuses or drop.release_status in statuses)
            and (not days or (day is not None and days[0] <= day <= (*days, date.max)[1]))
        )

    return [d for d in everything if matches(d)]


def _card(page: Page, drop: Drop, today: date) -> None:
    status = ReleaseStatus(drop.release_status)
    icon, color = BADGES[status]
    with st.container(border=True):
        when, what, links = st.columns([3, 5, 3])
        with when:
            st.markdown(f"**{_when(drop, page.settings.timezone)}**")
            if day := _local_day(drop, page.settings.timezone):
                st.caption(
                    _countdown(day, today)
                    if status is ReleaseStatus.CONFIRMED
                    else "Fecha sin confirmar"
                )
            st.badge(label(status), icon=icon, color=color)
        with what:
            st.markdown(f"**{_plain(f'{drop.product.brand} {drop.product.name}')}**")
            st.text(f"Precio oficial: {money(drop.retail_price_minor, drop.currency)}")
            st.text(
                f"Fuente: {_source(drop)}\n"
                f"Última verificación: {local_time(drop.last_verified_at, page.settings.timezone)}"
            )
            if drop.notes:
                st.text(drop.notes)
        with links:
            if st.button("Abrir ficha", icon=":material/open_in_full:", key=f"sheet_{drop.id}"):
                st.switch_page(
                    page.pages["Producto"], query_params={"producto": str(drop.product_id)}
                )
            if is_web_url(drop.official_url):
                st.link_button("Tienda oficial", drop.official_url, icon=":material/open_in_new:")
            elif drop.official_url:
                st.caption("El enlace guardado no es una dirección web válida.")


def _when(drop: Drop, timezone: ZoneInfo) -> str:
    if drop.release_at is None:
        return "Fecha desconocida"
    weekday = WEEKDAYS[drop.release_at.astimezone(timezone).weekday()]
    return f"{weekday.capitalize()}, {local_time(drop.release_at, timezone)}"


def _countdown(day: date, today: date) -> str:
    days = (day - today).days
    return {0: "Hoy", 1: "Mañana"}.get(days, f"Dentro de {days} días")


def _source(drop: Drop) -> str:
    demo = drop.source.source_type == SourceType.DEMO
    return f"{drop.source.name} · {'DATOS FICTICIOS' if demo else label(drop.source.source_type)}"


def _plain(text: str) -> str:
    """El nombre tal como se escribió, sin que Markdown interprete sus símbolos."""
    return re.sub(r"([\\`*_\[\]$:<>#~|])", r"\\\1", text)


def _past_table(page: Page, past: list[Drop]) -> None:
    timezone = page.settings.timezone
    if any(d.release_status not in (ReleaseStatus.RELEASED, ReleaseStatus.CANCELLED) for d in past):
        st.caption("Que haya pasado la fecha no confirma que el producto saliera a la venta.")
    st.dataframe(
        [
            {
                "Producto": f"{d.product.brand} {d.product.name}",
                "Fecha": local_time(d.release_at, timezone),
                "Estado": label(d.release_status),
                "Precio oficial": money(d.retail_price_minor, d.currency),
                "Fuente": _source(d),
                "Última verificación": local_time(d.last_verified_at, timezone),
                "Tienda oficial": d.official_url if is_web_url(d.official_url) else None,
            }
            for d in reversed(past)
        ],
        hide_index=True,
        column_config={"Tienda oficial": st.column_config.LinkColumn()},
    )


# --- Altas --------------------------------------------------------------------


def _forms(page: Page) -> None:
    session, settings = page.session, page.settings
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
        day = st.date_input(
            "Fecha (vacía si no se conoce)", value=None, format="DD/MM/YYYY", key="drop_day"
        )
        hour = st.time_input(
            f"Hora ({settings.app_timezone})",
            value=None,
            key="drop_hour",
            help="Si no la conoces, déjala vacía: se guarda y se muestra como 00:00.",
        )
        price = st.text_input("Precio oficial en EUR (vacío si no se conoce)", key="drop_price")
        url = st.text_input("Enlace oficial", key="drop_url")
        verified = st.checkbox("Acabo de comprobarlo en la fuente", key="drop_verified")
        if st.form_submit_button("Guardar lanzamiento"):

            def save_drop() -> str:
                if hour and not day:
                    raise ValueError("Has puesto una hora sin fecha: indica también el día.")
                drops.create_drop(
                    session,
                    product_id=product_id,
                    source_id=source_id,
                    release_status=status,
                    release_at=local_to_utc(day, hour, settings.timezone),
                    retail_price_minor=amount(price, "Precio oficial") if price.strip() else None,
                    official_url=url.strip() or None,
                    last_verified_at=datetime.now(UTC) if verified else None,
                )
                return "Lanzamiento guardado."

            submit(session, save_drop)
