"""Cambiar la configuración desde el panel: se comprueba entera antes de guardarla."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import ValidationError

from app.config import Settings, get_settings
from app.infrastructure.env_file import update_env_file

ENV_FILE = Path(".env")
# Lo que se puede cambiar desde el panel. La base de datos y la contraseña, solo a mano.
EDITABLE = frozenset(
    {
        "SIMULATION_MODE",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TELEGRAM_CHANNEL_ID",
        "TELEGRAM_PUBLIC_CALCULATOR",
        "PACKET_API_KEY",
        "PACKET_TERMS_ACCEPTED",
        "GOAT_API_TOKEN",
        "GOAT_TERMS_ACCEPTED",
        "STOCKX_API_KEY",
        "STOCKX_CLIENT_ID",
        "STOCKX_CLIENT_SECRET",
        "STOCKX_REDIRECT_URI",
        "STOCKX_TERMS_ACCEPTED",
        "BACKUP_FOLDER",
        "ALERT_MIN_SCORE",
        "DAILY_SUMMARY_TIME",
        "CAPITAL__TOTAL_BUDGET_MINOR",
        "CAPITAL__RESERVE_MINOR",
        "CAPITAL__MAX_PER_OPERATION_MINOR",
    }
)


def fixed_outside(names: Iterable[str]) -> list[str]:
    """Las que el sistema ya define como variables de entorno: mandan sobre el archivo."""
    defined = {name.upper() for name in os.environ}
    return sorted(name for name in names if name in defined)


def _reasons(exc: ValidationError) -> str:
    """Los motivos sin los valores, que pueden ser claves."""
    return "; ".join(error["msg"].removeprefix("Value error, ") for error in exc.errors())


def save_settings(changes: Mapping[str, str], path: Path = ENV_FILE) -> Settings:
    """Guarda ``changes`` y devuelve la configuración nueva, que ya queda en uso.

    ``ValueError`` si algo no vale: entonces no se cambia nada.
    """
    if unknown := sorted(set(changes) - EDITABLE):
        raise ValueError(f"No se puede cambiar desde aquí: {', '.join(unknown)}")
    if fixed := fixed_outside(changes):
        raise ValueError(
            f"{', '.join(fixed)} está definida como variable de entorno del sistema y manda sobre "
            "este valor. Cámbiala o quítala allí."
        )
    cleaned = {name: value.strip() for name, value in changes.items()}

    def check(candidate: Path) -> None:
        try:
            Settings(_env_file=candidate)
        except ValidationError as exc:
            raise ValueError(f"No se ha guardado: {_reasons(exc)}") from None

    update_env_file(path, cleaned, check)
    get_settings.cache_clear()
    return get_settings()


class SettingsWatch:
    """Avisa de que la configuración ha cambiado y se puede volver a leer."""

    def __init__(self, path: Path = ENV_FILE) -> None:
        self._path = path
        self._seen = self._read()

    def _read(self) -> bytes | None:
        try:
            return self._path.read_bytes()
        except OSError:
            return None

    def changed(self) -> bool:
        """``True`` una vez por cambio válido. Con errores se sigue con la configuración actual."""
        content = self._read()
        if content is None or content == self._seen:
            return False
        self._seen = content
        try:
            Settings(_env_file=self._path)
        except ValidationError:
            return False
        return True
