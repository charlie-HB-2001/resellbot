"""Pestaña «Comparar» de la ficha: cada talla con su precio en cada plataforma."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

import streamlit as st

from app.application import connectors
from app.application.comparison import (
    PlatformPrice,
    PriceKind,
    ProductComparison,
    compare_platforms,
    mixes_size_systems,
    variant_order,
)
from app.application.errors import RuleViolation
from app.dashboard.common import Page, submit
from app.dashboard.components import download_csv, page_link
from app.dashboard.formatting import decimal_amount, label, local_time, money
from app.domain.models import Condition, SourceType
from app.domain.money import BASE_CURRENCY
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.models import Product, Variant


@dataclass(frozen=True, slots=True)
class KindText:
    title: str
    short: str
    best: str
    explanation: str


KINDS = {
    PriceKind.SALES: KindText(
        "Ventas completadas",
        "ventas",
        "Se vende más caro en",
        "Precio central (mediana) de las ventas de los últimos {days} días.",
    ),
    PriceKind.ASKS: KindText(
        "Precio pedido",
        "pedido",
        "Más barato en",
        "El anuncio más barato de la última consulta de cada plataforma, si tiene menos de "
        "{days} días. Es lo que piden, no a lo que se vende.",
    ),
    PriceKind.BIDS: KindText(
        "Pujas",
        "puja",
        "Pagan más en",
        "La puja más alta de la última consulta de cada plataforma, si tiene menos de {days} días.",
    ),
}

# StockX solo da precios pedidos y pujas, y GOAT solo ventas: por separado no coincidirían nunca.
EVERYTHING = "all"


def render(page: Page, product: Product, variant_text: Callable[[Variant], str]) -> None:
    _refresh(page)
    controls = st.container(horizontal=True, gap="medium")
    chosen = controls.segmented_control(
        "Qué comparar",
        [EVERYTHING, *KINDS],
        format_func=lambda k: "Todo" if k == EVERYTHING else KINDS[k].title,
        default=EVERYTHING,
        required=True,
        key="compare_kind",
    )
    condition = controls.segmented_control(
        "Condición",
        [Condition.NEW, Condition.USED, Condition.UNKNOWN],
        format_func=label,
        default=Condition.NEW,
        required=True,
        key="compare_condition",
    )
    # Un precio pedido se mira para comprar; la comisión de venta no viene al caso.
    net = chosen in (PriceKind.SALES, PriceKind.BIDS) and st.toggle(
        "Restar la comisión de cada plataforma",
        key="compare_net",
        help="Usa la tarifa guardada con el mismo nombre que la plataforma. No resta envíos.",
    )
    kinds = list(KINDS) if chosen == EVERYTHING else [PriceKind(chosen)]
    results = {
        kind: compare_platforms(
            page.session, product, kind, condition=condition, config=page.settings.analysis
        )
        for kind in kinds
    }
    found = {kind: result for kind, result in results.items() if result.sizes}
    if not found:
        title = "Todo" if chosen == EVERYTHING else KINDS[chosen].title
        st.info(
            f"No hay nada que comparar en «{title}» con condición «{label(condition)}». Prueba "
            "otra opción o anota precios en «Añadir datos», con el nombre de la plataforma en "
            "«Fuente»."
        )
    elif chosen == EVERYTHING:
        _everything(found, variant_text)
    else:
        _table(found[chosen], chosen, net, variant_text)
    for kind, result in found.items():
        st.caption(
            f"{KINDS[kind].title}: {KINDS[kind].explanation.format(days=result.window_days)}"
        )
    if found:
        _notes(page, list(found.values()), net)
        _origin(page, product, found, variant_text)
    _left_out(list(results.values()))


def _refresh(page: Page) -> None:
    """Consulta de una vez todas las plataformas conectadas."""
    connected = {
        key: connector
        for key, connector in build_connectors(page.settings).items()
        if connector.info.source_type is not SourceType.DEMO
    }
    if not connected:
        st.caption(
            "Ninguna plataforma conectada: se comparan los precios que anotes o importes. StockX "
            "y GOAT se consultan solas cuando pongas sus credenciales."
        )
        return
    names = " y ".join(c.info.source_name for c in connected.values())
    if not st.button(f"Consultar {names}", icon=":material/refresh:", key="compare_refresh"):
        return

    def run() -> str:
        runs = []
        for key, connector in connected.items():
            minutes = page.settings.connector_intervals_minutes.get(key)
            interval = timedelta(minutes=minutes) if minutes else None
            result = connectors.run_connector(page.session, connector, interval=interval)
            runs.append((connector.info.source_name, result))
        message = "  \n".join(f"{name}: {result.message}." for name, result in runs)
        if all(result.status is not connectors.RunStatus.OK for _, result in runs):
            raise RuleViolation(message)
        return message

    submit(page.session, run)


def _cell(price: PlatformPrice | None, net: bool) -> str:
    if price is None:
        return "—"
    if net and price.net_minor is None:
        return "Sin tarifa"
    return money(price.net_minor if net else price.price_minor, BASE_CURRENCY)


def _everything(
    found: Mapping[PriceKind, ProductComparison], variant_text: Callable[[Variant], str]
) -> None:
    """Una columna por plataforma y tipo de precio. Son cosas distintas: no hay ganadora."""
    columns = sorted(
        ((name, kind) for kind, result in found.items() for name in result.platforms),
        key=lambda column: column[0].casefold(),
    )
    prices = {
        (size.variant.id, name, kind): price
        for kind, result in found.items()
        for size in result.sizes
        for name, price in size.prices.items()
    }
    variants = {size.variant.id: size.variant for r in found.values() for size in r.sizes}
    st.dataframe(
        [
            {
                "Talla": variant_text(variant),
                **{
                    f"{name} · {KINDS[kind].short}": _cell(
                        prices.get((variant.id, name, kind)), False
                    )
                    for name, kind in columns
                },
            }
            for variant in sorted(variants.values(), key=variant_order)
        ],
        hide_index=True,
    )


def _table(
    found: ProductComparison,
    kind: PriceKind,
    net: bool,
    variant_text: Callable[[Variant], str],
) -> None:
    rows = []
    for size in found.sizes:
        best = size.best(lowest=kind is PriceKind.ASKS, net=net)
        gap = size.gap_minor(net=net)
        rows.append(
            {
                "Talla": variant_text(size.variant),
                **{name: _cell(size.prices.get(name), net) for name in found.platforms},
                "Te queda más en" if net else KINDS[kind].best: (
                    "Igual en todas" if gap == 0 else " y ".join(best) or "—"
                ),
                "Diferencia": "—" if gap is None else money(gap, BASE_CURRENCY),
            }
        )
    st.dataframe(rows, hide_index=True)


def _notes(page: Page, found: Sequence[ProductComparison], net: bool) -> None:
    sizes = [size for result in found for size in result.sizes]
    if any(p.is_demo for s in sizes for p in s.prices.values()):
        st.warning("Incluye DATOS FICTICIOS de demostración. No compiten con los reales.")
    platforms = {name for result in found for name in result.platforms}
    if len(platforms) == 1:
        st.info(f"Solo hay precios de {platforms.pop()}. Hace falta otra plataforma para comparar.")
    if mixes_size_systems([size.variant for size in sizes]):
        st.info(
            "Hay tallas en sistemas distintos (p. ej. EU y US) y no se convierten. Para comparar "
            "una misma talla, guárdala siempre igual; GOAT y StockX aceptan la US de la etiqueta, "
            "como «US 8.5 M»."
        )
    missing = [name for result in found for name in result.without_fee]
    if net and missing:
        st.info(f"Falta la tarifa de {', '.join(missing)}. Guárdala con ese mismo nombre.")
        page_link(page, "Tarifas")


def _origin(
    page: Page,
    product: Product,
    found: Mapping[PriceKind, ProductComparison],
    variant_text: Callable[[Variant], str],
) -> None:
    rows = [
        (size.variant, name, kind, price)
        for kind, result in found.items()
        for size in result.sizes
        for name, price in size.prices.items()
    ]
    with st.expander("De dónde sale cada precio"):
        st.dataframe(
            [
                {
                    "Talla": variant_text(variant),
                    "Plataforma": name,
                    "Tipo": KINDS[kind].title,
                    "Precio": money(price.price_minor, BASE_CURRENCY),
                    "Comisión": "Sin tarifa"
                    if price.fee_minor is None
                    else money(price.fee_minor, BASE_CURRENCY),
                    "Precios usados": price.samples,
                    "Más reciente": local_time(price.latest_at, page.settings.timezone),
                }
                for variant, name, kind, price in rows
            ],
            hide_index=True,
        )
        download_csv(
            "Descargar esta comparación (CSV)",
            f"comparacion_{product.id}",
            [
                {
                    "marca": product.brand,
                    "producto": product.name,
                    "talla": variant.size,
                    "sku": variant.sku or "",
                    "plataforma": name,
                    "tipo": KINDS[kind].title,
                    "precio": decimal_amount(price.price_minor, BASE_CURRENCY),
                    "comision": decimal_amount(price.fee_minor, BASE_CURRENCY),
                    "neto_sin_envio": decimal_amount(price.net_minor, BASE_CURRENCY),
                    "moneda": BASE_CURRENCY,
                    "precios_usados": price.samples,
                    "ficticio": "Sí" if price.is_demo else "No",
                }
                for variant, name, kind, price in rows
            ],
        )


def _left_out(results: Sequence[ProductComparison]) -> None:
    reasons = {
        "en otra moneda": sum(r.other_currency for r in results),
        "de otra condición": sum(r.other_condition for r in results),
        "demasiado antiguos": sum(r.older for r in results),
    }
    if text := ", ".join(f"{count} {reason}" for reason, count in reasons.items() if count):
        st.caption(f"Precios guardados que no entran: {text}.")
