"""Creación y actualización del esquema con Alembic."""

from __future__ import annotations

from pathlib import Path
from threading import Lock

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, Inspector, inspect

from app.infrastructure.database.backup import backup_database, sqlite_path_from_url

ROOT = Path(__file__).resolve().parents[3]
# Columna añadida en la última migración: si existe, el esquema está al día.
NEWEST_COLUMN = ("market_observations", "discard_reason")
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


def upgrade_if_needed(engine: Engine, database_url: str) -> None:
    """Como ``backup_and_upgrade``, sin repetirlo si dos visitas llegan a la vez."""
    with _UPGRADING:
        if can_upgrade(inspect(engine)):
            backup_and_upgrade(database_url)
