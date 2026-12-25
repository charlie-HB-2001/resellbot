"""Alta de golpe de lo que ya se tiene en casa: una línea por compra, con lo que costó."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime, tzinfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application.capital import LimitExceededError
from app.application.errors import ApplicationError, RuleViolation
from app.application.inventory import create_purchase
from app.application.pasted_products import (
    PlannedVariant,
    ProductReader,
    known_skus,
    numbered_lines,
    product_with_sku,
    save_variant,
    split_cells,
    split_sizes,
)
from app.domain.capital import CapitalLimits
from app.domain.models import Category, Condition, PurchaseStatus, SizeError
from app.domain.money import BASE_CURRENCY, parse_amount, without_symbol, without_thousands
from app.infrastructure.connectors.manual_csv import parse_datetime
from app.infrastructure.database.models import Purchase

MAX_LINES = 200
MAX_UNITS = 999
_COLUMNS = 8


@dataclass(frozen=True, slots=True)
class PlannedPurchase:
    item: PlannedVariant
    unit_price_minor: int
    purchase_at: datetime | None
    quantity: int
    retailer: str | None
    key: str  # la misma línea da la misma clave: pegarla otra vez no la duplica
    exists: bool = False


@dataclass(frozen=True, slots=True)
class PastedPurchases:
    planned: tuple[PlannedPurchase, ...]
    errors: tuple[str, ...]

    @property
    def new(self) -> tuple[PlannedPurchase, ...]:
        return tuple(p for p in self.planned if not p.exists)

    @property
    def units(self) -> int:
        return sum(p.quantity for p in self.new)

    @property
    def cost_minor(self) -> int:
        return sum(p.quantity * p.unit_price_minor for p in self.new)


def _units(text: str) -> int:
    if not text:
        return 1
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= MAX_UNITS:
        raise ValueError(f"unidades no válidas: {text!r}")
    return int(text)


def _price(text: str) -> int:
    if not text:
        raise ValueError("falta lo que pagaste (0 si fue un regalo)")
    price = parse_amount(without_thousands(without_symbol(text, BASE_CURRENCY)), BASE_CURRENCY)
    if price < 0:
        raise ValueError("lo que pagaste no puede ser negativo")
    return price


def _parse(
    session: Session, reader: ProductReader, line: str, system: str, now: datetime, zone: tzinfo
) -> PlannedPurchase:
    cells = split_cells(line)
    if not 5 <= len(cells) <= _COLUMNS:
        raise ValueError("escribe marca; nombre; SKU; talla; precio; fecha; unidades; tienda")
    brand, name, sku, size, price, day, units, retailer = cells + [""] * (_COLUMNS - len(cells))
    if sku and not brand and not name and (owner := product_with_sku(session, sku.upper())):
        brand, name = owner.brand, owner.name
    if not brand or not name:
        raise ValueError("faltan la marca o el nombre")
    sizes = split_sizes(size, system)
    if len(sizes) != 1:
        raise ValueError("pon una sola talla por línea")
    if not sku:
        # Si esa talla ya está guardada con su SKU, es la misma.
        saved = known_skus(session, brand, name, sizes[0])
        sku = saved[0] if len(saved) == 1 else None
    item = reader.read(brand, name, sku.upper() if sku else None, sizes)[0]
    bought = parse_datetime(day, now, zone) if day else None
    return PlannedPurchase(item, _price(price), bought, _units(units), retailer or None, key="")


def _key(purchase: PlannedPurchase, repetition: int, *, simulation: bool) -> str:
    item = purchase.item
    parts = (
        item.brand.lower(),
        item.name.lower(),
        item.size,
        str(purchase.unit_price_minor),
        purchase.purchase_at.isoformat() if purchase.purchase_at else "",
        str(purchase.quantity),
        (purchase.retailer or "").lower(),
        str(repetition),
        str(simulation),
    )
    return f"lista:{hashlib.sha256(chr(31).join(parts).encode()).hexdigest()[:40]}"


def read_purchases(
    session: Session,
    text: str,
    *,
    system: str,
    timezone: tzinfo,
    simulation: bool,
    now: datetime | None = None,
) -> PastedPurchases:
    """Qué compras se apuntarían, sin guardar nada."""
    now = now or datetime.now(UTC)
    lines = numbered_lines(text)
    if len(lines) > MAX_LINES:
        return PastedPurchases((), (f"Pega como máximo {MAX_LINES} compras cada vez",))
    reader, repeated = ProductReader(session), Counter()
    planned, errors = [], []
    for number, line in lines:
        try:
            purchase = _parse(session, reader, line, system, now, timezone)
        except (ValueError, SizeError) as exc:
            errors.append(f"Línea {number}: {exc}")
            continue
        # Dos líneas iguales son dos compras: se distinguen por su orden.
        first = _key(purchase, 0, simulation=simulation)
        key = _key(purchase, repeated[first], simulation=simulation)
        repeated[first] += 1
        planned.append(replace(purchase, key=key))
    saved = set(
        session.scalars(
            select(Purchase.idempotency_key).where(
                Purchase.idempotency_key.in_([p.key for p in planned])
            )
        )
    )
    return PastedPurchases(tuple(replace(p, exists=p.key in saved) for p in planned), tuple(errors))


def add_purchases(
    session: Session,
    text: str,
    *,
    system: str,
    timezone: tzinfo,
    simulation: bool,
    condition: Condition = Condition.NEW,
    category: Category | None = None,
    limits: CapitalLimits | None = None,
    ignore_limits: bool = False,
    now: datetime | None = None,
) -> int:
    """Apunta las compras que falten, ya recibidas, y crea los productos que no existan.

    Si alguna falla no debe guardarse ninguna: el llamador hace ``commit`` o ``rollback``.
    """
    found = read_purchases(
        session, text, system=system, timezone=timezone, simulation=simulation, now=now
    )
    if found.errors:
        raise RuleViolation("  \n".join(["No se ha guardado nada.", *found.errors]))
    if not found.new:
        raise RuleViolation("No hay nada nuevo que guardar")
    for purchase in found.new:
        variant, _ = save_variant(session, purchase.item, category)
        try:
            create_purchase(
                session,
                variant_id=variant.id,
                quantity=purchase.quantity,
                unit_purchase_price_minor=purchase.unit_price_minor,
                simulation=simulation,
                status=PurchaseStatus.RECEIVED,
                purchase_at=purchase.purchase_at,
                retailer=purchase.retailer,
                condition=condition,
                limits=limits,
                ignore_limits=ignore_limits,
                idempotency_key=purchase.key,
            )
        except LimitExceededError:
            raise
        except ApplicationError as exc:
            title = f"{purchase.item.brand} {purchase.item.name}, {purchase.item.size}"
            raise RuleViolation(f"{title}: {exc}") from exc
    return len(found.new)
