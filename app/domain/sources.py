"""Qué plataformas mandan y cuáles son solo un respaldo. Los nombres, en minúsculas."""

from __future__ import annotations

from collections.abc import Callable, Iterable

# Su palabra vale más: las demás solo dan la referencia si faltan estas.
PREFERRED = frozenset({"stockx", "goat"})
KICKSDB_STOCKX = "StockX (KicksDB)"
KICKSDB_GOAT = "GOAT (KicksDB)"
# Copias de otro servicio: no cuentan si hay dato propio de StockX o GOAT.
_BACKUPS = frozenset({KICKSDB_STOCKX.lower(), KICKSDB_GOAT.lower()})


def without_replaced_backups[T](items: Iterable[T], source: Callable[[T], str]) -> list[T]:
    """Quita los respaldos cuando está el dato de StockX o de GOAT."""
    items = list(items)
    if not any(source(item).lower() in PREFERRED for item in items):
        return items
    return [item for item in items if source(item).lower() not in _BACKUPS]
