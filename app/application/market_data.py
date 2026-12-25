"""Casos de uso de datos de mercado: registrar e importar observaciones.

Las observaciones solo se añaden; nunca se sobrescriben. El "precio actual"
es simplemente la observación más reciente, y las anteriores quedan como
historial.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.application.errors import (
    RuleViolation,
    clean_text,
    get_or_fail,
    require_not_future,
    require_text,
)
from app.application.products import get_variant
from app.domain.errors import ErrorKind, error_label
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.money import MoneyError, validate_currency
from app.domain.pricing import normalize_region
from app.infrastructure.connectors.base import FetchResult, RowError
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant

MAX_REASON = 200


class ImportRowRejected(ValueError):
    """Una observación no puede guardarse (duplicada o incoherente)."""

    kind = ErrorKind.INVALID_DATA


class AlreadyRecorded(ImportRowRejected):
    """Ya hay una observación idéntica, contada o descartada."""


class DuplicateObservation(RuleViolation):
    """El precio escrito a mano ya estaba guardado."""


class ProductMismatch(ImportRowRejected):
    """La observación contradice un producto ya registrado."""

    kind = ErrorKind.PRODUCT_MISMATCH


@dataclass(slots=True)
class ImportReport:
    """Resumen de una importación: qué entró, qué no y por qué."""

    imported: int = 0
    rejected: list[RowError] = field(default_factory=list)
    created_products: int = 0
    created_variants: int = 0
    created_sources: list[str] = field(default_factory=list)
    already_saved: int = 0  # la fuente las repite en cada consulta
    expired: int = 0  # borradas porque la fuente no permite archivarlas

    @property
    def total_rows(self) -> int:
        return self.imported + len(self.rejected)

    def summary(self) -> str:
        lines = [
            f"Filas procesadas: {self.total_rows}",
            f"Importadas: {self.imported}",
            f"Rechazadas: {len(self.rejected)}",
        ]
        if self.created_sources:
            lines.append("Fuentes nuevas (tipo manual_import): " + ", ".join(self.created_sources))
        for error in sorted(self.rejected, key=lambda e: e.row_number):
            detail = "; ".join(error.reasons)
            lines.append(f"  Fila {error.row_number} ({error_label(error.kind)}): {detail}")
        return "\n".join(lines)


def _get_or_create_source(session: Session, name: str, report: ImportReport) -> Source:
    source = session.scalar(select(Source).where(func.lower(Source.name) == name.lower()))
    if source is None:
        source = Source(name=name, source_type=SourceType.MANUAL_IMPORT.value, enabled=True)
        session.add(source)
        session.flush()
        report.created_sources.append(name)
    return source


def _get_or_create_variant(
    session: Session, obs: ObservationInput, report: ImportReport
) -> Variant:
    if obs.variant_id is not None:
        return get_variant(session, obs.variant_id)
    if obs.sku:
        owners = session.scalars(select(Variant).join(Product).where(Variant.sku == obs.sku)).all()
        foreign = [
            v
            for v in owners
            if (v.product.brand.lower(), v.product.name.lower())
            != (obs.brand.lower(), obs.product_name.lower())
        ]
        if foreign:
            p = foreign[0].product
            raise ProductMismatch(
                f"el SKU {obs.sku} ya pertenece a otro producto ({p.brand} {p.name})"
            )

    product = session.scalar(
        select(Product).where(
            func.lower(Product.brand) == obs.brand.lower(),
            func.lower(Product.name) == obs.product_name.lower(),
        )
    )
    if product is None:
        product = Product(brand=obs.brand, name=obs.product_name)
        session.add(product)
        session.flush()
        report.created_products += 1

    sku_filter = Variant.sku == obs.sku if obs.sku else Variant.sku.is_(None)
    variant = session.scalar(
        select(Variant).where(
            Variant.product_id == product.id, Variant.size == obs.size, sku_filter
        )
    )
    if variant is None:
        variant = Variant(product_id=product.id, sku=obs.sku, size=obs.size)
        session.add(variant)
        session.flush()
        report.created_variants += 1
    return variant


def find_duplicate(
    session: Session, variant_id: int, source_id: int, obs: ObservationInput
) -> MarketObservation | None:
    """Busca una observación equivalente ya guardada.

    Se considera duplicada si coinciden variante, fuente, momento, tipo,
    condición, precio, moneda, región y referencia de la fuente.
    """
    reference = (
        MarketObservation.source_reference == obs.source_reference
        if obs.source_reference
        else MarketObservation.source_reference.is_(None)
    )
    return session.scalar(
        select(MarketObservation).where(
            MarketObservation.variant_id == variant_id,
            MarketObservation.source_id == source_id,
            MarketObservation.observed_at == obs.observed_at,
            MarketObservation.observation_type == obs.observation_type.value,
            MarketObservation.condition == obs.condition.value,
            MarketObservation.price_minor == obs.price_minor,
            MarketObservation.currency == obs.currency,
            MarketObservation.region.is_not_distinct_from(normalize_region(obs.region)),
            reference,
        )
    )


def event_key(variant_id: int, source_id: int, obs: ObservationInput) -> str:
    """Huella de un evento de mercado: fuente, referencia, variante, fecha y contenido.

    El precio forma parte de ella: dos ventas distintas pueden compartir enlace y día.
    """
    parts = [
        source_id,
        obs.source_reference or None,
        variant_id,
        obs.observed_at.astimezone(UTC).isoformat(),
        obs.observation_type.value,
        obs.condition.value,
        obs.price_minor,
        obs.currency,
        normalize_region(obs.region),
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def record_observation(
    session: Session, obs: ObservationInput, report: ImportReport | None = None
) -> MarketObservation:
    """Guarda una observación nueva sin modificar las existentes.

    Las observaciones manuales se guardan como no verificadas.
    """
    report = report if report is not None else ImportReport()
    if obs.price_minor <= 0:
        raise ImportRowRejected("el precio debe ser positivo")
    if obs.sample_size is not None and obs.sample_size < 1:
        raise ImportRowRejected("el tamaño de muestra debe ser al menos 1")
    variant = _get_or_create_variant(session, obs, report)
    source = _get_or_create_source(session, obs.source, report)
    if (existing := find_duplicate(session, variant.id, source.id, obs)) is not None:
        if existing.discard_reason is not None:
            raise AlreadyRecorded("observación descartada: recupérala en «Producto > Datos»")
        raise AlreadyRecorded("observación duplicada (ya existe una idéntica)")
    observation = MarketObservation(
        variant_id=variant.id,
        source_id=source.id,
        observed_at=obs.observed_at,
        price_minor=obs.price_minor,
        currency=obs.currency,
        observation_type=obs.observation_type.value,
        condition=obs.condition.value,
        region=normalize_region(obs.region),
        quantity_or_sample_size=obs.sample_size,
        source_reference=obs.source_reference,
        is_verified=False,
        event_key=event_key(variant.id, source.id, obs),
    )
    session.add(observation)
    session.flush()
    return observation


def add_manual_observation(
    session: Session,
    *,
    variant_id: int,
    source: str,
    observed_at: datetime,
    price_minor: int,
    observation_type: ObservationType,
    condition: Condition,
    currency: str = "EUR",
    region: str | None = None,
    sample_size: int | None = None,
    source_reference: str | None = None,
) -> MarketObservation:
    """Guarda un precio escrito a mano para una variante ya registrada."""
    variant = get_variant(session, variant_id)
    require_not_future("La fecha de la observación", observed_at)
    name = require_text(source, "La fuente")
    existing = session.scalar(select(Source).where(func.lower(Source.name) == name.lower()))
    if existing is not None and existing.source_type == SourceType.DEMO.value:
        raise RuleViolation("No se pueden añadir datos a mano a una fuente de demostración")
    try:
        observation = ObservationInput(
            brand=variant.product.brand,
            product_name=variant.product.name,
            sku=variant.sku,
            size=variant.size,
            source=name,
            observed_at=observed_at,
            price_minor=price_minor,
            currency=validate_currency(currency),
            observation_type=ObservationType(observation_type),
            condition=Condition(condition),
            source_reference=clean_text(source_reference),
            region=region,
            sample_size=sample_size,
            variant_id=variant.id,
        )
        return record_observation(session, observation)
    except AlreadyRecorded as exc:
        raise DuplicateObservation(f"Observación no guardada: {exc}") from exc
    except (ImportRowRejected, MoneyError) as exc:
        raise RuleViolation(f"Observación no guardada: {exc}") from exc


def import_observations(
    session: Session, parsed: FetchResult, *, repeats_expected: bool = False
) -> ImportReport:
    """Guarda las filas válidas e informa de todas las rechazadas.

    Una fila rechazada no afecta a las demás: las comprobaciones se hacen antes
    de crear nada que dependa de esa fila. El llamador hace ``commit``.

    ``repeats_expected``: la fuente repite datos ya entregados, así que se cuentan aparte
    en vez de rechazarlos.
    """
    report = ImportReport(rejected=list(parsed.errors))
    for row_number, obs in parsed.rows:
        try:
            record_observation(session, obs, report)
        except ImportRowRejected as exc:
            if repeats_expected and isinstance(exc, AlreadyRecorded):
                report.already_saved += 1
                continue
            report.rejected.append(RowError(row_number, (str(exc),), exc.kind))
        else:
            report.imported += 1
    return report


def discard_observation(
    session: Session, observation_id: int, reason: str | None
) -> MarketObservation:
    """Aparta un precio mal anotado, o lo recupera sin ``reason``. Nunca lo borra."""
    observation = get_or_fail(session, MarketObservation, observation_id, "un precio")
    if reason is not None:
        reason = require_text(reason, "El motivo")
        if len(reason) > MAX_REASON:
            raise RuleViolation(f"El motivo admite como máximo {MAX_REASON} caracteres")
    observation.discard_reason = reason
    session.flush()
    return observation


def latest_observation(
    session: Session, variant_id: int, observation_type: ObservationType
) -> MarketObservation | None:
    """Observación más reciente de un tipo concreto (p. ej. el último anuncio activo).

    Se pide el tipo de forma explícita para no mezclar anuncios activos con
    ventas completadas.
    """
    return session.scalar(
        select(MarketObservation)
        .where(
            MarketObservation.variant_id == variant_id,
            MarketObservation.observation_type == observation_type.value,
            MarketObservation.discard_reason.is_(None),
        )
        .order_by(MarketObservation.observed_at.desc(), MarketObservation.id.desc())
        .limit(1)
    )


def observation_history(
    session: Session, variant_id: int, observation_type: ObservationType
) -> list[MarketObservation]:
    """Todas las observaciones de un tipo, de la más antigua a la más reciente."""
    return list(
        session.scalars(
            select(MarketObservation)
            .where(
                MarketObservation.variant_id == variant_id,
                MarketObservation.observation_type == observation_type.value,
                MarketObservation.discard_reason.is_(None),
            )
            .order_by(MarketObservation.observed_at, MarketObservation.id)
        )
    )


def list_observations(session: Session, variant_id: int) -> list[MarketObservation]:
    """Todas las de una variante, también las descartadas, de la más reciente a la más antigua."""
    return list(
        session.scalars(
            select(MarketObservation)
            .options(joinedload(MarketObservation.source))
            .where(MarketObservation.variant_id == variant_id)
            .order_by(MarketObservation.observed_at.desc(), MarketObservation.id.desc())
        )
    )


class DataOrigin(StrEnum):
    DEMO = "demo"
    MANUAL = "manual"
    CONNECTOR = "connector"


@dataclass(frozen=True, slots=True)
class DataStatus:
    """De dónde salen los precios guardados y cuándo se guardó el último."""

    origins: frozenset[DataOrigin]
    last_recorded_at: datetime | None


def data_status(session: Session) -> DataStatus:
    rows = session.execute(
        select(Source.source_type, Source.last_success_at, func.max(MarketObservation.recorded_at))
        .join(MarketObservation, MarketObservation.source_id == Source.id)
        .group_by(Source.id)
    ).all()
    origins = set()
    for source_type, last_success_at, _ in rows:
        if source_type == SourceType.DEMO.value:
            origins.add(DataOrigin.DEMO)
        elif last_success_at is not None:  # solo lo anota la ejecución de un conector
            origins.add(DataOrigin.CONNECTOR)
        else:
            origins.add(DataOrigin.MANUAL)
    return DataStatus(
        frozenset(origins), max((r for _, _, r in rows if r is not None), default=None)
    )


@dataclass(frozen=True, slots=True)
class PriceAges:
    """Cuántos precios reales son recientes y cuántos antiguos. Los DEMO, aparte."""

    recent: int
    older: int
    demo: int


def price_ages(session: Session, since: datetime) -> PriceAges:
    is_demo = Source.source_type == SourceType.DEMO.value
    is_recent = MarketObservation.observed_at >= since
    counts = {
        (demo, recent): count
        for demo, recent, count in session.execute(
            select(is_demo, is_recent, func.count())
            .select_from(MarketObservation)
            .join(Source, MarketObservation.source_id == Source.id)
            .where(MarketObservation.discard_reason.is_(None))
            .group_by(is_demo, is_recent)
        )
    }
    return PriceAges(
        recent=counts.get((False, True), 0),
        older=counts.get((False, False), 0),
        demo=counts.get((True, True), 0) + counts.get((True, False), 0),
    )
