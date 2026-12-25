"""Alta de varios productos con sus tallas, escritos o pegados uno por línea."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application import products
from app.application.errors import ApplicationError, RuleViolation
from app.domain.models import Category, SizeError, size_in_system
from app.infrastructure.database.models import Product, Variant

MAX_LINES = 200
MAX_SIZES = 500

_SYSTEMS = {"EU", "US", "UK", "JP", "CM"}
_GENDERS = {"M", "W"}
# «42,43» son dos tallas y «42,5» es una: las únicas décimas que hay en tallas son medias.
_SEPARATOR_COMMA = re.compile(r",(?!5(?!\d))")
_RANGE = re.compile(r"^(\d{1,2})-(\d{1,2})$")


@dataclass(frozen=True, slots=True)
class PlannedVariant:
    brand: str
    name: str
    sku: str | None
    size: str
    exists: bool


@dataclass(frozen=True, slots=True)
class PastedProducts:
    planned: tuple[PlannedVariant, ...]
    errors: tuple[str, ...]

    @property
    def new(self) -> tuple[PlannedVariant, ...]:
        return tuple(p for p in self.planned if not p.exists)


def split_sizes(text: str, system: str) -> list[str]:
    """``"40-42, 42,5 US 9 M"`` → ``["EU 40", "EU 41", "EU 42", "EU 42.5", "US 9 M"]``."""
    words = _SEPARATOR_COMMA.sub(" ", text).upper().split()
    raw: list[str] = []
    for word in words:
        last = raw[-1] if raw else ""
        prefixed = last.partition(" ")[0] in _SYSTEMS
        if (
            word in {"1/3", "2/3", "1/2"}
            or last in _SYSTEMS
            or (word in _GENDERS and prefixed and last[-1].isdigit())
            or (word == "SIZE" and last == "ONE")
        ):
            raw[-1:] = [f"{last} {word}".strip()]
        elif found := _RANGE.match(word):
            first, end = int(found[1]), int(found[2])
            if first >= end:
                raise SizeError(f"El tramo de tallas {word} va al revés")
            raw += [str(size) for size in range(first, end + 1)]
        else:
            raw.append(word)
    if not raw:
        raise SizeError("Faltan las tallas")
    return list(dict.fromkeys(size_in_system(size, system) for size in raw))


def split_cells(line: str) -> list[str]:
    separator = "\t" if "\t" in line else ";"
    return [" ".join(cell.split()) for cell in line.split(separator)]


def product_with_sku(session: Session, sku: str) -> Product | None:
    return session.scalar(select(Product).join(Variant).where(Variant.sku == sku).limit(1))


def _named(session: Session, brand: str, name: str) -> Product | None:
    return session.scalar(
        select(Product).where(
            func.lower(Product.brand) == brand.lower(), func.lower(Product.name) == name.lower()
        )
    )


def known_skus(session: Session, brand: str, name: str, size: str) -> list[str]:
    """Los SKU con los que ese producto tiene ya guardada esa talla."""
    product = _named(session, brand, name)
    found = {v.sku or "" for v in product.variants if v.size == size} if product else set()
    return sorted(found)


class ProductReader:
    """Relaciona cada línea de una lista con lo guardado, sin guardar nada."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._owners: dict[str, tuple[str, str]] = {}  # de qué producto es cada SKU de la lista

    def read(
        self, brand: str, name: str, sku: str | None, sizes: list[str]
    ) -> list[PlannedVariant]:
        product = _named(self._session, brand, name)
        if product is not None:
            brand, name = product.brand, product.name  # como ya está escrito
        if sku:
            identity = (brand.lower(), name.lower())
            owner = product_with_sku(self._session, sku)
            known = (owner.brand.lower(), owner.name.lower()) if owner else identity
            if self._owners.setdefault(sku, known) != identity:
                raise ValueError(f"el SKU {sku} ya es de otro producto")
        saved = {(v.size, v.sku or None) for v in product.variants} if product else set()
        return [PlannedVariant(brand, name, sku, size, (size, sku) in saved) for size in sizes]


def _parse(session: Session, line: str, system: str) -> tuple[str, str, str | None, list[str]]:
    cells = split_cells(line)
    if len(cells) == 2:
        sku, sizes = cells[0].upper(), cells[1]
        owner = product_with_sku(session, sku) if sku else None
        if owner is None:
            raise ValueError(f"no hay ningún producto con el SKU {cells[0]!r}: pon marca y nombre")
        return owner.brand, owner.name, sku, split_sizes(sizes, system)
    if len(cells) == 3:
        brand, name, sizes, sku = *cells, ""
    elif len(cells) == 4:
        brand, name, sku, sizes = cells
    else:
        raise ValueError("escribe marca; nombre; SKU; tallas")
    if not brand or not name:
        raise ValueError("faltan la marca o el nombre")
    return brand, name, sku.upper() or None, split_sizes(sizes, system)


def numbered_lines(text: str) -> list[tuple[int, str]]:
    """Las líneas escritas con su número, sin la cabecera de una hoja de cálculo."""
    lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if lines and [c.lower() for c in split_cells(lines[0][1])[:2]] == ["marca", "nombre"]:
        return lines[1:]
    return lines


def read_products(session: Session, text: str, *, system: str) -> PastedProducts:
    """Qué se daría de alta, sin guardar nada. ``system``: el de las tallas que son solo números."""
    lines = numbered_lines(text)
    if len(lines) > MAX_LINES:
        return PastedProducts((), (f"Pega como máximo {MAX_LINES} productos cada vez",))
    planned: dict[tuple[str, str, str | None, str], PlannedVariant] = {}
    reader = ProductReader(session)
    errors = []
    for number, line in lines:
        try:
            found = reader.read(*_parse(session, line, system))
        except (ValueError, SizeError) as exc:
            errors.append(f"Línea {number}: {exc}")
            continue
        for item in found:
            planned.setdefault((item.brand.lower(), item.name.lower(), item.sku, item.size), item)
    if len(planned) > MAX_SIZES:
        errors.append(f"Son {len(planned)} tallas: pega como máximo {MAX_SIZES} cada vez")
    return PastedProducts(tuple(planned.values()), tuple(errors))


def save_variant(
    session: Session, item: PlannedVariant, category: Category | None = None
) -> tuple[Variant, bool]:
    """La talla de la lista, creada si falta, y si ha habido que crear también el producto."""
    product, is_new = _named(session, item.brand, item.name), False
    if product is None:
        product = products.create_product(
            session, brand=item.brand, name=item.name, category=category
        )
        is_new = True
    for variant in product.variants:
        if variant.size == item.size and (variant.sku or None) == item.sku:
            return variant, is_new
    try:
        return products.create_variant(session, product.id, size=item.size, sku=item.sku), is_new
    except ApplicationError as exc:
        raise RuleViolation(f"{item.brand} {item.name}, {item.size}: {exc}") from exc


def add_products(
    session: Session, text: str, *, system: str, category: Category | None = None
) -> tuple[int, int]:
    """Da de alta lo que falte: cuántos productos y cuántas tallas. El llamador hace ``commit``.

    Si alguna línea falla, no guarda ninguna. Lo que ya estaba se salta y no se cambia.
    """
    found = read_products(session, text, system=system)
    if found.errors:
        raise RuleViolation("  \n".join(["No se ha guardado nada.", *found.errors]))
    if not found.new:
        raise RuleViolation("No hay nada nuevo que guardar")
    created = 0
    for item in found.new:
        created += save_variant(session, item, category)[1]
    return created, len(found.new)
