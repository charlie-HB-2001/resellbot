"""Precios que se vigilan: avisar cuando una talla baja o sube hasta donde se quiere.

Solo informa. Compara con los precios guardados: no consulta ninguna fuente por su cuenta.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.application.errors import RuleViolation
from app.application.products import get_variant
from app.domain.models import Condition, ObservationType, SourceType, WatchDirection
from app.domain.money import BASE_CURRENCY
from app.domain.pricing import LISTING_TYPES
from app.infrastructure.database.models import MarketObservation, PriceWatch, Source, Variant

# Un precio de hace más tiempo puede haber desaparecido: no sirve para avisar.
FRESH = timedelta(hours=48)
# Qué precios cuentan: lo que piden, para comprar; lo que pagan, para vender.
_TYPES = {
    WatchDirection.BELOW: LISTING_TYPES,
    WatchDirection.ABOVE: frozenset({ObservationType.BID, ObservationType.COMPLETED_SALE}),
}


@dataclass(frozen=True, slots=True)
class WatchState:
    watch: PriceWatch
    best: MarketObservation | None  # el más favorable de los recientes

    @property
    def reached(self) -> bool:
        if self.best is None:
            return False
        if self.watch.direction == WatchDirection.BELOW:
            return self.best.price_minor <= self.watch.target_minor
        return self.best.price_minor >= self.watch.target_minor

    @property
    def is_news(self) -> bool:
        """Si merece otro aviso: la primera vez que llega, y cada vez que mejora."""
        last = self.watch.notified_minor
        if not self.reached or last is None:
            return self.reached
        if self.watch.direction == WatchDirection.BELOW:
            return self.best.price_minor < last
        return self.best.price_minor > last


def set_watch(
    session: Session, variant_id: int, direction: WatchDirection, target_minor: int | None
) -> PriceWatch | None:
    """Guarda el precio que se vigila, lo cambia o, con ``None``, lo quita. Falta el ``commit``."""
    get_variant(session, variant_id)
    watch = session.scalar(
        select(PriceWatch).where(
            PriceWatch.variant_id == variant_id, PriceWatch.direction == direction.value
        )
    )
    if target_minor is None:
        if watch is not None:
            session.delete(watch)
            session.flush()
        return None
    if target_minor <= 0:
        raise RuleViolation("El precio debe ser mayor que cero")
    if watch is None:
        watch = PriceWatch(variant_id=variant_id, direction=direction.value)
        session.add(watch)
    if watch.target_minor != target_minor:
        watch.target_minor, watch.notified_minor = target_minor, None
    session.flush()
    return watch


def watch_states(
    session: Session, now: datetime, *, variant_id: int | None = None
) -> list[WatchState]:
    query = select(PriceWatch).options(joinedload(PriceWatch.variant).joinedload(Variant.product))
    if variant_id is not None:
        query = query.where(PriceWatch.variant_id == variant_id)
    watches = session.scalars(query.order_by(PriceWatch.id)).all()
    if not watches:
        return []
    recent: dict[int, list[MarketObservation]] = {}
    for found in session.scalars(
        select(MarketObservation)
        .join(Source)
        .options(joinedload(MarketObservation.source))
        .where(
            MarketObservation.variant_id.in_({w.variant_id for w in watches}),
            MarketObservation.observed_at > now - FRESH,
            MarketObservation.observed_at <= now,
            MarketObservation.currency == BASE_CURRENCY,
            MarketObservation.condition == Condition.NEW.value,
            MarketObservation.discard_reason.is_(None),
            Source.source_type != SourceType.DEMO.value,
        )
    ):
        recent.setdefault(found.variant_id, []).append(found)
    return [WatchState(w, _best(w, recent.get(w.variant_id, ()))) for w in watches]


def _best(watch: PriceWatch, recent: Sequence[MarketObservation]) -> MarketObservation | None:
    direction = WatchDirection(watch.direction)
    found = [o for o in recent if o.observation_type in _TYPES[direction]]
    # De lo que se pide y se ofrece, solo cuenta lo último que se sabe de cada fuente.
    latest: dict[tuple[int, str], datetime] = {}
    for o in found:
        key = (o.source_id, o.observation_type)
        latest[key] = max(latest.get(key, o.observed_at), o.observed_at)
    current = [
        o
        for o in found
        if o.observation_type == ObservationType.COMPLETED_SALE
        or o.observed_at == latest[(o.source_id, o.observation_type)]
    ]
    if not current:
        return None
    choose = min if direction is WatchDirection.BELOW else max
    return choose(current, key=lambda o: o.price_minor)
