from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select

from app.infrastructure.database.backup import (
    BackupError,
    backup_database,
    restore_database,
    sqlite_path_from_url,
)
from app.infrastructure.database.base import Base
from app.infrastructure.database.models import Product
from app.infrastructure.database.session import create_db_engine, create_session_factory

ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(db_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["db_url"] = db_url
    config.attributes["configure_logger"] = False
    return config


def test_migration_matches_models(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'migrated.db'}"
    config = _alembic_config(db_url)
    command.upgrade(config, "head")
    command.check(config)  # falla si los modelos tienen cambios sin migración
    engine = create_db_engine(db_url)
    assert set(inspect(engine).get_table_names()) >= set(Base.metadata.tables)
    engine.dispose()
    command.downgrade(config, "base")


def test_backup_and_restore_into_temporary_database(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'live.db'}"
    command.upgrade(_alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as session:
        session.add(Product(brand="Marca", name="Modelo"))
        session.commit()
    engine.dispose()

    backup = backup_database(sqlite_path_from_url(db_url), tmp_path / "backups")
    restored_path = restore_database(backup, tmp_path / "restored" / "restored.db")

    restored = create_db_engine(f"sqlite:///{restored_path}")
    with create_session_factory(restored)() as session:
        assert [p.name for p in session.scalars(select(Product))] == ["Modelo"]
    restored.dispose()


def test_restore_never_overwrites_by_default(tmp_path: Path) -> None:
    db = tmp_path / "live.db"
    engine = create_db_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    backup = backup_database(db, tmp_path / "backups")
    with pytest.raises(BackupError, match="ya existe"):
        restore_database(backup, db)
    assert restore_database(backup, db, overwrite=True) == db


def test_backup_rejects_non_file_databases() -> None:
    with pytest.raises(BackupError):
        sqlite_path_from_url("sqlite:///:memory:")
