"""Configuración común de pruebas: aísla cada prueba del entorno y de ``.env``."""

from __future__ import annotations

import os

import pytest

from app.config import get_settings

CONFIG_VARS = (
    "DATABASE_URL",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_CHANNEL_ID",
    "TELEGRAM_PUBLIC_CALCULATOR",
    "APP_TIMEZONE",
    "LOG_LEVEL",
    "SIMULATION_MODE",
    "ALERT_MIN_SCORE",
    "ALERT_MAX_PER_HOUR",
    "TELEGRAM_ALLOWED_CHAT_IDS",
    "DASHBOARD_URL",
    "DROP_NOTICE_HOURS",
    "STALE_ORDER_DAYS",
    "DAILY_SUMMARY_TIME",
    "TASK_INTERVALS_MINUTES",
    "CONNECTOR_INTERVALS_MINUTES",
    "DASHBOARD_PASSWORD",
    "GOAT_API_TOKEN",
    "GOAT_TERMS_ACCEPTED",
    "PACKET_API_KEY",
    "PACKET_TERMS_ACCEPTED",
    "STOCKX_API_KEY",
    "STOCKX_CLIENT_ID",
    "STOCKX_CLIENT_SECRET",
    "STOCKX_REDIRECT_URI",
    "STOCKX_TOKEN_FILE",
    "STOCKX_TERMS_ACCEPTED",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    nested = [n for n in os.environ if n.upper().startswith(("ANALYSIS__", "CAPITAL__"))]
    for name in (*CONFIG_VARS, *nested):
        monkeypatch.delenv(name, raising=False)
    # Las pruebas no preguntan a GitHub.
    monkeypatch.setenv("UPDATE_CHECK", "false")
    # Directorio sin .env para que no se lean secretos locales.
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
