"""Emparejar las variantes propias con el catálogo de una fuente, sin aproximaciones."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

_GENDERS = frozenset({"M", "W"})
_SYSTEMS = frozenset({"EU", "US", "UK", "JP", "CM"})


def size_key(size: str, kind: str = "") -> tuple[str, str, str]:
    """``(sistema, género, talla)``; vacío lo que no se indica. No convierte tallas."""
    words = re.sub(r"(?<=\d)(?=[MW]\b)", " ", f"{kind} {size}".upper()).split()
    system = next((w for w in words if w in _SYSTEMS), "")
    numeric = any(any(c.isdigit() for c in w) for w in words)
    gender = next((w for w in words if w in _GENDERS), "") if numeric else ""
    value = " ".join(w for w in words if w not in ({system, gender} if numeric else {system}))
    # En las tallas de letras (S, M, L) la fuente puede añadir un sistema que aquí no se usa.
    return (system if numeric else ""), gender, value


def style_key(style: str) -> str:
    return re.sub(r"[\s-]+", "-", style.strip().upper())


def take_turns[T](items: list[T], maximum: int, now: datetime, every: timedelta) -> list[T]:
    """Como mucho ``maximum``; si hay más, cada carga sigue por donde toca."""
    if len(items) <= maximum:
        return items
    turn = int(now.timestamp() // every.total_seconds())
    start = turn * maximum % len(items)
    return (items[start:] + items[:start])[:maximum]
