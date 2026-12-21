"""Arranca las tareas programadas y los comandos de Telegram. Ctrl+C para detenerlo.

Uso: python scripts/run_worker.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.infrastructure.database.migrate import is_up_to_date  # noqa: E402
from app.infrastructure.database.session import (  # noqa: E402
    create_db_engine,
    create_session_factory,
)
from app.infrastructure.logging import configure_logging  # noqa: E402
from app.worker import Worker, WorkerAlreadyRunning  # noqa: E402


def main() -> int:
    settings = get_settings()
    configure_logging(settings)
    engine = create_db_engine(settings.database_url)
    try:
        if not is_up_to_date(inspect(engine)):
            print("La base de datos no está al día. Ejecuta: python scripts/init_db.py")
            return 1
        worker = Worker(settings, create_session_factory(engine))
        worker.handle_signals()
        worker.run()
    except (WorkerAlreadyRunning, ValueError) as exc:
        print(exc)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
