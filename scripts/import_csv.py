"""Importa observaciones de mercado desde la plantilla CSV.

Uso: python scripts/import_csv.py ruta/al/archivo.csv

Códigos de salida: 0 = todo importado, 1 = archivo inválido (no se importa
nada), 2 = importación parcial (hay filas rechazadas; ver informe).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.application.market_data import import_observations  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.infrastructure.connectors.manual_csv import (  # noqa: E402
    CsvHeaderError,
    decode_csv,
    parse_observations_csv,
)
from app.infrastructure.database.session import (  # noqa: E402
    create_db_engine,
    create_session_factory,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("csv_path", type=Path)
    args = parser.parse_args(argv)

    try:
        text = decode_csv(args.csv_path.read_bytes())
        parsed = parse_observations_csv(text, timezone=get_settings().timezone)
    except (OSError, CsvHeaderError) as exc:
        print(f"No se importa nada: {exc}", file=sys.stderr)
        return 1

    engine = create_db_engine(get_settings().database_url)
    with create_session_factory(engine)() as session:
        report = import_observations(session, parsed)
        session.commit()
    engine.dispose()

    print(report.summary())
    return 2 if report.rejected else 0


if __name__ == "__main__":
    raise SystemExit(main())
