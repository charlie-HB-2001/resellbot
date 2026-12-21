"""Copias de seguridad de la base SQLite.

Crear copia:     python scripts/backup_db.py backup [--dir backups]
Restaurar copia: python scripts/backup_db.py restore backups/resellbot-....db [--target ruta.db]
                 (añade --overwrite para reemplazar una base existente; detén antes la app)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.infrastructure.database.backup import (  # noqa: E402
    BackupError,
    backup_database,
    restore_database,
    sqlite_path_from_url,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copias de seguridad de SQLite")
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup", help="crea una copia verificada")
    backup.add_argument("--dir", type=Path, default=Path("backups"))
    restore = sub.add_parser("restore", help="restaura una copia")
    restore.add_argument("backup_path", type=Path)
    restore.add_argument("--target", type=Path, help="por defecto, la base de DATABASE_URL")
    restore.add_argument("--overwrite", action="store_true")
    args = parser.parse_args(argv)

    try:
        db_path = sqlite_path_from_url(get_settings().database_url)
        if args.command == "backup":
            path = backup_database(db_path, args.dir)
            print(f"Copia creada y verificada: {path}")
        else:
            path = restore_database(
                args.backup_path, args.target or db_path, overwrite=args.overwrite
            )
            print(f"Copia restaurada en: {path}")
            if args.overwrite:
                print(f"La base anterior, si existía, está en: {path.parent / 'backups'}")
            print("Si la copia es de una versión anterior, ejecuta: python scripts/init_db.py")
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
