"""Ejecución de conectores: permisos, límite de frecuencia y aislamiento de errores.

Un conector que falla deja constancia en su fuente y no afecta ni a los demás
ni a los datos ya guardados.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.application.market_data import ImportReport, import_observations
from app.infrastructure.connectors.base import (
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    RowError,
)
from app.infrastructure.database.models import Source

logger = logging.getLogger(__name__)


UNVERIFIED_MESSAGE = (
    "Permiso de acceso sin verificar: conector desactivado. "
    "Añade los datos con el formulario o con un CSV."
)


class RunStatus(StrEnum):
    OK = "ok"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ConnectorRun:
    key: str
    status: RunStatus
    message: str
    report: ImportReport | None = None


def _ensure_source(session: Session, info: ConnectorInfo) -> Source:
    source = session.scalar(
        select(Source).where(func.lower(Source.name) == info.source_name.lower())
    )
    if source is None:
        source = Source(
            name=info.source_name,
            source_type=info.source_type.value,
            access_method=info.access_method,
            terms_url=info.terms_url,
            # Ante dudas sobre el permiso, la fuente nace desactivada (doc 01, §6.10).
            enabled=info.permission_verified,
        )
        session.add(source)
        session.flush()
    elif source.source_type != info.source_type.value:
        raise ConnectorError(f"La fuente {source.name} ya existe con otro tipo")
    return source


def _only_own_source(result: FetchResult, info: ConnectorInfo) -> FetchResult:
    own = FetchResult(errors=list(result.errors))
    for number, observation in result.rows:
        if observation.source == info.source_name:
            own.rows.append((number, observation))
        else:
            own.errors.append(RowError(number, ("la fuente no coincide con la del conector",)))
    return own


def run_connector(
    session: Session,
    connector: MarketConnector,
    scope: FetchScope | None = None,
    now: datetime | None = None,
) -> ConnectorRun:
    """Consulta un conector y guarda sus observaciones. Hace ``commit``."""
    now = now or datetime.now(UTC)
    key = type(connector).__name__
    source_id: int | None = None
    try:
        info = connector.info
        key = info.key
        source = _ensure_source(session, info)
        session.commit()
        source_id = source.id
        if not info.permission_verified:
            return ConnectorRun(key, RunStatus.SKIPPED, UNVERIFIED_MESSAGE)
        if not source.enabled:
            return ConnectorRun(key, RunStatus.SKIPPED, "Fuente desactivada")
        if source.last_success_at and now < source.last_success_at + info.min_interval:
            following = source.last_success_at + info.min_interval
            return ConnectorRun(
                key,
                RunStatus.SKIPPED,
                f"Límite de frecuencia: próxima consulta a partir del {following:%d/%m/%Y}",
            )
        availability = connector.availability()
        if not availability.available:
            raise ConnectorError(availability.reason or "Fuente no disponible")
        result = _only_own_source(connector.fetch(scope or FetchScope()), info)
        report = import_observations(session, result)
        source.last_success_at = now
        session.commit()
    except Exception as exc:  # el fallo de una fuente nunca detiene el resto
        session.rollback()
        # Solo se muestra el detalle de errores previstos; el resto puede contener secretos.
        expected = isinstance(exc, ConnectorError)
        message = str(exc) if expected else f"Error inesperado ({type(exc).__name__})"
        logger.warning("Conector %s: %s", key, message)
        if source_id is not None:
            source = session.get(Source, source_id)
            source.last_error_at = now
            source.last_error_message = message
            session.commit()
        return ConnectorRun(key, RunStatus.FAILED, message)
    return ConnectorRun(
        key,
        RunStatus.OK,
        f"{report.imported} observaciones importadas, {len(report.rejected)} rechazadas",
        report,
    )


def run_connectors(
    session: Session, connectors: Iterable[MarketConnector], now: datetime | None = None
) -> list[ConnectorRun]:
    return [run_connector(session, connector, now=now) for connector in connectors]
