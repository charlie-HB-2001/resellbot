"""Clasificación de los errores (documento 06, §4)."""

from __future__ import annotations

from enum import StrEnum


class ErrorKind(StrEnum):
    CONFIGURATION = "configuration"
    CONNECTION = "connection"
    PERMISSION = "permission"
    RATE_LIMIT = "rate_limit"
    INVALID_DATA = "invalid_data"
    PRODUCT_MISMATCH = "product_mismatch"
    PERSISTENCE = "persistence"
    NOTIFICATION = "notification"
    UNEXPECTED = "unexpected"


ERROR_LABELS = {
    ErrorKind.CONFIGURATION: "Configuración",
    ErrorKind.CONNECTION: "Conexión",
    ErrorKind.PERMISSION: "Permiso o autorización",
    ErrorKind.RATE_LIMIT: "Límite de frecuencia",
    ErrorKind.INVALID_DATA: "Datos inválidos",
    ErrorKind.PRODUCT_MISMATCH: "Producto incompatible",
    ErrorKind.PERSISTENCE: "Base de datos",
    ErrorKind.NOTIFICATION: "Notificación",
    ErrorKind.UNEXPECTED: "Inesperado",
}


def error_label(kind: str | None) -> str:
    return "Sin clasificar" if kind is None else ERROR_LABELS[ErrorKind(kind)]
