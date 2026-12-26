"""Ejecución de conectores: permisos, límite de frecuencia y aislamiento de errores.

Un conector que falla deja constancia en su fuente y no afecta ni a los demás
ni a los datos ya guardados.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from time import monotonic

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from app.application import flags
from app.application.errors import ConflictError, classify_error, get_or_fail
from app.application.market_data import ImportReport, import_observations
from app.application.usage import add_queries
from app.domain.errors import ErrorKind, error_label
from app.domain.models import SourceType
from app.domain.pricing import LISTING_TYPES
from app.domain.sanitizing import sanitize
from app.domain.sources import PREFERRED
from app.infrastructure.connectors.base import (
    CatalogVariant,
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    RateLimitError,
    RowError,
)
from app.infrastructure.database.models import MarketObservation, Source, Variant

logger = logging.getLogger(__name__)

# Una fuente que falla tantas veces seguidas descansa este tiempo; después se prueba una vez.
MAX_CONSECUTIVE_FAILURES = 3
SUSPENSION = timedelta(hours=24)
# Con un precio propio de StockX o GOAT así de reciente no se pregunta al respaldo.
OFFICIAL_PRICE_AGE = timedelta(days=7)

UNVERIFIED_MESSAGE = (
    "Permiso de acceso sin verificar: conector desactivado. "
    "Añade los datos con el formulario o con un CSV."
)
NOTHING_TO_ASK = "No hay nada que consultar: faltan tallas con SKU. Las de demostración no cuentan"
ALREADY_COVERED = "No hace falta: StockX o GOAT ya tienen un precio reciente de estas tallas"


def elapsed_ms(started: float) -> int:
    return round((monotonic() - started) * 1000)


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
    error_kind: ErrorKind | None = None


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
        raise ConnectorError(
            f"La fuente {source.name} ya existe con otro tipo", kind=ErrorKind.CONFIGURATION
        )
    elif info.permission_verified and source.last_attempt_at is None and not _is_demo(source):
        source.enabled = True  # nació desactivada y ahora su permiso está verificado
    return source


def _is_demo(source: Source) -> bool:
    return source.source_type == SourceType.DEMO.value


def tracked_variants(session: Session, product_id: int | None = None) -> tuple[CatalogVariant, ...]:
    """Variantes con SKU de las que pedir precios. Las de demostración no existen fuera."""
    demo = (
        select(MarketObservation.variant_id)
        .join(Source, MarketObservation.source_id == Source.id)
        .where(Source.source_type == SourceType.DEMO.value)
    )
    query = (
        select(Variant)
        .options(joinedload(Variant.product))
        .where(Variant.sku.is_not(None), Variant.id.not_in(demo))
        .order_by(Variant.id)
    )
    if product_id is not None:
        query = query.where(Variant.product_id == product_id)
    variants = session.scalars(query)
    return tuple(
        CatalogVariant(v.id, v.product.brand, v.product.name, v.sku, v.size) for v in variants
    )


def _without_official_price(
    session: Session, variants: tuple[CatalogVariant, ...], now: datetime
) -> tuple[CatalogVariant, ...]:
    """Las que no tienen un precio pedido reciente de StockX ni de GOAT."""
    covered = set(
        session.scalars(
            select(MarketObservation.variant_id)
            .join(Source)
            .where(
                func.lower(Source.name).in_(PREFERRED),
                MarketObservation.observation_type.in_([t.value for t in LISTING_TYPES]),
                MarketObservation.observed_at >= now - OFFICIAL_PRICE_AGE,
                MarketObservation.discard_reason.is_(None),
            )
        )
    )
    return tuple(v for v in variants if v.variant_id not in covered)


def _drop_expired(session: Session, source: Source, info: ConnectorInfo, now: datetime) -> int:
    """Borra los precios que las condiciones de la fuente no dejan archivar.

    Solo toca los de esa fuente: los sustituidos por otro más reciente y los caducados.
    """
    if info.max_retention is None:
        return 0
    newest = (
        select(
            MarketObservation.variant_id, func.max(MarketObservation.observed_at).label("latest")
        )
        .where(MarketObservation.source_id == source.id)
        .group_by(MarketObservation.variant_id)
        .subquery()
    )
    replaced = (
        select(MarketObservation.id)
        .join(newest, MarketObservation.variant_id == newest.c.variant_id)
        .where(
            MarketObservation.source_id == source.id,
            (MarketObservation.observed_at < newest.c.latest)
            | (MarketObservation.observed_at < now - info.max_retention),
        )
    )
    return session.execute(
        delete(MarketObservation)
        .where(MarketObservation.id.in_(replaced))
        .execution_options(synchronize_session=False)
    ).rowcount


def _only_own_source(result: FetchResult, info: ConnectorInfo) -> FetchResult:
    own = FetchResult(errors=list(result.errors), references=result.references)
    for number, observation in result.rows:
        if observation.source == info.source_name:
            own.rows.append((number, observation))
        else:
            own.errors.append(RowError(number, ("la fuente no coincide con la del conector",)))
    return own


def effective_interval(info: ConnectorInfo, configured: timedelta | None = None) -> timedelta:
    """Intervalo configurado por el usuario, nunca menor que el que permite la fuente."""
    return max(info.min_interval, configured or timedelta(0))


def next_allowed_run(source: Source, interval: timedelta) -> datetime | None:
    """Primera fecha en que se puede volver a consultar; ``None`` si nunca se consultó.

    También cuentan las consultas fallidas: la fuente las recibió igual. La de
    demostración es un archivo local, así que solo cuentan sus cargas.
    """
    if (
        source.last_error_kind == ErrorKind.RATE_LIMIT.value
        and source.suspended_until is not None
        and source.last_error_at == source.last_attempt_at
    ):
        return source.suspended_until  # la propia fuente dijo cuánto esperar
    contacts = [source.last_success_at]
    if source.source_type != SourceType.DEMO.value:
        contacts.append(source.last_attempt_at)
    known = [moment for moment in contacts if moment is not None]
    return max(known) + interval if known else None


def _reference_key(info: ConnectorInfo, sku: str) -> str | None:
    key = f"ref:{info.key}:{sku}"
    return key if len(key) <= flags.KEY_LENGTH else None


def _known_references(
    session: Session, info: ConnectorInfo, variants: Iterable[CatalogVariant]
) -> dict[str, str]:
    """Identificadores de la fuente guardados en consultas anteriores."""
    known = {}
    for sku in {v.sku for v in variants}:
        key = _reference_key(info, sku)
        if key and (reference := flags.get_flag(session, key)):
            known[sku] = reference
    return known


def _remember_references(
    session: Session, info: ConnectorInfo, references: Mapping[str, str | None], now: datetime
) -> None:
    for sku, reference in references.items():
        if key := _reference_key(info, sku):
            flags.set_flag(session, key, reference, now)


def _count_queries(
    session: Session, connector: MarketConnector, key: str, before: tuple[int, int], now: datetime
) -> None:
    add_queries(session, key, connector.paid_queries - before[0], now)
    add_queries(session, key, connector.paid_live_queries - before[1], now, live=True)


def suspension_reason(source: Source, now: datetime) -> str | None:
    """Por qué no se consulta una fuente suspendida; ``None`` si se puede consultar."""
    if source.suspended_at is None:
        return None
    cause = f"{error_label(source.last_error_kind)}: {source.last_error_message}"
    if source.suspended_until is None:
        return f"Fuente suspendida hasta que la reactives. {cause}"
    if now >= source.suspended_until:
        return None
    return f"Fuente suspendida hasta el {source.suspended_until:%d/%m/%Y %H:%M} UTC. {cause}"


def resume_source(session: Session, source_id: int) -> Source:
    """Levanta la suspensión tras corregir la causa. El llamador hace ``commit``."""
    source = get_or_fail(session, Source, source_id, "una fuente")
    if source.suspended_at is None:
        raise ConflictError(f"La fuente {source.name} no está suspendida")
    _clear_failures(source)
    session.flush()
    return source


def source_named(session: Session, name: str) -> Source | None:
    return session.scalar(select(Source).where(Source.name == name))


def suspended_source(session: Session, name: str) -> Source | None:
    """La fuente ``name`` si está suspendida."""
    source = source_named(session, name)
    return source if source is not None and source.suspended_at is not None else None


def resume_if_suspended(session: Session, name: str) -> None:
    """Tras renovar un permiso. El llamador hace ``commit``."""
    source = suspended_source(session, name)
    if source is not None:
        resume_source(session, source.id)


def _clear_failures(source: Source) -> None:
    source.consecutive_failures = 0
    source.suspended_at = source.suspended_until = None


def _record_failure(
    source: Source, exc: Exception, message: str, now: datetime, *, by_hand: bool = False
) -> None:
    """Anota el error y suspende la fuente si no tiene sentido seguir probando.

    Pulsar varias veces un botón sin conexión no la suspende: eso es para lo automático.
    """
    kind = classify_error(exc)
    source.last_error_at, source.last_error_message = now, message
    source.last_error_kind = kind.value
    if kind is ErrorKind.PERSISTENCE:
        return  # falló nuestra base de datos, no la fuente
    if isinstance(exc, RateLimitError) and exc.retry_after is not None:
        source.suspended_at, source.suspended_until = now, now + exc.retry_after
        return
    if kind is ErrorKind.PERMISSION:
        source.consecutive_failures += 1
        source.suspended_at, source.suspended_until = now, None
        return
    if by_hand:
        return
    source.consecutive_failures += 1
    if source.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
        source.suspended_at, source.suspended_until = now, now + SUSPENSION


def _claim(session: Session, source: Source, now: datetime) -> bool:
    """Reserva la consulta: si otro proceso se adelantó, esta no se hace."""
    claimed = session.execute(
        update(Source)
        .where(
            Source.id == source.id,
            Source.last_attempt_at.is_not_distinct_from(source.last_attempt_at),
        )
        .values(last_attempt_at=now)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.refresh(source)
    return claimed.rowcount == 1


def check_connector(
    session: Session, connector: MarketConnector, now: datetime | None = None
) -> str:
    """Prueba una conexión con una consulta y, si va bien, levanta su suspensión.

    ``ConnectorError`` si la fuente no responde bien. No guarda precios. El llamador hace
    ``commit``.
    """
    now, info = now or datetime.now(UTC), connector.info
    if not info.permission_verified:
        raise ConnectorError(info.permission_note, kind=ErrorKind.CONFIGURATION)
    source = _ensure_source(session, info)
    waiting = source.last_error_kind == ErrorKind.RATE_LIMIT.value
    if waiting and (reason := suspension_reason(source, now)):
        raise RateLimitError(reason)  # pidió esperar: probar otra vez lo empeora
    counted = (connector.paid_queries, connector.paid_live_queries)
    try:
        connector.check()
    except (LookupError, TypeError, AttributeError):
        raise ConnectorError(f"{info.source_name} responde con un formato inesperado") from None
    except RateLimitError as exc:
        _record_failure(source, exc, sanitize(exc), now)
        session.commit()
        raise
    finally:
        # Con su propio commit: aunque la prueba falle, la consulta está gastada.
        _count_queries(session, connector, info.key, counted, now)
        session.commit()
    _clear_failures(source)
    session.flush()
    return f"{info.source_name} acepta la clave y responde."


def run_connector(
    session: Session,
    connector: MarketConnector,
    scope: FetchScope | None = None,
    now: datetime | None = None,
    interval: timedelta | None = None,
    product_id: int | None = None,
    live: bool = False,
) -> ConnectorRun:
    """Consulta un conector y guarda sus observaciones. Hace ``commit``.

    ``interval`` alarga la frecuencia mínima de la fuente; nunca la acorta. Con ``product_id``,
    las fuentes que preguntan talla a talla consultan solo ese producto, a petición del usuario:
    las veces que quiera, sin gastar ni esperar el turno de la carga automática. ``live`` pide
    entonces el precio del momento a las fuentes que lo ofrecen.
    """
    now = now or datetime.now(UTC)
    started = monotonic()
    key = type(connector).__name__
    source_id: int | None = None
    by_hand = False
    counted = (connector.paid_queries, connector.paid_live_queries)
    try:
        info = connector.info
        key = info.key
        source = _ensure_source(session, info)
        # Caducan aunque hoy no se consulte la fuente, por ejemplo si está suspendida.
        expired = _drop_expired(session, source, info, now)
        session.commit()
        source_id = source.id
        if not info.permission_verified:
            return ConnectorRun(key, RunStatus.SKIPPED, UNVERIFIED_MESSAGE)
        if not source.enabled:
            return ConnectorRun(key, RunStatus.SKIPPED, "Fuente desactivada")
        if (reason := suspension_reason(source, now)) is not None:
            return ConnectorRun(key, RunStatus.SKIPPED, reason)
        by_hand = info.by_variant and product_id is not None and scope is None
        if scope is None:
            variants = tracked_variants(session, product_id if by_hand else None)
            if info.by_variant and not variants:
                return ConnectorRun(key, RunStatus.SKIPPED, NOTHING_TO_ASK)
            if info.is_backup and variants:
                variants = _without_official_price(session, variants, now)
                if not variants:
                    return ConnectorRun(key, RunStatus.SKIPPED, ALREADY_COVERED)
            live = live and by_hand and info.offers_live
            references = _known_references(session, info, variants) if live else {}
            scope = FetchScope(variants=variants, live=live, references=references)
        following = next_allowed_run(source, effective_interval(info, interval))
        if not by_hand and following is not None and now < following:
            return ConnectorRun(
                key,
                RunStatus.SKIPPED,
                "Límite de frecuencia: próxima consulta a partir del "
                f"{following:%d/%m/%Y %H:%M} UTC",
            )
        availability = connector.availability()
        if not availability.available:
            raise ConnectorError(availability.reason or "Fuente no disponible")
        if not by_hand and not _claim(session, source, now):
            return ConnectorRun(key, RunStatus.SKIPPED, "Otro proceso la está consultando")
        result = _only_own_source(connector.fetch(scope), info)
        report = import_observations(session, result, repeats_expected=True)
        _remember_references(session, info, result.references, now)
        _count_queries(session, connector, info.key, counted, now)
        report.expired = expired + _drop_expired(session, source, info, now)
        if not by_hand:
            source.last_success_at = now
        _clear_failures(source)
        session.commit()
    except Exception as exc:  # el fallo de una fuente nunca detiene el resto
        session.rollback()
        # Solo se muestra el detalle de errores previstos; el resto puede contener secretos.
        expected = isinstance(exc, ConnectorError)
        message = sanitize(exc) if expected else f"Error inesperado ({type(exc).__name__})"
        logger.warning(
            "Consulta de la fuente fallida",
            extra={
                "source": key,
                "duration_ms": elapsed_ms(started),
                "result": RunStatus.FAILED.value,
                "error": message,
                "error_kind": classify_error(exc).value,
            },
        )
        if source_id is not None:
            try:
                _record_failure(session.get(Source, source_id), exc, message, now, by_hand=by_hand)
                _count_queries(session, connector, key, counted, now)
                session.commit()
            except SQLAlchemyError as failure:  # la base falla: queda al menos en el log
                session.rollback()
                logger.error("No se pudo anotar el error de la fuente", exc_info=failure)
        return ConnectorRun(key, RunStatus.FAILED, message, error_kind=classify_error(exc))
    logger.info(
        "Fuente consultada",
        extra={"source": key, "duration_ms": elapsed_ms(started), "result": RunStatus.OK.value},
    )
    repeated = f", {report.already_saved} ya guardadas" if report.already_saved else ""
    return ConnectorRun(
        key,
        RunStatus.OK,
        f"{report.imported} observaciones importadas{repeated}, {len(report.rejected)} rechazadas",
        report,
    )


def run_connectors(
    session: Session, connectors: Iterable[MarketConnector], now: datetime | None = None
) -> list[ConnectorRun]:
    return [run_connector(session, connector, now=now) for connector in connectors]
