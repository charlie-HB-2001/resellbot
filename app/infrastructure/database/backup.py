"""Copias de seguridad y restauración de la base SQLite.

Usa la API de backup de SQLite, que produce una copia coherente aunque la base
esté abierta por otro proceso (a diferencia de copiar el archivo a mano).
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import time
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

LOCK_SECONDS = 15.0
_BACKUP_NAME = re.compile(r"-\d{8}T\d{6}Z\.db$")


class BackupError(RuntimeError):
    """Fallo al crear, verificar o restaurar una copia."""


def sqlite_path_from_url(database_url: str) -> Path:
    """Ruta del archivo SQLite de una ``DATABASE_URL``."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise BackupError(f"Solo se pueden copiar bases SQLite en archivo: {database_url!r}")
    return Path(url.database)


def _check_integrity(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"La copia {path} está dañada o no es una base SQLite") from exc
    finally:
        conn.close()
    if result is None or result[0] != "ok":
        raise BackupError(f"La copia {path} no supera la comprobación de integridad: {result}")


def _check_is_resellbot(path: Path) -> None:
    """Una base vacía o de otro programa supera la comprobación de integridad."""
    conn = sqlite3.connect(path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    if not {"products", "purchases", "sales"} <= tables:
        raise BackupError(f"{path} no es una copia de ResellBot")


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


def daily_folder(db_path: Path) -> Path:
    """Carpeta de las copias automáticas. Solo contiene copias que se pueden borrar al caducar."""
    return db_path.parent / "backups" / "diarias"


def daily_backup(
    db_path: Path,
    *,
    keep: int,
    unarchivable_sources: Sequence[str] = (),
    now: datetime | None = None,
) -> Path:
    """Crea la copia automática y borra las que pasan de ``keep``, de la más antigua a la más nueva.

    La copia no lleva los precios de ``unarchivable_sources``: sus condiciones prohíben
    conservarlos y una copia los guardaría durante semanas.
    """
    folder = daily_folder(db_path)
    created = backup_database(db_path, folder, now)
    if unarchivable_sources:
        _remove_prices(created, unarchivable_sources)
        _check_integrity(created)
    for old in list_daily_backups(db_path)[keep:]:
        old.unlink(missing_ok=True)
    return created


def list_daily_backups(db_path: Path) -> list[Path]:
    """Copias automáticas, de la más nueva a la más antigua. El nombre lleva la fecha."""
    return sorted(daily_folder(db_path).glob(f"{db_path.stem}-*.db"), reverse=True)


def copy_to_folder(backup: Path, folder: Path, keep: int) -> Path:
    """Deja ``backup`` también en ``folder`` y borra de allí las copias que pasan de ``keep``.

    Solo toca archivos con el nombre exacto de una copia: la carpeta puede tener otras cosas.
    """
    if not folder.is_dir():
        raise BackupError(f"No existe la carpeta {folder}, o no hay permiso para verla")
    if folder.resolve() == backup.parent.resolve():
        raise BackupError("Esa es la carpeta donde ya se guardan las copias: elige otra")
    target = folder / backup.name
    partial = folder / f"{backup.name}.parcial"
    try:
        shutil.copyfile(backup, partial)
        partial.replace(target)
        for old in copies_in_folder(folder, backup.name)[keep:]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        raise BackupError(f"No se pudo guardar en {folder} ({type(exc).__name__})") from exc
    finally:
        with suppress(OSError):
            partial.unlink(missing_ok=True)
    return target


def copies_in_folder(folder: Path, name: str) -> list[Path]:
    """Copias de la misma base que ``name``, de la más nueva a la más antigua."""
    stem = _BACKUP_NAME.sub("", name)
    return sorted(
        (
            p
            for p in folder.glob("*.db")
            if _BACKUP_NAME.search(p.name) and _BACKUP_NAME.sub("", p.name) == stem
        ),
        reverse=True,
    )


def list_backups(db_path: Path) -> list[Path]:
    """Todas las copias de este equipo: las diarias y las que se hacen antes de un cambio.

    ``backup_db.py`` y el instalador, al actualizar, las dejan en la carpeta ``backups`` del
    proyecto; el panel, junto a la base de datos.
    """
    folders = {daily_folder(db_path).parent.resolve(), Path("backups").resolve()}
    others = [copy for folder in folders for copy in folder.glob(f"{db_path.stem}-*.db")]
    return sorted(
        [*list_daily_backups(db_path), *others], key=lambda p: p.stat().st_mtime, reverse=True
    )


def _remove_prices(path: Path, sources: Sequence[str]) -> None:
    marks = ", ".join("?" * len(sources))
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "DELETE FROM market_observations WHERE source_id IN "
            f"(SELECT id FROM sources WHERE name IN ({marks}))",
            tuple(sources),
        )
        conn.commit()
        conn.execute("VACUUM")  # sin esto, lo borrado sigue dentro del archivo
    finally:
        conn.close()


