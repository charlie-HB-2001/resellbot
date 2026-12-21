"""Configuración común de pruebas: aísla cada prueba del entorno y de ``.env``."""

from __future__ import annotations

import os

import pytest

from app.config import get_settings

CONFIG_VARS = (
    "DATABASE_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "APP_TIMEZONE",
    "LOG_LEVEL",
    "SIMULATION_MODE",
    "ALERT_MIN_SCORE",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in (*CONFIG_VARS, *(n for n in os.environ if n.upper().startswith("ANALYSIS__"))):
        monkeypatch.delenv(name, raising=False)
    # Directorio sin .env para que no se lean secretos locales.
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
