"""Punto de entrada de la API local."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import (
    automation,
    connectors,
    drops,
    inventory,
    market,
    opportunities,
    products,
)
from app.application.errors import (
    PERSISTENCE_MESSAGE,
    ApplicationError,
    ConflictError,
    NotFoundError,
)
from app.application.tasks import TaskServices, build_tasks
from app.config import get_settings
from app.domain.errors import ErrorKind
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.database.session import create_db_engine, create_session_factory
from app.infrastructure.logging import configure_logging
from app.infrastructure.telegram.client import build_notifier
from app.version import VERSION

logger = logging.getLogger(__name__)


def _status_code(exc: ApplicationError) -> int:
    if isinstance(exc, NotFoundError):
        return 404
    if isinstance(exc, ConflictError):
        return 409
    return 422


def _application_error(_request: Request, exc: ApplicationError) -> JSONResponse:
    return JSONResponse(status_code=_status_code(exc), content={"detail": str(exc)})


def _database_error(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """El detalle puede contener datos guardados: solo va al log, saneado."""
    kind = ErrorKind.PERSISTENCE.value
    logger.error("Error de base de datos", exc_info=exc, extra={"error_kind": kind})
    return JSONResponse(status_code=503, content={"detail": PERSISTENCE_MESSAGE})


def create_app() -> FastAPI:
    """Crea la aplicación validando la configuración al arrancar."""
    settings = get_settings()
    configure_logging(settings)

    notifier = build_notifier(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_db_engine(settings.database_url)
        app.state.session_factory = create_session_factory(engine)
        app.state.tasks = build_tasks(TaskServices(settings, notifier, build_connectors(settings)))
        yield
        engine.dispose()

    app = FastAPI(title="ResellBot", version=VERSION, lifespan=lifespan)
    app.state.settings = settings
    app.state.notifier = notifier
    app.add_exception_handler(ApplicationError, _application_error)
    app.add_exception_handler(SQLAlchemyError, _database_error)
    for module in (products, market, drops, opportunities, inventory, connectors, automation):
        app.include_router(module.router)

    @app.get("/health")
    def health() -> dict[str, object]:
        return {"status": "ok", "version": VERSION, "simulation_mode": settings.simulation_mode}

    return app


app = create_app()
