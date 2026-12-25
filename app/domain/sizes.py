"""Equivalencias de tallas de zapatillas de adulto, según la tabla de cada marca.

La misma EU no es la misma US en todas las marcas (US 9 es EU 42.5 en Nike y 42 2/3 en adidas),
así que sin una tabla de la marca no se convierte nada. Fuentes, leídas el 25/12/2026: Nike y
adidas, sus guías oficiales de tallas; New Balance, la guía unisex que publica la tienda evo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SizeRow:
    """Una talla en cada sistema, sin el nombre del sistema."""

    us_men: str
    us_women: str | None  # ``None`` si la tabla de la marca no la relaciona con la de hombre
    uk: str
    eu: str

    def labels(self) -> tuple[str, ...]:
        """Como se escriben en una variante, primero la que usan StockX y GOAT."""
        women = (f"US {self.us_women} W",) if self.us_women else ()
        return (f"US {self.us_men} M", *women, f"EU {self.eu}", f"UK {self.uk}")


def _number(value: float) -> str:
    return f"{value:g}"


def _rows(first: float, eu: str, uk: str, women_offset: float | None) -> tuple[SizeRow, ...]:
    """Tallas US de hombre de media en media desde ``first``."""
    rows = []
    for index, (eu_size, uk_size) in enumerate(zip(eu.split(","), uk.split(","), strict=True)):
        men = first + index / 2
        women = None if women_offset is None else _number(men + women_offset)
        rows.append(SizeRow(_number(men), women, uk_size, eu_size))
    return tuple(rows)


_NIKE = _rows(
    3.5,
    "35.5,36,36.5,37.5,38,38.5,39,40,40.5,41,42,42.5,43,44,44.5,45,45.5,46,47,47.5,48,48.5,49,"
    "49.5,50,50.5",
    # La UK 6 sale dos veces en la guía de Nike: EU 39 y EU 40.
    "3,3.5,4,4.5,5,5.5,6,6,6.5,7,7.5,8,8.5,9,9.5,10,10.5,11,11.5,12,12.5,13,13.5,14,14.5,15",
    1.5,
)
_ADIDAS = _rows(
    4,
    "36,36 2/3,37 1/3,38,38 2/3,39 1/3,40,40 2/3,41 1/3,42,42 2/3,43 1/3,44,44 2/3,45 1/3,46,"
    "46 2/3,47 1/3,48,48 2/3,49 1/3,50",
    "3.5,4,4.5,5,5.5,6,6.5,7,7.5,8,8.5,9,9.5,10,10.5,11,11.5,12,12.5,13,13.5,14",
    1,
)
_NEW_BALANCE = _rows(
    3.5,
    "35.5,36,37,37.5,38,38.5,39.5,40,40.5,41.5,42,42.5,43,44,44.5,45,45.5,46.5,47,47.5,48.5,49",
    "3,3.5,4,4.5,5,5.5,6,6.5,7,7.5,8,8.5,9,9.5,10,10.5,11,11.5,12,12.5,13,13.5",
    # Su tabla de mujer da otras EU: no hay una relación única.
    None,
)

CHARTS = {"Nike y Jordan": _NIKE, "adidas y Yeezy": _ADIDAS, "New Balance": _NEW_BALANCE}
_BRANDS = {
    "nike": _NIKE,
    "nike sb": _NIKE,
    "jordan": _NIKE,
    "air jordan": _NIKE,
    "adidas": _ADIDAS,
    "adidas originals": _ADIDAS,
    "yeezy": _ADIDAS,
    "adidas yeezy": _ADIDAS,
    "new balance": _NEW_BALANCE,
}
_SIZE = re.compile(r"(EU|US|UK) (\d{1,2})(?:\.(0|5)| ?([12]/3))? ?([MW])?")


def equivalent_sizes(brand: str, size: str) -> SizeRow | None:
    """La fila de ``size`` en la tabla de la marca.

    ``None`` sin tabla, si la talla no está, si vale para dos filas o si es una US sin M o W.
    """
    rows = _BRANDS.get(" ".join(brand.split()).casefold())
    match = _SIZE.fullmatch(" ".join(size.replace(",", ".").split()).upper())
    if rows is None or match is None:
        return None
    system, whole, half, third, gender = match.groups()
    if (system == "US") != (gender is not None):
        return None
    value = f"{whole} {third}" if third else f"{whole}.5" if half == "5" else whole
    column = {"EU": "eu", "UK": "uk"}.get(system) or ("us_men" if gender == "M" else "us_women")
    found = [row for row in rows if getattr(row, column) == value]
    return found[0] if len(found) == 1 else None
