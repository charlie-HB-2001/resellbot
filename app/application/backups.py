"""La copia de seguridad diaria, aquí y, si se ha elegido, también en otra carpeta."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.config import Settings
from app.infrastructure.connectors.base import MarketConnector
from app.infrastructure.database.backup import (
    BackupError,
    copy_to_folder,
    daily_backup,
    sqlite_path_from_url,
)


@dataclass(frozen=True, slots=True)
class BackupResult:
    path: Path
    folder_error: str | None  # por qué no está también en la otra carpeta


def make_backup(
    settings: Settings, connectors: Iterable[MarketConnector], now: datetime | None = None
) -> BackupResult:
    """Copia la base en su equipo, sin los precios que sus fuentes prohíben archivar.

    Que falle la otra carpeta (un disco desconectado, por ejemplo) no estropea la copia de aquí.
    """
    created = daily_backup(
        sqlite_path_from_url(settings.database_url),
        keep=settings.backup_keep,
        unarchivable_sources=[
            c.info.source_name for c in connectors if c.info.max_retention is not None
        ],
        now=now,
    )
    if settings.backup_folder is None:
        return BackupResult(created, None)
    try:
        copy_to_folder(created, Path(settings.backup_folder), settings.backup_keep)
    except BackupError as exc:
        return BackupResult(created, str(exc))
    return BackupResult(created, None)
