"""Listas como tarjetas: en el móvil una tabla corta el nombre y esconde la talla."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import streamlit as st

from app.dashboard.components import data_badge, open_row
from app.dashboard.formatting import plain
from app.infrastructure.database.models import Variant

MAX_CARDS = 5


@dataclass(frozen=True, slots=True)
class Card:
    id: int
    title: str
    size: str
    note: str  # color y SKU: lo que distingue a dos iguales
    status: str
    color: str
    facts: tuple[tuple[str, str], ...]
    is_demo: bool = False


def variant_card(
    record_id: int,
    variant: Variant,
    status: tuple[str, str],
    facts: Sequence[tuple[str, str]],
    *,
    is_demo: bool = False,
) -> Card:
    """``status`` es el texto y el color de su etiqueta."""
    return Card(
        id=record_id,
        title=f"{variant.product.brand} {variant.product.name}",
        size=variant.size,
        note=" · ".join(part for part in (variant.colorway, variant.sku) if part),
        status=status[0],
        color=status[1],
        facts=tuple(facts),
        is_demo=is_demo,
    )


def show_cards(
    name: str, cards: Sequence[Card], detail: Callable[[int], None] | None = None
) -> None:
    """Una tarjeta por fila. ``detail`` dibuja la abierta, justo debajo de su tarjeta.

    Comparte con ``select_row`` cuál está abierta: ``open_row`` sirve para las dos.
    """
    if detail is not None and len(cards) > MAX_CARDS:
        cards = _found(name, cards)
    opened = st.session_state.get(f"open_{name}")
    everything = f"{name}_all_cards"
    shown = cards if st.session_state.get(everything) else cards[:MAX_CARDS]
    if opened is not None and detail is not None:  # la abierta se ve aunque esté más abajo
        shown = [*shown, *(c for c in cards[len(shown) :] if c.id == opened)]
    for card in shown:
        with st.container(border=True, key=f"card_{name}_item_{card.id}"):
            _face(card)
            if detail is not None:
                _toggle(name, card, is_open=card.id == opened)
        if detail is not None and card.id == opened:
            with st.container(border=True, key=f"{name}_detail"):
                detail(card.id)
    if hidden := len(cards) - len(shown):
        st.button(
            f"Ver {hidden} más",
            key=f"{name}_more",
            on_click=st.session_state.update,
            args=({everything: True},),
        )


def _found(name: str, cards: Sequence[Card]) -> Sequence[Card]:
    """Solo las que contienen todas las palabras escritas en el buscador."""
    words = plain(
        st.text_input("Buscar", key=f"{name}_search", placeholder="Nombre, talla o SKU")
    ).split()
    found = [
        card
        for card in cards
        if all(word in plain(f"{card.title} {card.size} {card.note}") for word in words)
    ]
    if not found:
        st.info("Ninguna coincide.")
    return found


def _face(card: Card) -> None:
    st.text(card.title)
    st.text(" · ".join(part for part in (f"Talla {card.size}", card.note) if part))
    labels = st.container(horizontal=True, gap="small")
    labels.badge(card.status, color=card.color)
    if card.is_demo:
        data_badge(True, labels)
    facts = st.container(horizontal=True, gap="large")
    for name, value in card.facts:
        facts.metric(name, value, width="content")


def _toggle(name: str, card: Card, *, is_open: bool) -> None:
    st.button(
        "Cerrar detalle" if is_open else "Ver detalle",
        icon=":material/expand_less:" if is_open else ":material/expand_more:",
        key=f"{name}_open_{card.id}",
        on_click=open_row,
        args=(name, None if is_open else card.id),
    )
