from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_defaults_are_valid_and_safe() -> None:
    settings = Settings()
    assert settings.database_url.startswith("sqlite")
    assert settings.simulation_mode is True
    assert settings.telegram_enabled is False
    assert settings.timezone.key == "Europe/Madrid"


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_TIMEZONE", "UTC")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-ficticio")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    settings = Settings()
    assert settings.app_timezone == "UTC"
    assert settings.log_level == "DEBUG"
    assert settings.telegram_enabled is True
    assert "token-ficticio" not in repr(settings)


def test_empty_telegram_values_mean_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", " ")
    assert Settings().telegram_enabled is False


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("APP_TIMEZONE", "Marte/Olympus"),
        ("LOG_LEVEL", "VERBOSE"),
        ("DATABASE_URL", "postgresql://localhost/db"),
        ("SIMULATION_MODE", "quizas"),
    ],
)
def test_invalid_values_fail_at_startup(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_telegram_token_requires_chat_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token-ficticio")
    with pytest.raises(ValidationError):
        Settings()


def test_analysis_parameters_come_from_one_place(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().analysis.sales_window_days == 60
    monkeypatch.setenv("ANALYSIS__SALES_WINDOW_DAYS", "45")
    assert Settings().analysis.sales_window_days == 45


@pytest.mark.parametrize(
    ("name", "value"),
    [("SALES_WINDOW_DAYS", "muchos"), ("MARGIN_POINTS", "50"), ("VENTANA", "30")],
)
def test_invalid_analysis_parameters(monkeypatch, name: str, value: str) -> None:
    monkeypatch.setenv(f"ANALYSIS__{name}", value)
    with pytest.raises(ValidationError):
        Settings()
