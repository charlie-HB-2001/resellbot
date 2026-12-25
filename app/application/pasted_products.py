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


def _cells(line: str) -> list[str]:
    separator = "\t" if "\t" in line else ";"
    return [" ".join(cell.split()) for cell in line.split(separator)]


def _owner(session: Session, sku: str) -> Product | None:
    return session.scalar(select(Product).join(Variant).where(Variant.sku == sku).limit(1))


def _named(session: Session, brand: str, name: str) -> Product | None:
    return session.scalar(
        select(Product).where(
            func.lower(Product.brand) == brand.lower(), func.lower(Product.name) == name.lower()
        )
    )


def _parse(session: Session, line: str, system: str) -> tuple[str, str, str | None, list[str]]:
    cells = _cells(line)
    if len(cells) == 2:
        sku, sizes = cells[0].upper(), cells[1]
        owner = _owner(session, sku) if sku else None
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


def read_products(session: Session, text: str, *, system: str) -> PastedProducts:
    """Qué se daría de alta, sin guardar nada. ``system``: el de las tallas que son solo números."""
    lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if lines and [c.lower() for c in _cells(lines[0][1])[:2]] == ["marca", "nombre"]:
        lines = lines[1:]  # la cabecera de una hoja de cálculo
    if len(lines) > MAX_LINES:
        return PastedProducts((), (f"Pega como máximo {MAX_LINES} productos cada vez",))
    planned: dict[tuple[str, str, str | None, str], PlannedVariant] = {}
    owners: dict[str, tuple[str, str]] = {}
    errors = []
    for number, line in lines:
        try:
            brand, name, sku, sizes = _parse(session, line, system)
            product = _named(session, brand, name)
            if product is not None:
                brand, name = product.brand, product.name  # como ya está escrito
            identity = (brand.lower(), name.lower())
            if sku:
                owner = _owner(session, sku)
                known = (owner.brand.lower(), owner.name.lower()) if owner else identity
                if owners.setdefault(sku, known) != identity:
                    raise ValueError(f"el SKU {sku} ya es de otro producto")
        except (ValueError, SizeError) as exc:
            errors.append(f"Línea {number}: {exc}")
            continue
        for size in sizes:
            exists = product is not None and any(
                v.size == size and (v.sku or None) == sku for v in product.variants
            )
            key = (*identity, sku, size)
            planned.setdefault(key, PlannedVariant(brand, name, sku, size, exists))
    if len(planned) > MAX_SIZES:
        errors.append(f"Son {len(planned)} tallas: pega como máximo {MAX_SIZES} cada vez")
    return PastedProducts(tuple(planned.values()), tuple(errors))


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
        product = _named(session, item.brand, item.name)
        if product is None:
            product = products.create_product(
                session, brand=item.brand, name=item.name, category=category
            )
            created += 1
        try:
            products.create_variant(session, product.id, size=item.size, sku=item.sku)
        except ApplicationError as exc:
            raise RuleViolation(f"{item.brand} {item.name}, {item.size}: {exc}") from exc
    return created, len(found.new)
