"""Qué se sabe de un producto, en pocas líneas: para mirarlo en el móvil delante de la tienda.

Solo usa lo guardado. No consulta ninguna fuente ni recomienda comprar.
"""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy.orm import Session

from app.application.calculator import quote_sale
from app.application.comparison import PriceKind, SizeComparison, compare_platforms
from app.application.products import list_products
from app.application.size_profits import size_profits
from app.config import Settings
from app.domain.money import BASE_CURRENCY, Money, MoneyError, parse_amount, without_thousands
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.database.models import Product, Variant

MAX_PRODUCTS = 8
MAX_SIZES = 15
# «120€», «120 €» o «120 eur» al final. Sin moneda sería una talla: «adidas 42».
SHOP_PRICE = re.compile(r"(?:^|\s)(\d[\d.,]*)\s*(?:€|eur|euros?)\s*$", re.IGNORECASE)


def _money(minor: int) -> str:
    return str(Money(minor, BASE_CURRENCY))


def _has_size(variant: Variant, wanted: str) -> bool:
    """``"42"`` vale para ``EU 42``, pero no para ``EU 42.5`` ni ``EU 42 2/3``."""
    return wanted in (variant.size, variant.size.partition(" ")[2])


def _search(session: Session, text: str) -> tuple[list[Product], str | None]:
    """Los productos y, si lo último escrito es una talla, cuál."""
    words = text.replace(",", ".").upper().split()
    for used in range(1, min(3, len(words) - 1) + 1):
        size = " ".join(words[-used:])
        found = list_products(session, " ".join(text.split()[:-used]))
        if found := [p for p in found if any(_has_size(v, size) for v in p.variants)]:
            return found, size
    return list_products(session, text), None


def _shop_price(text: str) -> tuple[str, int | None]:
    """El texto sin el precio de la tienda, y ese precio si lo trae."""
    if not (match := SHOP_PRICE.search(text)):
        return text, None
    return text[: match.start()], parse_amount(without_thousands(match[1]), BASE_CURRENCY)


def _title(product: Product) -> str:
    skus = sorted({v.sku for v in product.variants if v.sku})
    return " · ".join([f"{product.brand} {product.name}", *skus[:2]])


def look_up(session: Session, settings: Settings, text: str, now: datetime) -> str | None:
    """Precios guardados por talla y lo máximo a pagar; ``None`` si no hay nada con ese texto.

    Con el precio de la tienda al final («120€»), lo que dejaría cada talla.
    """
    try:
        text, shop_price = _shop_price(text)
    except MoneyError as exc:
        return f"No entiendo el precio: {exc}"
    if not text.strip():
        return None
    found, size = _search(session, text)
    if not found:
        return None
    if len(found) > 1:
        lines = ["Hay varios. Escribe el SKU o el nombre completo:"]
        lines += [f"- {_title(p)}" for p in found[:MAX_PRODUCTS]]
        if len(found) > MAX_PRODUCTS:
            lines.append(f"... y {len(found) - MAX_PRODUCTS} más")
        return "\n".join(lines)
    if shop_price is not None:
        return _profits(session, settings, found[0], size, shop_price, now)
    return _describe(session, settings, found[0], size, now)


def _profits(
    session: Session,
    settings: Settings,
    product: Product,
    size: str | None,
    shop_price_minor: int,
    now: datetime,
) -> str:
    found = [
        s
        for s in size_profits(
            session,
            product,
            acquisition=AcquisitionCosts(shop_price_minor),
            outbound_shipping_minor=0,
            config=settings.analysis,
            now=now,
        )
        if size is None or any(_has_size(v, size) for v in s.variants)
    ]
    lines = [_title(product), f"Comprando por {_money(shop_price_minor)}:", ""]
    if not found:
        lines.append(
            "No puedo calcularlo: hacen falta ventas recientes guardadas y una tarifa en el panel."
        )
        return "\n".join(lines)
    for row in found[:MAX_SIZES]:
        names = "/".join(dict.fromkeys(v.size for v in row.variants))
        if row.profit_minor > 0:
            result = f"ganarías {_money(row.profit_minor)}"
        elif row.profit_minor < 0:
            result = f"perderías {_money(abs(row.profit_minor))}"
        else:
            result = "ni ganas ni pierdes"
        sales = "1 venta" if row.sales == 1 else f"{row.sales} ventas"
        demo = ", DATOS FICTICIOS" if row.is_demo else ""
        lines.append(f"{names}: {result} ({sales}{demo})")
    if len(found) > MAX_SIZES:
        lines.append(f"... y {len(found) - MAX_SIZES} tallas más en el panel")
    lines += [
        "",
        "Es una estimación con la tarifa que más te deja y la reserva por devoluciones, sin contar "
        "envíos. Son ventas guardadas: los precios pueden haber cambiado.",
    ]
    return "\n".join(lines)


def _describe(
    session: Session, settings: Settings, product: Product, size: str | None, now: datetime
) -> str:
    def prices(kind: PriceKind) -> dict[int, SizeComparison]:
        compared = compare_platforms(session, product, kind, config=settings.analysis, now=now)
        return {
            s.variant.id: s
            for s in compared.sizes
            if size is None or any(_has_size(v, size) for v in (s.variant, *s.same_size))
        }

    sales, asks = prices(PriceKind.SALES), prices(PriceKind.ASKS)
    lines, has_limit = [_title(product)], False
    rows = list((asks | sales).items())
    for variant_id, row in rows[:MAX_SIZES]:
        parts = []
        if sold := sales.get(variant_id):
            parts.append(f"se vende por {_money(sold.reference.price_minor)}")
        if asked := asks.get(variant_id):
            parts.append(f"la piden por {_money(asked.reference.price_minor)}")
        if any(p.is_demo for s in (sold, asked) if s for p in s.prices.values()):
            parts.append("DATOS FICTICIOS")
        names = "/".join(v.size for v in (row.variant, *row.same_size))
        lines += ["", f"{names}: {', '.join(parts)}"]
        limit = _limit(session, settings, (sold or asked).reference.price_minor)
        if limit is not None:
            has_limit = True
            lines.append(f"Para no perder, paga como mucho {_money(limit)}")
    if not rows:
        lines += ["", "Sin precios recientes guardados."]
    if len(rows) > MAX_SIZES:
        lines += ["", f"... y {len(rows) - MAX_SIZES} tallas más en el panel"]
    if has_limit:
        lines += [
            "",
            "Con tu tarifa más barata y la reserva por devoluciones, sin contar envíos. "
            "Son precios guardados: pueden haber cambiado.",
        ]
    elif rows:
        lines += ["", "Guarda una tarifa en el panel para saber cuánto pagar como máximo."]
    return "\n".join(lines)


def _limit(session: Session, settings: Settings, sale_price_minor: int) -> int | None:
    quotes = quote_sale(
        session,
        sale_price_minor=sale_price_minor,
        acquisition=AcquisitionCosts(unit_price_minor=None),
        selling=SellingCosts(fee_basis_points=None, outbound_shipping_minor=0),
        roi_basis_points=0,
        config=settings.analysis,
    )
    return quotes[0].break_even_minor if quotes else None
