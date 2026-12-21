"""Copias de seguridad y restauración de la base SQLite.

Usa la API de backup de SQLite, que produce una copia coherente aunque la base
esté abierta por otro proceso (a diferencia de copiar el archivo a mano).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url


class BackupError(RuntimeError):
    """Fallo al crear, verificar o restaurar una copia."""


def sqlite_path_from_url(database_url: str) -> Path:
    """Ruta del archivo SQLite de una ``DATABASE_URL``."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise BackupError(f"Solo se pueden copiar bases SQLite en archivo: {database_url!r}")
    return Path(url.database)


def _check_integrity(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        result = conn.execute("PRAGMA integrity_check").fetchone()
    conn.close()
    if result is None or result[0] != "ok":
        raise BackupError(f"La copia {path} no supera la comprobación de integridad: {result}")


def _copy(source: Path, target: Path) -> None:
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def backup_database(db_path: Path, backup_dir: Path, now: datetime | None = None) -> Path:
    """Crea ``resellbot-AAAAMMDDTHHMMSSZ.db`` en ``backup_dir`` y la verifica."""
    if not db_path.is_file():
        raise BackupError(f"No existe la base de datos {db_path}")
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{db_path.stem}-{stamp}.db"
    if target.exists():
        raise BackupError(f"Ya existe la copia {target}")
    _copy(db_path, target)
    _check_integrity(target)
    return target


def restore_database(backup_path: Path, target_path: Path, *, overwrite: bool = False) -> Path:
    """Restaura una copia en ``target_path``.

    Por seguridad no sobrescribe una base existente salvo con ``overwrite=True``.
    """
    if not backup_path.is_file():
        raise BackupError(f"No existe la copia {backup_path}")
    _check_integrity(backup_path)
    if target_path.exists() and not overwrite:
        raise BackupError(f"{target_path} ya existe; usa overwrite para reemplazarla")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        target_path.unlink()
    _copy(backup_path, target_path)
    _check_integrity(target_path)
    return target_path
