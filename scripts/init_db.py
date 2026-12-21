"""Crea o actualiza el esquema de la base de datos (alembic upgrade head).

Uso: python scripts/init_db.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402


def main() -> int:
    settings = get_settings()
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["db_url"] = settings.database_url
    command.upgrade(config, "head")
    print(f"Base de datos al día: {settings.database_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
