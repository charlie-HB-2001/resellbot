import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text

from app.application import flags
from app.infrastructure.database import backup
from app.infrastructure.database.backup import (
    BackupError,
    backup_database,
    restore_database,
    sqlite_path_from_url,
)
from app.infrastructure.database.base import Base
from app.infrastructure.database.migrate import can_upgrade, is_up_to_date, restore_live
from app.infrastructure.database.models import Opportunity, Product, Variant
from app.infrastructure.database.session import create_db_engine, create_session_factory

ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(db_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["db_url"] = db_url
    config.attributes["configure_logger"] = False
    return config


def _checks(db_url: str) -> dict[str, dict[str, str]]:
    """Restricciones CHECK por tabla; ``alembic check`` no las compara."""
    engine = create_db_engine(db_url)
    inspector = inspect(engine)
    found = {
        table: {
            c["name"]: " ".join(c["sqltext"].split())
            for c in inspector.get_check_constraints(table)
        }
        for table in Base.metadata.tables
    }
    engine.dispose()
    return found


def _model_checks(tmp_path: Path) -> dict[str, dict[str, str]]:
    db_url = f"sqlite:///{tmp_path / 'models.db'}"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    engine.dispose()
    return _checks(db_url)


def test_migration_matches_models(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'migrated.db'}"
    config = _alembic_config(db_url)
    command.upgrade(config, "head")
    command.check(config)  # falla si los modelos tienen cambios sin migración
    engine = create_db_engine(db_url)
    assert set(inspect(engine).get_table_names()) >= set(Base.metadata.tables)
    engine.dispose()
    assert _checks(db_url) == _model_checks(tmp_path)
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


def test_upgrade_and_downgrade_keep_existing_purchases(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'live.db'}"
    config = _alembic_config(db_url)
    command.upgrade(config, "0001")
    engine = create_db_engine(db_url)
    with engine.begin() as connection:
        for statement in (
            "INSERT INTO products (id, brand, name, created_at, updated_at) "
            "VALUES (1, 'Marca', 'Modelo', '2026-01-01', '2026-01-01')",
            "INSERT INTO variants (id, product_id, size) VALUES (1, 1, 'EU 42')",
            "INSERT INTO purchases (id, variant_id, quantity, unit_purchase_price_minor, "
            "currency, inbound_shipping_minor, taxes_minor, other_costs_minor, status) "
            "VALUES (1, 1, 1, 100, 'EUR', 0, 0, 0, 'received')",
            "INSERT INTO inventory_lots (id, purchase_id, variant_id, quantity_acquired, "
            "quantity_available, unit_cost_basis_minor, currency, condition, created_at) "
            "VALUES (1, 1, 1, 1, 1, 100, 'EUR', 'new', '2026-01-01')",
            "INSERT INTO opportunities (id, variant_id, calculated_at, currency, "
            "estimated_sale_price_minor, estimated_fees_minor, estimated_shipping_minor, "
            "estimated_other_costs_minor, estimated_profit_minor, estimated_roi_basis_points, "
            "status, calculation_version) "
            "VALUES (1, 1, '2026-01-01', 'EUR', 200, 20, 10, 0, 70, 7000, 'watch', 'v1')",
        ):
            connection.execute(text(statement))
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT is_simulated FROM purchases")) == 0
        cost = text("SELECT estimated_acquisition_cost_minor FROM opportunities")
        assert connection.scalar(cost) == 100
    command.downgrade(config, "0001")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM purchases")) == 1
        assert connection.scalar(text("SELECT count(*) FROM inventory_lots")) == 1
        assert connection.scalar(text("SELECT count(*) FROM opportunities")) == 1
    engine.dispose()


def test_downgrade_refuses_to_lose_insufficient_results(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'live.db'}"
    config = _alembic_config(db_url)
    command.upgrade(config, "head")
    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as session:
        variant = Variant(product=Product(brand="Marca", name="Modelo"), size="EU 42")
        session.add(
            Opportunity(
                variant=variant, recommendation="insufficient_data", calculation_version="v2"
            )
        )
        session.commit()
    engine.dispose()
    with pytest.raises(RuntimeError, match="copia de seguridad"):
        command.downgrade(config, "0002")


def test_restore_keeps_the_previous_database_even_if_damaged(tmp_path: Path) -> None:
    db = tmp_path / "live.db"
    engine = create_db_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    backup = backup_database(db, tmp_path / "copias")
    db.write_bytes(b"archivo estropeado")
    db.with_name("live.db-journal").write_bytes(b"diario antiguo")
    restore_database(backup, db, overwrite=True)
    saved = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert len(saved) == 2 and saved[1].endswith("-journal")
    assert (tmp_path / "backups" / saved[0]).read_bytes() == b"archivo estropeado"
    assert sorted(p.name for p in tmp_path.glob("live.db*")) == ["live.db"]


def test_restore_rejects_files_that_are_not_a_backup(tmp_path: Path) -> None:
    db = tmp_path / "live.db"
    db.write_bytes(b"datos actuales")
    broken, foreign = tmp_path / "rota.db", tmp_path / "otra.db"
    broken.write_bytes(b"esto no es SQLite" * 100)
    connection = sqlite3.connect(foreign)
    connection.execute("CREATE TABLE notas (id INTEGER)")
    connection.close()
    for path, message in ((broken, "dañada"), (foreign, "no es una copia de ResellBot")):
        with pytest.raises(BackupError, match=message):
            restore_database(path, db, overwrite=True)
    assert db.read_bytes() == b"datos actuales"


# --- Restaurar con la aplicación en marcha --------------------------------------------


def _with_product(path: Path, name: str, revision: str = "head") -> str:
    path.parent.mkdir(exist_ok=True)
    url = f"sqlite:///{path}"
    command.upgrade(_alembic_config(url), revision)
    connection = sqlite3.connect(path)
    connection.execute(
        "INSERT INTO products (brand, name, created_at, updated_at) "
        "VALUES ('Marca', ?, '2026-12-25 12:00:00', '2026-12-25 12:00:00')",
        (name,),
    )
    connection.commit()
    connection.close()
    return url


def test_the_previous_schema_is_detected_as_outdated(tmp_path: Path) -> None:
    head = ScriptDirectory.from_config(_alembic_config("")).get_current_head()
    engine = create_db_engine(_with_product(tmp_path / "vieja.db", "Vieja", f"{head}-1"))
    assert can_upgrade(inspect(engine))
    command.upgrade(_alembic_config(str(engine.url)), "head")
    assert is_up_to_date(inspect(engine))
    engine.dispose()


def test_restore_while_the_database_is_open(tmp_path: Path) -> None:
    url = _with_product(tmp_path / "data" / "app.db", "Ahora")
    _with_product(tmp_path / "copia.db", "Antes", "0005")  # de una versión anterior
    engine = create_db_engine(url)
    with create_session_factory(engine)() as session:
        assert session.scalars(select(Product.name)).all() == ["Ahora"]
        session.close()
        previous = restore_live(tmp_path / "copia.db", url)
        assert session.scalars(select(Product.name)).all() == ["Antes"]
        assert is_up_to_date(inspect(engine))
        session.close()
        restore_live(previous.rename(tmp_path / "previa.db"), url)
        assert session.scalars(select(Product.name)).all() == ["Ahora"]
    engine.dispose()
    assert {p.name for p in (tmp_path / "data").iterdir()} == {"app.db", "backups"}


def test_copies_made_before_updating_can_be_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    database = Path("data/app.db")
    _with_product(tmp_path / database, "Ahora")
    before = backup.backup_database(database, Path("backups"))  # como hace el instalador
    daily = backup.daily_backup(database, keep=3)
    assert {p.resolve() for p in backup.list_backups(database)} == {
        before.resolve(),
        daily.resolve(),
    }


def test_restore_keeps_the_current_pause(tmp_path: Path) -> None:
    url = _with_product(tmp_path / "app.db", "Ahora")
    old = create_db_engine(_with_product(tmp_path / "copia.db", "Antes"))
    engine = create_db_engine(url)
    with create_session_factory(old)() as session:
        flags.set_paused(session, True)
        session.commit()
    with create_session_factory(engine)() as session:
        flags.set_flag(session, flags.WORKER, "en marcha")
        session.commit()
    old.dispose()
    restore_live(tmp_path / "copia.db", url)
    with create_session_factory(engine)() as session:
        assert session.scalars(select(Product.name)).all() == ["Antes"]
        assert not flags.is_paused(session)
        assert flags.active_worker(session) == "en marcha"
    engine.dispose()


def test_a_bad_copy_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = _with_product(tmp_path / "app.db", "Ahora")
    (tmp_path / "rota.db").write_bytes(b"no es una base de datos" * 100)
    _with_product(tmp_path / "futura.db", "Futura")
    future = sqlite3.connect(tmp_path / "futura.db")
    future.execute("UPDATE alembic_version SET version_num = '9999'")
    future.commit()
    future.close()
    for name in ("rota.db", "futura.db", "ausente.db"):
        with pytest.raises(BackupError):
            restore_live(tmp_path / name, url)

    monkeypatch.setattr(backup, "LOCK_SECONDS", 0)
    good = tmp_path / "buena.db"
    _with_product(good, "Buena")
    busy = sqlite3.connect(tmp_path / "app.db", isolation_level=None)
    busy.execute("BEGIN")
    assert busy.execute("SELECT name FROM products").fetchall() == [("Ahora",)]
    with pytest.raises(BackupError, match="ocupada"):
        restore_live(good, url)
    busy.execute("COMMIT")
    assert busy.execute("SELECT name FROM products").fetchall() == [("Ahora",)]
    busy.close()
