"""Recorrido de aceptación con los comandos reales (documento 06, §3)."""

import os
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"


def _run(folder: Path, script: str, *args: object) -> subprocess.CompletedProcess[str]:
    """Ejecuta un script como lo haría el usuario, sin ninguna variable configurada."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "HOME", "LANG")}
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / script), *map(str, args)],
        cwd=folder,
        env=keep | {"PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def _count(path: Path) -> int:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT count(*) FROM market_observations").fetchone()[0]
    finally:
        connection.close()


def test_from_an_empty_folder_to_a_restored_backup(tmp_path: Path) -> None:
    created = _run(tmp_path, "init_db.py")
    assert created.returncode == 0, created.stderr
    database = tmp_path / "data" / "resellbot.db"

    imported = _run(tmp_path, "import_csv.py", FIXTURES / "observaciones_con_errores.csv")
    assert imported.returncode == 2 and "Rechazadas:" in imported.stdout
    saved = _count(database)

    assert _run(tmp_path, "backup_db.py", "backup").returncode == 0
    (backup,) = (tmp_path / "backups").glob("*.db")
    assert _run(tmp_path, "import_csv.py", FIXTURES / "observaciones_validas.csv").stdout
    changed = _count(database)
    assert changed > saved

    assert _run(tmp_path, "backup_db.py", "restore", backup).returncode == 1
    assert _count(database) == changed
    restored = _run(tmp_path, "backup_db.py", "restore", backup, "--overwrite")
    assert restored.returncode == 0, restored.stderr
    assert _count(database) == saved
    (previous,) = (tmp_path / "data" / "backups").glob("*.db")
    assert _count(previous) == changed


def test_panel_only_listens_on_this_computer_by_default() -> None:
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["server"]["address"] == "127.0.0.1"
