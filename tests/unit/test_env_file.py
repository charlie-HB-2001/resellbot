"""Editar .env sin perder nada ni dejar claves a la vista."""

from pathlib import Path

import pytest
from dotenv import dotenv_values

from app.application.settings_editor import SettingsWatch, save_settings
from app.config import get_settings
from app.infrastructure.env_file import update_env_file


@pytest.fixture
def env() -> Path:
    path = Path(".env")
    path.write_text(
        "# Mi nota\nAPP_TIMEZONE=Europe/Madrid\n\n# PACKET_API_KEY=\nLOG_LEVEL=INFO\n",
        encoding="utf-8",
    )
    return path


def test_keeps_comments_and_uses_the_example_line(env: Path) -> None:
    update_env_file(env, {"PACKET_API_KEY": "abc", "ALERT_MIN_SCORE": "70"})
    assert env.read_text(encoding="utf-8") == (
        "# Mi nota\nAPP_TIMEZONE=Europe/Madrid\n\nPACKET_API_KEY=abc\nLOG_LEVEL=INFO\n"
        "ALERT_MIN_SCORE=70\n"
    )


@pytest.mark.parametrize(
    "value",
    ["", "a b", "a#b", " # x", "it's", '"x"', "back\\slash", "ñ=ü", "$HOME", "123:AbC-_", "a\\'b"],
)
def test_any_visible_value_survives(env: Path, value: str) -> None:
    update_env_file(env, {"PACKET_API_KEY": value})
    assert dotenv_values(env)["PACKET_API_KEY"] == value
    assert dotenv_values(env)["LOG_LEVEL"] == "INFO"


@pytest.mark.parametrize("value", ["a\nDATABASE_URL=x", "a\rb", "a\x00b", "${LOG_LEVEL}"])
def test_dangerous_values_change_nothing(env: Path, value: str) -> None:
    before = env.read_bytes()
    with pytest.raises(ValueError) as error:
        update_env_file(env, {"PACKET_API_KEY": value})
    assert value not in str(error.value)
    assert env.read_bytes() == before
    assert [p.name for p in Path().iterdir()] == [".env"]


def test_repeated_lines_and_windows_files(env: Path) -> None:
    env.write_bytes("\ufeffLOG_LEVEL=INFO\r\nlog_level=DEBUG\r\nAPP_TIMEZONE=UTC\r\n".encode())
    update_env_file(env, {"LOG_LEVEL": "ERROR"})
    assert env.read_text(encoding="utf-8") == "LOG_LEVEL=ERROR\nAPP_TIMEZONE=UTC\n"


def test_saved_settings_are_used_at_once() -> None:
    assert get_settings().packet_api_key is None
    save_settings({"PACKET_API_KEY": "  clave ", "PACKET_TERMS_ACCEPTED": "true"})
    assert get_settings().packet_api_key.get_secret_value() == "clave"
    save_settings({"PACKET_API_KEY": ""})
    assert get_settings().packet_api_key is None


def test_invalid_settings_are_not_saved_nor_shown(env: Path) -> None:
    before = env.read_bytes()
    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID") as error:
        save_settings({"TELEGRAM_BOT_TOKEN": "123:secreto"})
    assert "secreto" not in str(error.value)
    with pytest.raises(ValueError, match="falta STOCKX_CLIENT_ID"):
        save_settings({"STOCKX_API_KEY": "secreto"})
    with pytest.raises(ValueError, match="No se puede cambiar"):
        save_settings({"DATABASE_URL": "sqlite:///otra.db"})
    assert env.read_bytes() == before


def test_system_variables_win(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PACKET_API_KEY", "fija")
    with pytest.raises(ValueError, match="variable de entorno"):
        save_settings({"PACKET_API_KEY": "otra"})


def test_watch_reports_each_valid_change_once(env: Path) -> None:
    watch = SettingsWatch()
    assert not watch.changed()
    save_settings({"ALERT_MIN_SCORE": "80"})
    assert watch.changed() and not watch.changed()
    env.write_text("ALERT_MIN_SCORE=mil\n", encoding="utf-8")
    assert not watch.changed()  # sigue con la anterior
    env.write_text("ALERT_MIN_SCORE=10\n", encoding="utf-8")
    assert watch.changed()
    env.unlink()
    assert not watch.changed()
