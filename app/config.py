"""Configuración centralizada de ResellBot.

Se lee de variables de entorno (y de un archivo ``.env`` si existe) y se valida al
arrancar. Cualquier valor inválido detiene el arranque con un error claro.
"""

from __future__ import annotations

import re
from dataclasses import fields
from datetime import time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, PositiveInt, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.analysis_config import AnalysisConfig
from app.domain.capital import PROJECT_BUDGET, CapitalLimits

MIN_PASSWORD_LENGTH = 12
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Variables de configuración de la aplicación."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # Un error de validación no debe mostrar el valor: puede ser un token.
        hide_input_in_errors=True,
        env_nested_delimiter="__",
    )

    database_url: str = Field(default="sqlite:///data/resellbot.db", min_length=1)
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    # Canal donde publicar fichas con un botón: «@nombre» o su número, que empieza por -100
    telegram_channel_id: str | None = None
    # Quien no está autorizado puede pedirle cuentas al bot, sin ver nada del usuario
    telegram_public_calculator: bool = False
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
    # Copias diarias que se conservan en data/backups/diarias
    backup_keep: int = Field(default=14, ge=1, le=365)
    # Otra carpeta donde dejar también cada copia: OneDrive, un disco externo...
    backup_folder: str | None = None
    # El panel de este equipo pregunta a GitHub si hay una versión nueva
    update_check: bool = True
    # JSON, p. ej. {"send_alerts": 5}. Ver docs/AUTOMATIZACION.md
    task_intervals_minutes: dict[str, PositiveInt] = Field(default_factory=dict)
    connector_intervals_minutes: dict[str, PositiveInt] = Field(default_factory=dict)
    # Se cambia con CAPITAL__<LÍMITE>, en céntimos, p. ej. CAPITAL__TOTAL_BUDGET_MINOR=100000
    # Sin presupuesto ni reserva configurados se aplica el del proyecto (documento 06).
    capital: CapitalLimits = PROJECT_BUDGET
    # StockX (opcional): docs/STOCKX.md. O todas las credenciales o ninguna.
    stockx_api_key: SecretStr | None = None
    stockx_client_id: str | None = None
    stockx_client_secret: SecretStr | None = None
    stockx_redirect_uri: str | None = None
    stockx_token_file: str = Field(default="data/stockx_token.json", min_length=1)
    # El usuario confirma que StockX aprobó su acceso y que sus condiciones permiten este uso
    stockx_terms_accepted: bool = False
    # GOAT (opcional): token de la API de alias. Ver docs/GOAT.md
    goat_api_token: SecretStr | None = None
    # El usuario confirma que alias le permite este uso y guardar los precios
    goat_terms_accepted: bool = False
    # Packet (opcional): respaldo de StockX y GOAT. Ver docs/PACKET.md
    packet_api_key: SecretStr | None = None
    # El usuario confirma que las condiciones de Packet le permiten guardar sus datos
    packet_terms_accepted: bool = False
    # Si se define, el panel la pide antes de mostrar nada
    dashboard_password: SecretStr | None = None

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
        if not {"total_budget_minor", "reserve_minor"} & set(value):
            value = {
                "total_budget_minor": PROJECT_BUDGET.total_budget_minor,
                "reserve_minor": PROJECT_BUDGET.reserve_minor,
                **value,
            }
        # Un límite escrito y vacío quiere decir «sin límite».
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

    @field_validator("telegram_channel_id")
    @classmethod
    def _valid_channel(cls, value: str | None) -> str | None:
        if value is None:
            return None
        channel = value.strip()
        if not re.fullmatch(r"@[A-Za-z]\w{3,31}|-100\d{5,}", channel, re.ASCII):
            raise ValueError(
                "El canal se escribe como @nombre o con su número, que empieza por -100"
            )
        return channel

    @field_validator("dashboard_password")
    @classmethod
    def _strong_password(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_PASSWORD_LENGTH:
            raise ValueError(
                f"DASHBOARD_PASSWORD debe tener al menos {MIN_PASSWORD_LENGTH} caracteres"
            )
        return value

    @field_validator(
        "telegram_bot_token",
        "telegram_chat_id",
        "telegram_channel_id",
        "dashboard_url",
        "dashboard_password",
        "goat_api_token",
        "packet_api_key",
        "stockx_api_key",
        "stockx_client_id",
        "stockx_client_secret",
        "stockx_redirect_uri",
        "backup_folder",
        mode="before",
    )
    @classmethod
    def _empty_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("backup_folder")
    @classmethod
    def _full_path(cls, value: str | None) -> str | None:
        if value is not None and not Path(value).is_absolute():
            raise ValueError("Escribe la ruta completa de la carpeta de copias")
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

    @model_validator(mode="after")
    def _stockx_complete(self) -> Settings:
        names = ("api_key", "client_id", "client_secret", "redirect_uri")
        missing = [n for n in names if getattr(self, f"stockx_{n}") is None]
        if missing and len(missing) < len(names):
            listed = ", ".join(f"STOCKX_{n.upper()}" for n in missing)
            raise ValueError(f"Configuración de StockX incompleta: falta {listed}")
        return self

    @property
    def stockx_configured(self) -> bool:
        return self.stockx_api_key is not None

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