def restore_database(backup_path: Path, target_path: Path, *, overwrite: bool = False) -> Path:
    """Restaura una copia en ``target_path``.

    Por seguridad no sobrescribe una base existente salvo con ``overwrite=True``. Aun así no la
    borra: la aparta en ``backups/``, junto a ella, y solo cuando la copia nueva ya está lista.
    """
    if not backup_path.is_file():
        raise BackupError(f"No existe la copia {backup_path}")
    _check_integrity(backup_path)
    _check_is_resellbot(backup_path)
    if target_path.exists() and not overwrite:
        raise BackupError(f"{target_path} ya existe; usa overwrite para reemplazarla")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    ready = target_path.with_name(f"{target_path.name}.restaurando")
    try:
        ready.unlink(missing_ok=True)
        _copy(backup_path, ready)
        _check_integrity(ready)
        if target_path.exists():
            _set_aside(target_path)
        ready.replace(target_path)
    except OSError as exc:
        raise BackupError(
            f"No se pudo reemplazar {target_path} ({type(exc).__name__}). Cierra el panel, la API "
            "y el programador, y vuelve a intentarlo"
        ) from exc
    finally:
        ready.unlink(missing_ok=True)
    return target_path


def keep_flags(current: Path, restored: Path) -> None:
    """Pone en ``restored`` los avisos entre procesos de ahora: pausa, programador en marcha...

    Los de la copia hablan de aquel día. Volver a ellos pararía las tareas sin que nadie lo pidiera.
    """
    src, dst = sqlite3.connect(f"file:{current}?mode=ro", uri=True), sqlite3.connect(restored)
    try:
        flags = src.execute("SELECT key, value, updated_at FROM system_flags").fetchall()
        with dst:
            dst.execute("DELETE FROM system_flags")
            dst.executemany(
                "INSERT INTO system_flags (key, value, updated_at) VALUES (?, ?, ?)", flags
            )
    finally:
        dst.close()
        src.close()


def overwrite_live(source: Path, target: Path) -> None:
    """Sustituye el contenido de una base que otros programas tienen abierta.

    SQLite lo hace de una vez: los demás ven la base de antes o la nueva, nunca una mezcla.
    """
    deadline = time.monotonic() + LOCK_SECONDS

    def give_up(status: int, _remaining: int, _total: int) -> None:
        # Sin esto, espera para siempre a que otro programa suelte la base.
        if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
            raise BackupError("La base de datos está ocupada. Vuelve a intentarlo en un momento")

    src, dst = sqlite3.connect(source), sqlite3.connect(target)
    try:
        src.backup(dst, progress=give_up, sleep=0.1)
    except sqlite3.Error as exc:
        raise BackupError(f"No se pudo restaurar ({type(exc).__name__}). No ha cambiado") from exc
    finally:
        dst.close()
        src.close()


def _set_aside(path: Path) -> Path:
    """Aparta la base actual con sus archivos auxiliares, aunque esté dañada."""
    folder = path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / f"{path.stem}-antes-de-restaurar-{stamp}.db"
    path.rename(target)
    # Un diario de la base antigua corrompería la restaurada.
    for suffix in ("-journal", "-wal", "-shm"):
        extra = path.with_name(path.name + suffix)
        if extra.exists():
            extra.rename(target.with_name(target.name + suffix))
    return target
