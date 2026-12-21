"""Configuración centralizada de ResellBot.

Se lee de variables de entorno (y de un archivo ``.env`` si existe) y se valida al
arrancar. Cualquier valor inválido detiene el arranque con un error claro.
"""

from __future__ import annotations

from dataclasses import fields
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.analysis_config import AnalysisConfig

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Variables de configuración de la aplicación."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        env_nested_delimiter="__",
    )

    database_url: str = Field(default="sqlite:///data/resellbot.db", min_length=1)
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    app_timezone: str = "Europe/Madrid"
    log_level: LogLevel = "INFO"
    simulation_mode: bool = True
    alert_min_score: int = Field(default=60, ge=0, le=100)
    # Se cambia con ANALYSIS__<PARÁMETRO>, p. ej. ANALYSIS__SALES_WINDOW_DAYS=30
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)

    @field_validator("analysis", mode="before")
    @classmethod
    def _known_analysis_parameters(cls, value: object) -> object:
        if isinstance(value, dict):
            unknown = sorted(set(value) - {f.name for f in fields(AnalysisConfig)})
            if unknown:
                raise ValueError(f"Parámetros de análisis desconocidos: {', '.join(unknown)}")
        return value

    @field_validator("telegram_bot_token", "telegram_chat_id", mode="before")
    @classmethod
    def _empty_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("app_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Zona horaria desconocida: {value!r}") from exc
        return value

    @field_validator("database_url")
    @classmethod
    def _supported_database(cls, value: str) -> str:
        if not value.startswith("sqlite"):
            raise ValueError("La versión 1 solo admite SQLite (DATABASE_URL=sqlite:///...)")
        return value

    @model_validator(mode="after")
    def _telegram_complete(self) -> Settings:
        if (self.telegram_bot_token is None) != (self.telegram_chat_id is None):
            raise ValueError(
                "TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID deben definirse juntos o dejarse vacíos"
            )
        return self

    @property
    def telegram_enabled(self) -> bool:
        return self.telegram_bot_token is not None

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)


@lru_cache
def get_settings() -> Settings:
    """Devuelve la configuración validada (se carga una sola vez por proceso)."""
    return Settings()
