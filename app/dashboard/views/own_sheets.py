"""«Fichas > Tus fichas»: preparar la de un par y copiar el mensaje para publicarla."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, time

import streamlit as st

from app.application.deal_sheets import FEE_BASIS_POINTS, FEE_URL, SHIPPING_MINOR
from app.application.errors import RuleViolation
from app.application.own_sheets import (
    REVIEW_AFTER,
    Record,
    SheetNumbers,
    SheetTexts,
    can_delete,
    can_publish,
    can_publish_result,
    can_review,
    create_sheet,
    default_low_sale,
    delete_sheet,
    is_due,
    is_hit,
    numbers_of,
    outcome,
    publish_result,
    publish_sheet,
    record,
    record_message,
    review_message,
    review_profit,
    review_sheet,
    sheet_message,
)
from app.dashboard.access import settings_locked
from app.dashboard.common import Page, submit
from app.dashboard.components import remember
from app.dashboard.formatting import (
    amount,
    editable_amount,
    local_time,
    local_to_utc,
    money,
    percent_to_basis_points,
)
from app.domain.money import BASE_CURRENCY
from app.domain.scoring import percent
from app.infrastructure.database.models import OwnSheet
from app.infrastructure.telegram.client import build_channel

SAVES = "own_sheet_saves"


def show(page: Page, sheets: Sequence[OwnSheet]) -> None:
    st.caption(
        "Prepara la ficha de un par que hayas visto en una tienda. Al guardarla tienes el mensaje "
        "listo para copiar en tu canal."
    )
    with st.expander("Crear una ficha", expanded=not sheets, key="own_sheet_form"):
        _form(page)
    if not sheets:
        return
    now = datetime.now(UTC)
    totals = record(sheets, now)
    _record(page, sheets, totals, now)
    # Las que esperan una revisión, primero.
    for sheet in sorted(sheets, key=lambda s: not is_due(s, now)):
        with st.container(border=True, key=f"own_sheet_{sheet.id}"):
            _sheet(page, sheet, totals, now)


def _record(page: Page, sheets: Sequence[OwnSheet], totals: Record, now: datetime) -> None:
    st.subheader("Historial", anchor=False)
    row = st.container(horizontal=True, gap="large")
    row.metric(
        "Aciertos",
        f"{totals.hits} de {totals.reviewed}" if totals.reviewed else "Aún ninguno",
        width="content",
    )
    row.metric("Por revisar", totals.due, width="content")
    row.metric("Todavía es pronto", totals.waiting, width="content")
    st.caption(
        f"A los {REVIEW_AFTER.days} días miras a cuánto se vende de verdad. Es un acierto si "
        "habría quedado dinero."
    )
    if totals.reviewed:
        with st.expander("Historial para publicar"):
            st.code(
                record_message(sheets, now, page.settings.timezone), language=None, wrap_lines=True
            )


def _euros(minor: int | None) -> str:
    return "Ni gratis" if minor is None else money(minor, BASE_CURRENCY)


def _key(name: str) -> str:
    """Cambia al guardar, para que el formulario quede vacío."""
    key = f"own_sheet_{name}_{st.session_state.get(SAVES, 0)}"
    remember(key)
    return key


def _form(page: Page) -> None:
    st.markdown("**El par**")
    left, right = st.columns(2)
    model = left.text_input("Modelo", key=_key("model"), max_chars=120)
    sku = right.text_input("Código (opcional)", key=_key("sku"), max_chars=60)
    left, right = st.columns(2)
    shop = left.text_input("Tienda", key=_key("shop"), max_chars=80)
    url = right.text_input("Enlace a la tienda", key=_key("url"), max_chars=1_000)
    sizes = st.text_input(
        "Tallas que compensan",
        key=_key("sizes"),
        max_chars=120,
        placeholder="EU 42, EU 43",
        help="Solo las que se vendan al precio que pones abajo. Si cambia mucho, haz otra ficha.",
    )
    st.markdown("**La cuenta, en euros**")
    left, right = st.columns(2)
    price = left.text_input("Precio en la tienda", key=_key("price"))
    inbound = right.text_input("Envío e impuestos al comprar", "0", key=_key("inbound"))
    left, right = st.columns(2)
    usual = left.text_input(
        "Se vende a",
        key=_key("usual"),
        help="El precio de ventas ya hechas de esa talla, no el que piden los anuncios.",
    )
    low = right.text_input(
        "Si se vende barato, a", key=_key("low"), placeholder="Vacío: un 10 % menos"
    )
    left, middle, right = st.columns(3)
    marketplace = left.text_input("Dónde se vende", "StockX", key=_key("market"), max_chars=60)
    fee = middle.text_input(
        "Comisión (%)",
        editable_amount(FEE_BASIS_POINTS, BASE_CURRENCY),
        key=_key("fee"),
        help=f"12 % es lo que cobra [StockX]({FEE_URL}) a un vendedor nuevo, con un mínimo de 5 €.",
    )
    outbound = right.text_input(
        "Envío al vender",
        editable_amount(SHIPPING_MINOR, BASE_CURRENCY),
        key=_key("outbound"),
        help="Es un supuesto: pon lo que te cueste a ti.",
    )
    st.markdown("**Lo que puede salir mal**")
    risk = st.text_input("Riesgo principal", key=_key("risk"), max_chars=300)
    left, right = st.columns([2, 1])
    exit_plan = left.text_input(
        "Qué hacer si no se vende",
        key=_key("exit"),
        max_chars=300,
        placeholder="Devolverla a la tienda",
    )
    return_by = right.date_input(
        "Devolución hasta (opcional)",
        None,
        min_value=datetime.now(page.settings.timezone).date(),
        format="DD/MM/YYYY",
        key=_key("return"),
    )
    affiliate = st.checkbox(
        "Cobro una comisión si compran desde el enlace",
        key=_key("affiliate"),
        help="El mensaje lo avisará como publicidad.",
    )

    numbers = _numbers(page, price, inbound, usual, low, fee, outbound)
    safe = numbers is not None and _preview(numbers)
    if st.button("Guardar ficha", type="primary", key="save_own_sheet", disabled=not safe):
        texts = SheetTexts(
            model=model,
            sku=sku,
            sizes=sizes,
            shop=shop,
            shop_url=url,
            marketplace=marketplace,
            risk=risk,
            exit_plan=exit_plan,
            is_affiliate=affiliate,
            return_by_at=local_to_utc(return_by, time(23, 59), page.settings.timezone),
        )

        def save() -> str:
            create_sheet(page.session, texts, numbers)
            st.session_state[SAVES] = st.session_state.get(SAVES, 0) + 1
            return "Ficha guardada. El mensaje está listo para copiar."

        submit(page.session, save)


def _numbers(
    page: Page, price: str, inbound: str, usual: str, low: str, fee: str, outbound: str
) -> SheetNumbers | None:
    if not price.strip() or not usual.strip():
        st.info("Escribe el precio en la tienda y a cuánto se vende para ver la cuenta.")
        return None
    try:
        usual_minor = amount(usual, "Se vende a")
        return SheetNumbers(
            shop_minor=amount(price, "Precio en la tienda"),
            inbound_minor=amount(inbound, "Envío e impuestos al comprar"),
            usual_sale_minor=usual_minor,
            low_sale_minor=amount(low, "Si se vende barato")
            if low.strip()
            else default_low_sale(usual_minor),
            fee_basis_points=percent_to_basis_points(fee, "Comisión"),
            outbound_minor=amount(outbound, "Envío al vender"),
            reserve_basis_points=page.settings.analysis.return_reserve_basis_points,
        )
    except ValueError as exc:
        st.error(str(exc))
        return None


def _preview(numbers: SheetNumbers) -> bool:
    """Enseña la cuenta. Devuelve si la ficha se puede guardar."""
    try:
        result = outcome(numbers)
    except (ValueError, RuleViolation) as exc:
        st.error(str(exc))
        return False
    row = st.container(horizontal=True, gap="large")
    row.metric("Te quedaría", _euros(result.profit_minor), width="content")
    row.metric("Si se vende barato", _euros(result.low_profit_minor), width="content")
    row.metric("Paga como máximo", _euros(result.limit_minor), width="content")
    st.caption(
        f"Ya descuenta un {percent(numbers.reserve_basis_points)} de la venta por si te la "
        "devuelven. No incluye impuestos sobre tu beneficio."
    )
    if not result.is_safe:
        st.warning(
            "La tienda pide más de lo máximo que conviene pagar: si se vende barato, se pierde "
            "dinero. No la recomiendes a este precio."
        )
    return result.is_safe


def _sheet(page: Page, sheet: OwnSheet, totals: Record, now: datetime) -> None:
    zone, result = page.settings.timezone, outcome(numbers_of(sheet))
    st.text(sheet.model)
    st.caption(f"Guardada el {local_time(sheet.created_at, zone)}")
    row = st.container(horizontal=True, gap="large")
    row.metric("En tienda", _euros(sheet.shop_minor), width="content")
    row.metric("Te quedaría", _euros(result.profit_minor), width="content")
    row.metric("Si se vende barato", _euros(result.low_profit_minor), width="content")
    row.metric("Paga como máximo", _euros(result.limit_minor), width="content")
    if sheet.reviewed_at is not None:
        _result(page, sheet, totals)
    if can_review(sheet, now):
        _review_form(page, sheet)
    with st.expander("Mensaje para publicar"):
        st.code(sheet_message(sheet, zone), language=None, wrap_lines=True)
        st.caption("El botón de copiar sale arriba a la derecha del texto.")
        if sheet.sent_at is not None:
            st.caption(f"Publicada en tu canal el {local_time(sheet.sent_at, zone)}.")
        elif can_publish(sheet, now):
            _publish_button(page, sheet, "Publicar en el canal", publish_sheet)
    if can_delete(sheet, now):
        with st.popover("Borrar", icon=":material/delete:"):
            st.write("Solo se puede borrar durante las primeras 24 horas.")
            if st.button("Sí, borrarla", key=f"delete_own_sheet_{sheet.id}"):

                def delete() -> str:
                    delete_sheet(page.session, sheet.id)
                    return "Ficha borrada."

                submit(page.session, delete)


def _result(page: Page, sheet: OwnSheet, totals: Record) -> None:
    hit = is_hit(sheet)
    st.badge(
        "Acierto" if hit else "Fallo",
        icon=":material/check:" if hit else ":material/close:",
        color="green" if hit else "red",
    )
    st.text(f"Al revisarla quedarían {_euros(review_profit(sheet))}. {sheet.review_note}")
    with st.expander("Resultado para publicar"):
        st.code(
            review_message(sheet, totals, page.settings.timezone), language=None, wrap_lines=True
        )
        if can_publish_result(sheet):
            _publish_button(page, sheet, "Publicar el resultado", publish_result)


def _review_form(page: Page, sheet: OwnSheet) -> None:
    correcting = sheet.reviewed_at is not None
    with (
        st.expander(
            "Corregir la revisión" if correcting else "Revisar ahora", expanded=not correcting
        ),
        st.form(f"review_{sheet.id}", border=False),
    ):
        st.text(f"Tallas: {sheet.sizes}. Dijiste que se vendía a {_euros(sheet.usual_sale_minor)}.")
        price = st.text_input("Hoy se vende a (EUR)", key=f"review_price_{sheet.id}")
        note = st.text_input(
            "Motivo, en una frase",
            key=f"review_note_{sheet.id}",
            max_chars=300,
            placeholder="Han salido más pares y ha bajado",
        )
        if not st.form_submit_button("Guardar revisión", type="primary"):
            return

    def save() -> str:
        reviewed = review_sheet(page.session, sheet.id, amount(price, "Hoy se vende a"), note)
        return f"Revisión guardada: {'acierto' if is_hit(reviewed) else 'fallo'}."

    submit(page.session, save)


def _publish_button(page: Page, sheet: OwnSheet, label: str, publish: Callable[..., None]) -> None:
    """Publica solo al confirmarlo. En la app publicada no sale: la puede abrir cualquiera."""
    channel = build_channel(page.settings)
    if channel is None or settings_locked(page.settings):
        return
    with st.popover(label, icon=":material/send:"):
        st.text(
            f"Se enviará ahora a {page.settings.telegram_channel_id}. Lo verá todo el canal, y "
            "ResellBot no puede borrarlo después."
        )
        if st.button("Sí, publicar", key=f"{publish.__name__}_{sheet.id}", type="primary"):

            def send() -> str:
                publish(page.session, channel, sheet.id, page.settings.timezone)
                return "Publicado en tu canal."

            submit(page.session, send)
