"""Configuración centralizada de ResellBot.

Se lee de variables de entorno (y de un archivo ``.env`` si existe) y se valida al
arrancar. Cualquier valor inválido detiene el arranque con un error claro.
"""

from __future__ import annotations

from dataclasses import fields
from datetime import time, timedelta
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, PositiveInt, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.analysis_config import AnalysisConfig
from app.domain.capital import CapitalLimits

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
    # Chats que pueden dar órdenes al bot, separados por comas; vacío = TELEGRAM_CHAT_ID
    telegram_allowed_chat_ids: str = ""
    alert_max_per_hour: int = Field(default=10, ge=1, le=100)
    # Dirección pública del panel para el botón «Ver ficha»
    dashboard_url: str | None = None
    drop_notice_hours: int = Field(default=24, ge=1, le=24 * 30)
    stale_order_days: int = Field(default=10, ge=1, le=365)
    daily_summary_time: time = time(9)
    # JSON, p. ej. {"send_alerts": 5}. Ver docs/AUTOMATIZACION.md
    task_intervals_minutes: dict[str, PositiveInt] = Field(default_factory=dict)
    connector_intervals_minutes: dict[str, PositiveInt] = Field(default_factory=dict)
    # Se cambia con CAPITAL__<LÍMITE>, en céntimos, p. ej. CAPITAL__TOTAL_BUDGET_MINOR=100000
    capital: CapitalLimits = Field(default_factory=CapitalLimits)

    @field_validator("analysis", mode="before")
    @classmethod
    def _known_analysis_parameters(cls, value: object) -> object:
        if isinstance(value, dict):
            unknown = sorted(set(value) - {f.name for f in fields(AnalysisConfig)})
            if unknown:
                raise ValueError(f"Parámetros de análisis desconocidos: {', '.join(unknown)}")
        return value

    @field_validator("capital", mode="before")
    @classmethod
    def _known_limits(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        unknown = sorted(set(value) - {f.name for f in fields(CapitalLimits)})
        if unknown:
            raise ValueError(f"Límites de capital desconocidos: {', '.join(unknown)}")
        # Un límite vacío equivale a no configurarlo.
        return {k: v for k, v in value.items() if not isinstance(v, str) or v.strip()}

    @field_validator("dashboard_url")
    @classmethod
    def _valid_dashboard_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("DASHBOARD_URL debe empezar por http:// o https://")
        return value

    @field_validator("telegram_allowed_chat_ids")
    @classmethod
    def _numeric_chat_ids(cls, value: str) -> str:
        for item in filter(None, (part.strip() for part in value.split(","))):
            if not item.lstrip("-").isdigit():
                raise ValueError(
                    "TELEGRAM_ALLOWED_CHAT_IDS solo admite números separados por comas"
                )
        return value

    @field_validator("telegram_bot_token", "telegram_chat_id", "dashboard_url", mode="before")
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
        # Sin token la aplicación funciona sin Telegram, aunque haya un chat configurado.
        if self.telegram_bot_token is not None and self.telegram_chat_id is None:
            raise ValueError("TELEGRAM_BOT_TOKEN necesita también TELEGRAM_CHAT_ID")
        return self

    @property
    def telegram_enabled(self) -> bool:
        return self.telegram_bot_token is not None

    @property
    def allowed_chat_ids(self) -> frozenset[str]:
        listed = {part.strip() for part in self.telegram_allowed_chat_ids.split(",")} - {""}
        return frozenset(listed or {self.telegram_chat_id} - {None})

    @property
    def drop_notice(self) -> timedelta:
        return timedelta(hours=self.drop_notice_hours)

    @property
    def stale_order(self) -> timedelta:
        return timedelta(days=self.stale_order_days)

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)


@lru_cache
def get_settings() -> Settings:
    """Devuelve la configuración validada (se carga una sola vez por proceso)."""
    return Settings()
