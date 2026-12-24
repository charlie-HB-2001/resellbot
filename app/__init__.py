"""ResellBot: herramienta personal para investigar oportunidades de reventa."""

from __future__ import annotations

import sys
from pathlib import Path


def _source_version() -> frozenset[tuple[str, int, int]]:
    """Fecha y tamaño de cada archivo de código, para saber si algo ha cambiado."""
    return frozenset(
        (str(path), stat.st_mtime_ns, stat.st_size)
        for path in Path(__file__).parent.rglob("*.py")
        for stat in (path.stat(),)
    )


# ``None`` si al cargar este paquete ya había módulos suyos: pueden ser de otra versión.
_LOADED = None if any(name.startswith("app.") for name in sys.modules) else _source_version()


def is_current() -> bool:
    """Si el código cargado es el que hay en el disco."""
    return _source_version() == _LOADED
