"""Creación y actualización del esquema con Alembic."""

from __future__ import annotations

import sqlite3
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import Engine, Inspector, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.infrastructure.database.backup import (
    BackupError,
    backup_database,
    keep_flags,
    overwrite_live,
    restore_database,
    sqlite_path_from_url,
)

ROOT = Path(__file__).resolve().parents[3]
# Columna añadida en la última migración: si existe, el esquema está al día.
NEWEST_COLUMN = ("price_watches", "notified_minor")
_UPGRADING = Lock()


def upgrade_schema(database_url: str) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["db_url"] = database_url
    config.attributes["configure_logger"] = False
    command.upgrade(config, "head")


def create_schema_if_empty(engine: Engine, database_url: str) -> bool:
    """Crea las tablas en una base nueva. Una base con datos nunca se modifica."""
    if inspect(engine).get_table_names():
        return False
    upgrade_schema(database_url)
    return True


def is_up_to_date(inspector: Inspector) -> bool:
    table, column = NEWEST_COLUMN
    return inspector.has_table(table) and column in {
        c["name"] for c in inspector.get_columns(table)
    }


def can_upgrade(inspector: Inspector) -> bool:
    """Solo se puede actualizar una base creada con las migraciones de ResellBot."""
    return inspector.has_table("alembic_version") and not is_up_to_date(inspector)


def backup_and_upgrade(database_url: str) -> Path:
    """Actualiza una base con datos tras copiarla. Devuelve la ruta de la copia."""
    path = sqlite_path_from_url(database_url)
    backup = backup_database(path, path.parent / "backups")
    upgrade_schema(database_url)
    return backup


def restore_live(backup_path: Path, database_url: str) -> Path:
    """Restaura una copia sin parar el panel ni el programador. Devuelve la copia de lo que había.

    La copia se comprueba y se pone al día aparte: si algo falla, la base en uso no cambia.
    """
    path = sqlite_path_from_url(database_url)
    with TemporaryDirectory(
        dir=path.parent, prefix="restaurando-", ignore_cleanup_errors=True
    ) as folder:
        ready = restore_database(backup_path, Path(folder) / path.name)
        ready_url = make_url(database_url).set(database=str(ready))
        try:
            upgrade_schema(ready_url.render_as_string(hide_password=False))
        except (CommandError, SQLAlchemyError) as exc:
            raise BackupError(
                "Esa copia no se puede usar con esta versión de ResellBot. Si es de una versión "
                "más nueva, actualiza antes"
            ) from exc
        previous = backup_database(path, path.parent / "backups")
        with suppress(sqlite3.Error):  # sin ellos la copia sirve igual
            keep_flags(previous, ready)
        overwrite_live(ready, path)
    return previous


def upgrade_if_needed(engine: Engine, database_url: str) -> None:
    """Como ``backup_and_upgrade``, sin repetirlo si dos visitas llegan a la vez."""
    with _UPGRADING:
        if can_upgrade(inspect(engine)):
            backup_and_upgrade(database_url)
