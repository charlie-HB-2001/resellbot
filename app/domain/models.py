"""Valores permitidos y reglas puras sobre las entidades del dominio.

Las enumeraciones se guardan como texto en la base de datos; aquí se define
qué valores son válidos y qué significan. Este módulo no depende de SQLAlchemy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Category(StrEnum):
    SNEAKERS = "sneakers"
    APPAREL = "apparel"
    COLLECTIBLE = "collectible"
    OTHER = "other"


class ReleaseStatus(StrEnum):
    RUMOR = "rumor"
    EXPECTED = "expected"
    CONFIRMED = "confirmed"
    RELEASED = "released"
    CANCELLED = "cancelled"


class SourceType(StrEnum):
    OFFICIAL = "official"
    MARKETPLACE = "marketplace"
    MANUAL_IMPORT = "manual_import"
    DEMO = "demo"


class ObservationType(StrEnum):
    ACTIVE_LISTING = "active_listing"
    COMPLETED_SALE = "completed_sale"
    BID = "bid"
    ASK = "ask"
    OFFICIAL_RETAIL = "official_retail"


class WatchDirection(StrEnum):
    """Hacia dónde tiene que ir un precio vigilado para avisar."""

    BELOW = "below"  # para comprar
    ABOVE = "above"  # para vender


class Condition(StrEnum):
    NEW = "new"
    USED = "used"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Recommendation(StrEnum):
    """Resultado del análisis: un filtro operativo, no una probabilidad de éxito."""

    REVIEW = "review"
    WATCH = "watch"
    DISCARD = "discard"
    INSUFFICIENT_DATA = "insufficient_data"


class OpportunityStatus(StrEnum):
    WATCH = "watch"
    REVIEW = "review"
    DISMISSED = "dismissed"
    PURCHASED = "purchased"
    EXPIRED = "expired"


class PurchaseStatus(StrEnum):
    PLANNED = "planned"
    ORDERED = "ordered"
    SHIPPED = "shipped"
    RECEIVED = "received"
    CANCELLED = "cancelled"
    RETURNED = "returned"


class SaleStatus(StrEnum):
    LISTED = "listed"
    SOLD_PENDING = "sold_pending"
    COMPLETED = "completed"
    REFUNDED = "refunded"
    CANCELLED = "cancelled"


def is_confirmed_release(status: ReleaseStatus) -> bool:
    """Un lanzamiento solo cuenta como confirmado si lo está o ya salió.

    Un rumor o una fecha esperada nunca deben presentarse como confirmados.
    """
    return status in (ReleaseStatus.CONFIRMED, ReleaseStatus.RELEASED)


def is_actual_sale_price(observation_type: ObservationType) -> bool:
    """Solo una venta completada es un precio de venta real.

    Un anuncio activo, una puja o un ask son precios pedidos u ofrecidos, no
    precios a los que se haya vendido nada.
    """
    return observation_type is ObservationType.COMPLETED_SALE


def is_realized_sale(status: SaleStatus, settled_at: datetime | None) -> bool:
    """Una venta solo es ingreso realizado si está completada y liquidada."""
    return status is SaleStatus.COMPLETED and settled_at is not None


class SizeError(ValueError):
    """Talla vacía o ambigua."""


_SIZE_SYSTEMS = ("EU", "US", "UK", "JP", "CM")
_ALPHA_SIZES = {"XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "ONE SIZE"}
_NUMERIC = re.compile(r"^\d{1,2}(\.\d|\s?1/[23]|\s?2/3)?$")


def normalize_size(raw: str) -> str:
    """Normaliza una talla conservando su sistema (``"eu  42"`` → ``"EU 42"``).

    Una talla numérica sin sistema (``"42"``) se rechaza: no se puede saber si
    es EU, US o UK y no se asume ninguna equivalencia. Se aceptan sufijos de
    género o región (``"US 9 W"``) tal cual.
    """
    text = " ".join(raw.replace(",", ".").split()).upper() if isinstance(raw, str) else ""
    if not text:
        raise SizeError("Talla vacía")
    if text in _ALPHA_SIZES:
        return text
    system, _, rest = text.partition(" ")
    if system in _SIZE_SYSTEMS and rest:
        return f"{system} {rest}"
    if _NUMERIC.match(text):
        raise SizeError(f"Talla {raw!r} sin sistema de tallaje (usa p. ej. 'EU {text}')")
    raise SizeError(f"Talla no reconocida: {raw!r}")


def size_in_system(raw: str, system: str) -> str:
    """La talla con el sistema elegido (``"42"`` y ``"EU"`` → ``"EU 42"``, ``"9"`` y ``"US M"`` →
    ``"US 9 M"``). Si ya lo lleva escrito, o es de letras, el elegido no cuenta.
    """
    text = " ".join(raw.replace(",", ".").split())
    if not _NUMERIC.match(text):
        return normalize_size(raw)
    name, _, gender = system.partition(" ")
    return normalize_size(f"{name} {text} {gender}")


@dataclass(frozen=True, slots=True)
class ObservationInput:
    """Observación de mercado normalizada, independiente de la fuente.

    Es lo que entrega cualquier conector (CSV, demo o real) a la capa de
    aplicación. Los campos opcionales a ``None`` significan "desconocido".
    ``variant_id`` empareja directamente con una variante ya registrada.
    """

    brand: str
    product_name: str
    sku: str | None
    size: str
    source: str
    observed_at: datetime
    price_minor: int
    currency: str
    observation_type: ObservationType
    condition: Condition
    source_reference: str | None
    region: str | None = None
    sample_size: int | None = None
    variant_id: int | None = None


class TaskStatus(StrEnum):
    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"


class NotificationStatus(StrEnum):
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


class RecordType(StrEnum):
    PURCHASE = "purchase"
    SALE = "sale"


class ChangeKind(StrEnum):
    STATUS = "status"
    CORRECTION = "correction"
    LIMIT_OVERRIDE = "limit_override"


class HypotheticalDecision(StrEnum):
    """Lo que el usuario habría hecho; solo en modo simulación."""

    BUY = "buy"
    SKIP = "skip"
