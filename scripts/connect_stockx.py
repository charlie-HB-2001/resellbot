"""Autoriza a ResellBot a leer precios de StockX con tu cuenta de desarrollador.

Uso: python scripts/connect_stockx.py

Antes hay que rellenar STOCKX_* en .env (ver docs/STOCKX.md). Muestra un enlace para
iniciar sesión en StockX y pide la dirección a la que redirige.
"""

from __future__ import annotations

import secrets
import sys
from getpass import getpass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, select  # noqa: E402

from app.application.connectors import resume_source  # noqa: E402
from app.config import Settings, get_settings  # noqa: E402
from app.infrastructure.connectors.base import ConnectorError  # noqa: E402
from app.infrastructure.connectors.stockx import SOURCE_NAME, build_auth  # noqa: E402
from app.infrastructure.database.migrate import is_up_to_date  # noqa: E402
from app.infrastructure.database.models import Source  # noqa: E402
from app.infrastructure.database.session import (  # noqa: E402
    create_db_engine,
    create_session_factory,
)


def authorization_code(redirected: str, state: str) -> str:
    """Código de la dirección de vuelta; ``ValueError`` si no es la de esta petición."""
    query = parse_qs(urlsplit(redirected.strip()).query)
    if query.get("state") != [state]:
        raise ValueError("La dirección no corresponde a este enlace. Vuelve a empezar.")
    if not query.get("code"):
        raise ValueError("StockX no ha autorizado el acceso.")
    return query["code"][0]


def _resume(settings: Settings) -> None:
    """Levanta la suspensión que dejó una autorización caducada."""
    engine = create_db_engine(settings.database_url)
    try:
        if not is_up_to_date(inspect(engine)):
            return
        with create_session_factory(engine)() as session:
            source = session.scalar(select(Source).where(Source.name == SOURCE_NAME))
            if source is not None and source.suspended_at is not None:
                resume_source(session, source.id)
                session.commit()
    finally:
        engine.dispose()


def main() -> int:
    settings = get_settings()
    auth = build_auth(settings)
    if auth is None:
        print("Faltan las variables STOCKX_* en .env. Ver docs/STOCKX.md", file=sys.stderr)
        return 1
    state = secrets.token_urlsafe(24)
    print("1. Abre este enlace e inicia sesión en StockX:\n")
    print(auth.authorize_url(state))
    print("\n2. Copia la dirección completa a la que te lleva, aunque la página no cargue.")
    try:
        # getpass: la dirección contiene un código que no debe quedar en pantalla.
        auth.connect(authorization_code(getpass("Pégala aquí (no se verá) y pulsa Intro: "), state))
    except (ConnectorError, ValueError) as exc:
        print(f"No se ha conectado: {exc}", file=sys.stderr)
        return 1
    _resume(settings)
    print("StockX conectado.")
    if not settings.stockx_terms_accepted:
        print("Falta STOCKX_TERMS_ACCEPTED=true en .env para que se consulte.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
