"""Errores de los casos de uso, con mensajes pensados para mostrarse al usuario."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.domain.errors import ErrorKind

CLOCK_SKEW = timedelta(minutes=5)
PERSISTENCE_MESSAGE = (
    "No se pudo leer o guardar en la base de datos. No se ha guardado nada; vuelve a intentarlo."
)


class ApplicationError(Exception):
    """Base de los errores esperables."""

    kind = ErrorKind.INVALID_DATA


class NotFoundError(ApplicationError):
    """El registro no existe."""


class ConflictError(ApplicationError):
    """La operación choca con el estado actual (duplicado, sin stock...)."""


class RuleViolation(ApplicationError):
    """Los datos no cumplen una regla de negocio."""


def classify_error(exc: BaseException) -> ErrorKind:
    """Categoría de un error; los propios la declaran en ``kind``."""
    kind = getattr(exc, "kind", None)
    if isinstance(kind, ErrorKind):
        return kind
    if isinstance(exc, SQLAlchemyError):
        return ErrorKind.PERSISTENCE
    if isinstance(exc, ConnectionError | TimeoutError):
        return ErrorKind.CONNECTION
    return ErrorKind.UNEXPECTED


def get_or_fail[T](session: Session, model: type[T], record_id: int, label: str) -> T:
    record = session.get(model, record_id)
    if record is None:
        raise NotFoundError(f"No existe {label} con id {record_id}")
    return record


def clean_text(value: str | None) -> str | None:
    """Compacta espacios; un texto vacío equivale a desconocido (``None``)."""
    return (" ".join(value.split()) or None) if value is not None else None


def require_text(value: str | None, label: str) -> str:
    text = clean_text(value)
    if text is None:
        raise RuleViolation(f"{label} no puede estar vacío")
    return text


def require_amounts(**amounts: int) -> None:
    for name, value in amounts.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise RuleViolation(f"{name} debe ser un entero en céntimos mayor o igual que 0")


def require_not_future(label: str, value: datetime | None, now: datetime | None = None) -> None:
    if value is None:
        return
    if value.tzinfo is None:
        raise RuleViolation(f"{label} debe incluir zona horaria")
    if value > (now or datetime.now(UTC)) + CLOCK_SKEW:
        raise RuleViolation(f"{label} no puede estar en el futuro")


def check_url(url: str | None) -> None:
    if url is not None and (
        urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc
    ):
        raise RuleViolation("La URL debe empezar por http:// o https://")


def check_changes(
    changes: Mapping[str, Any], allowed: Iterable[str], not_null: Iterable[str]
) -> None:
    """Valida un cambio parcial: solo campos conocidos y sin vaciar los obligatorios."""
    unknown = set(changes) - set(allowed)
    if unknown:
        raise RuleViolation(f"Campos no modificables: {', '.join(sorted(unknown))}")
    for name in not_null:
        if name in changes and changes[name] is None:
            raise RuleViolation(f"{name} no puede quedar vacío")
