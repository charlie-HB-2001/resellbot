"""Casos de uso de datos de mercado: registrar e importar observaciones.

Las observaciones solo se añaden; nunca se sobrescriben. El "precio actual"
es simplemente la observación más reciente, y las anteriores quedan como
historial.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.models import ObservationInput, ObservationType, SourceType
from app.infrastructure.connectors.manual_csv import ParsedCsv, RowError
from app.infrastructure.database.models import MarketObservation, Product, Source, Variant


class ImportRowRejected(ValueError):
    """Una observación no puede guardarse (duplicada o incoherente)."""


@dataclass(slots=True)
class ImportReport:
    """Resumen de una importación: qué entró, qué no y por qué."""

    imported: int = 0
    rejected: list[RowError] = field(default_factory=list)
    created_products: int = 0
    created_variants: int = 0
    created_sources: list[str] = field(default_factory=list)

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
            lines.append(f"  Fila {error.row_number}: " + "; ".join(error.reasons))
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
            raise ImportRowRejected(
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
    condición, precio, moneda y referencia de la fuente.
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
            reference,
        )
    )


def record_observation(
    session: Session, obs: ObservationInput, report: ImportReport | None = None
) -> MarketObservation:
    """Guarda una observación nueva sin modificar las existentes.

    Las observaciones manuales se guardan como no verificadas.
    """
    report = report if report is not None else ImportReport()
    if obs.price_minor <= 0:
        raise ImportRowRejected("el precio debe ser positivo")
    variant = _get_or_create_variant(session, obs, report)
    source = _get_or_create_source(session, obs.source, report)
    if find_duplicate(session, variant.id, source.id, obs) is not None:
        raise ImportRowRejected("observación duplicada (ya existe una idéntica)")
    observation = MarketObservation(
        variant_id=variant.id,
        source_id=source.id,
        observed_at=obs.observed_at,
        price_minor=obs.price_minor,
        currency=obs.currency,
        observation_type=obs.observation_type.value,
        condition=obs.condition.value,
        source_reference=obs.source_reference,
        is_verified=False,
    )
    session.add(observation)
    session.flush()
    return observation


def import_observations(session: Session, parsed: ParsedCsv) -> ImportReport:
    """Guarda las filas válidas e informa de todas las rechazadas.

    Una fila rechazada no afecta a las demás: las comprobaciones se hacen antes
    de crear nada que dependa de esa fila. El llamador hace ``commit``.
    """
    report = ImportReport(rejected=list(parsed.errors))
    for row_number, obs in parsed.rows:
        try:
            record_observation(session, obs, report)
        except ImportRowRejected as exc:
            report.rejected.append(RowError(row_number, (str(exc),)))
        else:
            report.imported += 1
    return report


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
            )
            .order_by(MarketObservation.observed_at, MarketObservation.id)
        )
    )
