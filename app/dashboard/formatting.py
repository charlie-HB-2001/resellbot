"""Conversión entre lo que escribe o lee el usuario y los valores internos.

Aquí no hay fórmulas de negocio: solo formato.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.domain.money import Money, MoneyError, parse_amount

LABELS = {
    # estados de oportunidad
    "watch": "En seguimiento",
    "review": "Para revisar",
    "dismissed": "Descartada",
    "purchased": "Comprada",
    "expired": "Sustituida",
    # confianza
    "low": "Baja",
    "medium": "Media",
    "high": "Alta",
    # lanzamientos
    "rumor": "Rumor",
    "expected": "Esperado",
    "confirmed": "Confirmado",
    "released": "Lanzado",
    # compras y ventas
    "planned": "Planeada",
    "ordered": "Pedida",
    "shipped": "Enviada",
    "received": "Recibida",
    "returned": "Devuelta",
    "cancelled": "Cancelado",
    "listed": "Anunciada",
    "sold_pending": "Vendida, sin completar",
    "completed": "Completada",
    "refunded": "Reembolsada",
    # productos
    "sneakers": "Zapatillas",
    "apparel": "Ropa",
    "collectible": "Coleccionable",
    "other": "Otra",
    # tipo de precio
    "active_listing": "Anuncio activo",
    "completed_sale": "Venta completada",
    "bid": "Puja",
    "ask": "Precio pedido",
    "official_retail": "Precio oficial",
    # condición
    "new": "Nuevo",
    "used": "Usado",
    "unknown": "Desconocida",
    # fuentes
    "official": "Oficial",
    "marketplace": "Marketplace",
    "manual_import": "Entrada manual",
    "demo": "DEMO (ficticio)",
}


def label(value: str | None) -> str:
    return "Desconocido" if value is None else LABELS.get(value, value)


def money(amount_minor: int | None, currency: str) -> str:
    return "Desconocido" if amount_minor is None else str(Money(amount_minor, currency))


def decimal_amount(amount_minor: int | None, currency: str) -> Decimal | None:
    """Importe como número, para tablas que se ordenan, gráficos y archivos CSV."""
    return None if amount_minor is None else Money(amount_minor, currency).to_decimal()


def editable_amount(amount_minor: int, currency: str) -> str:
    """Importe para rellenar un campo de texto, sin moneda ni puntos de miles: ``"1234,50"``."""
    return str(Money(amount_minor, currency).to_decimal()).replace(".", ",")


def _without_thousands(text: str) -> str:
    """Quita los puntos de miles de ``"1.234,50"``. ``"1.234"`` puede ser mil o uno: no se adivina.

    Sin esto, quien escribiera mil euros guardaría uno.
    """
    text = text.strip()
    if re.fullmatch(r"-?\d{1,3}[.,]\d{3}", text):
        plain = re.sub(r"[.,]", "", text)
        raise MoneyError(f"{text!r} es ambiguo. Escríbelo sin separar los miles: {plain}")
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d+", text):
        return text.replace(".", "")
    return text


def amount(text: str, name: str, currency: str = "EUR") -> int:
    """Importe escrito por el usuario (``"12,50"``) en céntimos."""
    if not text.strip():
        raise MoneyError(f"{name}: escribe un importe (0 si no hay)")
    try:
        value = parse_amount(_without_thousands(text), currency)
    except MoneyError as exc:
        raise MoneyError(f"{name}: {exc}") from exc
    if value < 0:
        raise MoneyError(f"{name}: no puede ser negativo")
    return value


def optional_amount(text: str, name: str) -> int | None:
    """Vacío significa desconocido, que no es lo mismo que 0."""
    return amount(text, name) if text.strip() else None


def percent_to_basis_points(text: str, name: str) -> int:
    """``"8,5"`` → 850. Un porcentaje admite dos decimales, igual que el euro."""
    return amount(text, name)


def local_time(value: datetime | None, timezone: ZoneInfo) -> str:
    return "Desconocida" if value is None else f"{value.astimezone(timezone):%d/%m/%Y %H:%M}"


def iso_local(value: datetime | None, timezone: ZoneInfo) -> str:
    """Fecha para un CSV, con su desfase horario; vacía si no se conoce."""
    return "" if value is None else value.astimezone(timezone).isoformat(timespec="minutes")


def local_to_utc(day: date | None, hour: time | None, timezone: ZoneInfo) -> datetime | None:
    if day is None:
        return None
    return datetime.combine(day, hour or time(0), tzinfo=timezone).astimezone(UTC)
