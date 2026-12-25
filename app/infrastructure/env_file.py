"""Cambiar valores del archivo ``.env`` sin tocar el resto ni dejarlo a medias."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from dotenv import dotenv_values

_PLAIN = re.compile(r"[\w.:/@+=,%~-]*", re.ASCII)
_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def _quoted(value: str) -> str:
    if _PLAIN.fullmatch(value):
        return value
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _with_values(text: str, changes: Mapping[str, str]) -> str:
    lines = text.splitlines()
    for name, value in changes.items():
        written = f"{name}={_quoted(value)}"
        active = re.compile(rf"\s*(export\s+)?{name}\s*=", re.IGNORECASE)
        example = re.compile(rf"#\s*{name}=")
        found = [n for n, line in enumerate(lines) if active.match(line)]
        if found:
            # Manda la última: las repetidas se quitan para que no confundan.
            lines[found[-1]] = written
            for number in reversed(found[:-1]):
                del lines[number]
        elif places := [n for n, line in enumerate(lines) if example.match(line)]:
            lines[places[0]] = written
        else:
            lines.append(written)
    return "\n".join(lines) + "\n"


def update_env_file(
    path: Path, changes: Mapping[str, str], check: Callable[[Path], object] | None = None
) -> None:
    """Escribe ``changes`` en ``path`` y conserva los comentarios y los demás valores.

    ``check`` recibe el archivo nuevo antes de sustituir al actual: si lanza una excepción, no se
    cambia nada. Ningún mensaje de error incluye los valores, que pueden ser claves.
    """
    for name, value in changes.items():
        if not _NAME.fullmatch(name):
            raise ValueError(f"Nombre de variable no válido: {name!r}")
        if not value.isprintable():
            raise ValueError(f"{name} tiene saltos de línea o caracteres que no se ven")
    try:
        current = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        current = ""
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name} no está guardado en UTF-8") from exc
    ready = path.with_name(f"{path.name}.nuevo")
    try:
        ready.unlink(missing_ok=True)
        # Solo lo puede leer quien lo crea. En Windows mandan los permisos de la carpeta.
        descriptor = os.open(ready, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(_with_values(current, changes))
        saved = dotenv_values(ready, encoding="utf-8")
        for name, value in changes.items():
            if saved.get(name) != value:
                raise ValueError(f"{name} contiene caracteres que no se pueden guardar")
        if check is not None:
            check(ready)
        ready.replace(path)
    except OSError as exc:
        raise ValueError(f"No se pudo guardar {path.name} ({type(exc).__name__})") from None
    finally:
        ready.unlink(missing_ok=True)
