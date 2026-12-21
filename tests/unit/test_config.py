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


def test_missing_token_only_disables_telegram(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    assert Settings().telegram_enabled is False


def test_allowed_chats_default_to_the_alert_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().allowed_chat_ids == frozenset()
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    assert Settings().allowed_chat_ids == {"123"}
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "7, -8")
    assert Settings().allowed_chat_ids == {"7", "-8"}


def test_capital_limits_are_read_and_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "100000")
    monkeypatch.setenv("CAPITAL__MIN_CONFIDENCE", "medium")
    monkeypatch.setenv("CAPITAL__MAX_COMMITTED_MINOR", "")
    limits = Settings().capital
    assert (limits.total_budget_minor, limits.max_committed_minor) == (100000, None)
    assert limits.min_confidence == "medium"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CAPITAL__TOTAL_BUDGET_MINOR", "-1"),
        ("CAPITAL__PRESUPUESTO", "1"),
        ("TASK_INTERVALS_MINUTES", '{"send_alerts": 0}'),
        ("TELEGRAM_ALLOWED_CHAT_IDS", "@usuario"),
        ("DASHBOARD_URL", "javascript:alert(1)"),
    ],
)
def test_invalid_automation_settings(monkeypatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_project_budget_applies_unless_the_user_sets_one(monkeypatch) -> None:
    limits = Settings().capital
    assert (limits.total_budget_minor, limits.reserve_minor) == (50000, 20000)
    monkeypatch.setenv("CAPITAL__MAX_UNITS_PER_PRODUCT", "3")
    limits = Settings().capital
    assert (limits.total_budget_minor, limits.max_units_per_product) == (50000, 3)
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "15000")
    limits = Settings().capital
    assert (limits.total_budget_minor, limits.reserve_minor) == (15000, 0)
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "")
    assert Settings().capital.total_budget_minor is None


def test_dashboard_password_is_optional_but_not_short(monkeypatch) -> None:
    monkeypatch.setenv("DASHBOARD_PASSWORD", "")
    assert Settings().dashboard_password is None
    monkeypatch.setenv("DASHBOARD_PASSWORD", "corta")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "corta" not in str(error.value)


def test_configuration_errors_never_show_the_token(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:token-secreto")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "token-secreto" not in str(error.value) and "TELEGRAM_CHAT_ID" in str(error.value)
