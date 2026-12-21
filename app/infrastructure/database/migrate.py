"""Creación y actualización del esquema con Alembic."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, inspect

ROOT = Path(__file__).resolve().parents[3]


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
