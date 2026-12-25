"""Saber si hay una versión nueva de ResellBot y lanzar el instalador que la pone."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx

VERSION_URL = "https://raw.githubusercontent.com/charlie-hb-2001/resellbot/main/app/version.py"
NEWS_URL = "https://github.com/charlie-hb-2001/resellbot/blob/main/docs/NOVEDADES.md"
CHECK_EVERY_SECONDS = 6 * 3600
RETRY_SECONDS = 15 * 60
TIMEOUT_SECONDS = 5.0

INSTALLER = Path("instalador/windows/Instalar-ResellBot.cmd")
WINDOWS = os.name == "nt"
MARKER = "instalador.txt"  # lo deja el instalador en la carpeta que contiene el proyecto

_VERSION = re.compile(r'^VERSION = "(\d+)\.(\d+)\.(\d+)"', re.MULTILINE)


def is_newer(found: str, installed: str) -> bool:
    return _parts(found) > _parts(installed)


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def published_version(transport: httpx.BaseTransport | None = None) -> str | None:
    """Versión que hay en GitHub, o ``None`` si no se puede saber."""
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport) as client:
            response = client.get(VERSION_URL)
    except httpx.HTTPError:
        return None
    found = _VERSION.search(response.text) if response.status_code == httpx.codes.OK else None
    return ".".join(found.groups()) if found else None


class UpdateWatch:
    """Pregunta en segundo plano: sin internet, el panel abre igual de rápido."""

    def __init__(
        self,
        ask: Callable[[], str | None] = published_version,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ask = ask
        self._clock = clock
        self._lock = threading.Lock()
        self._next: float | None = None
        self._found: str | None = None

    def latest(self, wait_seconds: float = 0) -> str | None:
        """Última versión conocida. ``wait_seconds``: lo que se espera a una consulta nueva."""
        with self._lock:
            now = self._clock()
            if self._next is not None and now < self._next:
                return self._found
            self._next = now + RETRY_SECONDS
        thread = threading.Thread(target=self._refresh, name="version", daemon=True)
        thread.start()
        thread.join(wait_seconds)
        return self._found

    def forget(self) -> None:
        with self._lock:
            self._next = None

    def _refresh(self) -> None:
        found = self._ask()
        if found is not None:
            with self._lock:
                self._found = found
                self._next = self._clock() + CHECK_EVERY_SECONDS


def can_update(project: Path | None = None) -> bool:
    """Si este ResellBot lo puso el instalador de Windows y puede actualizarse solo."""
    folder = project or Path.cwd()
    return WINDOWS and (folder.parent / MARKER).is_file() and (folder / INSTALLER).is_file()


def start_update(project: Path | None = None) -> None:
    """Abre el instalador en otra ventana. Windows pide permiso antes de cambiar nada."""
    # Una copia: el instalador sustituye la carpeta en la que está el original.
    copy = Path(tempfile.mkdtemp(prefix="resellbot-")) / INSTALLER.name
    shutil.copyfile((project or Path.cwd()) / INSTALLER, copy)
    os.startfile(copy, "open", '"" actualizar', str(copy.parent))
