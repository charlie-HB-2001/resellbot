"""Creación del motor y de sesiones de base de datos."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.infrastructure.database import models  # noqa: F401  (registra el guardián de borrado)


def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    # SQLite no aplica claves foráneas salvo que se active en cada conexión.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_db_engine(database_url: str) -> Engine:
    """Crea un motor SQLite con claves foráneas activadas.

    Si la base es un archivo, crea su directorio si no existe.
    """
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    # El panel, la API y el programador pueden escribir a la vez: se espera al otro.
    connect_args = {"timeout": 30} if url.get_backend_name() == "sqlite" else {}
    engine = create_engine(url, connect_args=connect_args)
    if url.get_backend_name() == "sqlite":
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
