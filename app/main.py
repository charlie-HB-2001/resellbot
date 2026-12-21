"""Punto de entrada de la API local."""

from __future__ import annotations

import logging

from fastapi import FastAPI

from app.config import get_settings


def create_app() -> FastAPI:
    """Crea la aplicación validando la configuración al arrancar."""
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    app = FastAPI(title="ResellBot", version="0.1.0")

    @app.get("/health")
    def health() -> dict[str, object]:
        return {"status": "ok", "simulation_mode": settings.simulation_mode}

    return app


app = create_app()
