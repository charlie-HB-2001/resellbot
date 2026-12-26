"""Contrato común de las fuentes de mercado.

Un conector solo lee datos autorizados y los devuelve normalizados
(``ObservationInput``). No guarda nada, no puntúa y no compra.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.domain.errors import ErrorKind
from app.domain.models import ObservationInput, SourceType


class ConnectorError(RuntimeError):
    """Fallo esperado de una fuente. ``kind`` decide cómo se reacciona."""

    kind = ErrorKind.CONNECTION

    def __init__(self, message: str = "", *, kind: ErrorKind | None = None) -> None:
        super().__init__(message)
        if kind is not None:
            self.kind = kind


# Un modelo muy conocido (Nike Dunk Low Panda): sirve para probar una conexión.
KNOWN_SKU = "DD1391-100"


class PermissionDeniedError(ConnectorError):
    """La fuente rechaza el acceso o la credencial. No se vuelve a intentar solo."""

    kind = ErrorKind.PERMISSION


class RateLimitError(ConnectorError):
    """La fuente pide esperar antes de la siguiente consulta."""

    kind = ErrorKind.RATE_LIMIT

    def __init__(self, message: str = "", *, retry_after: timedelta | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class SourcePolicy:
    """Ficha obligatoria de una fuente (doc 04, §2). Ver ``docs/FUENTES.md``."""

    documentation: str  # dónde se describen la fuente y sus condiciones
    authentication: str
    allowed_data: str
    rate_limits: str
    cost: str
    attribution: str
    retention: str
    on_error: str

    def __post_init__(self) -> None:
        empty = [name for name in self.__dataclass_fields__ if not getattr(self, name).strip()]
        if empty:
            raise ValueError(f"Ficha de la fuente incompleta: {', '.join(empty)}")


@dataclass(frozen=True, slots=True)
class ConnectorInfo:
    """Identidad y permisos de una fuente.

    ``permission_verified`` debe ser ``True`` solo si se han revisado las
    condiciones de uso; con ``False`` el conector no se ejecuta.
    """

    key: str
    source_name: str
    source_type: SourceType
    access_method: str
    permission_verified: bool
    permission_note: str
    min_interval: timedelta
    policy: SourcePolicy
    terms_url: str | None = None
    # Si sus condiciones prohíben archivar sus datos: al llegar un precio se borra el anterior,
    # y ninguno dura más que este plazo. ``None`` conserva el historial.
    max_retention: timedelta | None = None
    # Solo se le pregunta por las tallas sin precio reciente de StockX o GOAT.
    is_backup: bool = False
    # Pregunta talla a talla: sin tallas no la llama, y se puede consultar un producto suelto.
    by_variant: bool = False
    # También puede dar el precio del momento, más caro. Solo a petición del usuario.
    offers_live: bool = False


@dataclass(frozen=True, slots=True)
class Availability:
    available: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CatalogVariant:
    """Variante propia de la que se quieren precios."""

    variant_id: int
    brand: str
    product_name: str
    sku: str
    size: str


@dataclass(frozen=True, slots=True)
class FetchScope:
    """Alcance de una consulta. ``skus=None`` significa sin filtro de SKU.

    ``variants`` son las variantes registradas: las fuentes con catálogo propio solo
    preguntan por ellas.
    """

    skus: frozenset[str] | None = None
    since: datetime | None = None
    limit: int = 500
    variants: tuple[CatalogVariant, ...] = ()
    live: bool = False
    # Identificador de cada SKU en la fuente, si ya se conoce: ahorra buscarlo.
    references: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.limit < 1:
            raise ValueError("limit debe ser al menos 1")

    def includes(self, observation: ObservationInput) -> bool:
        return (self.skus is None or observation.sku in self.skus) and (
            self.since is None or observation.observed_at >= self.since
        )


@dataclass(frozen=True, slots=True)
class RowError:
    row_number: int  # posición en el origen (en CSV, línea del archivo; la cabecera es la 1)
    reasons: tuple[str, ...]
    kind: ErrorKind = ErrorKind.INVALID_DATA


@dataclass(slots=True)
class FetchResult:
    """Observaciones normalizadas y filas rechazadas, sin descartes silenciosos."""

    rows: list[tuple[int, ObservationInput]] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    # Identificadores que recordar por SKU; ``None``, los que ya no valen.
    references: dict[str, str | None] = field(default_factory=dict)


class MarketConnector(ABC):
    """Interfaz que implementa toda fuente de mercado."""

    # Las que cobra la fuente, desde que se creó el conector: normales y en directo.
    paid_queries = 0
    paid_live_queries = 0

    @property
    @abstractmethod
    def info(self) -> ConnectorInfo:
        """Identificador, permisos, método de acceso y límite de frecuencia."""

    @abstractmethod
    def availability(self) -> Availability:
        """Indica si puede consultarse ahora. No debe lanzar excepciones."""

    def check(self) -> None:
        """Prueba la credencial con una sola consulta, o lanza ``ConnectorError``."""
        raise ConnectorError("Esta fuente no tiene nada que probar")

    @abstractmethod
    def fetch(self, scope: FetchScope) -> FetchResult:
        """Obtiene observaciones dentro del alcance o lanza ``ConnectorError``."""
