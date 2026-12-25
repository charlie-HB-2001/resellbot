"""Precios de un producto por talla y plataforma, para verlos juntos. No guarda nada.

Solo usa lo que ya está guardado: cada plataforma es una fuente con su nombre. No convierte
monedas ni tallas, y nunca mezcla ventas, precios pedidos y pujas.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.application.fees import list_fee_schedules
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, ObservationType, SourceType
from app.domain.money import BASE_CURRENCY
from app.domain.pricing import LISTING_TYPES, median
from app.domain.profitability import SellingCosts
from app.infrastructure.database.models import FeeSchedule, MarketObservation, Product, Variant

# Un anuncio de hace días puede haber desaparecido: solo cuentan los de la última consulta.
SAME_CHECK = timedelta(hours=24)


class PriceKind(StrEnum):
    SALES = "sales"
    ASKS = "asks"
    BIDS = "bids"


KIND_TYPES: Mapping[PriceKind, frozenset[ObservationType]] = {
    PriceKind.SALES: frozenset({ObservationType.COMPLETED_SALE}),
    PriceKind.ASKS: LISTING_TYPES,
    PriceKind.BIDS: frozenset({ObservationType.BID}),
}


@dataclass(frozen=True, slots=True)
class PlatformPrice:
    """El precio de una talla en una plataforma y de cuántos datos sale."""

    price_minor: int
    samples: int
    latest_at: datetime
    is_demo: bool
    fee_minor: int | None  # ``None`` si no hay tarifa de esa plataforma
    net_minor: int | None  # tras la comisión, sin contar envíos


@dataclass(frozen=True, slots=True)
class SizeComparison:
    variant: Variant
    prices: Mapping[str, PlatformPrice]

    def amounts(self, *, net: bool = False) -> dict[str, int | None]:
        """Importe de cada plataforma. Los DEMO no compiten con los reales."""
        only_demo = all(p.is_demo for p in self.prices.values())
        return {
            name: p.net_minor if net else p.price_minor
            for name, p in self.prices.items()
            if only_demo or not p.is_demo
        }

    def best(self, *, lowest: bool = False, net: bool = False) -> tuple[str, ...]:
        """Plataformas con el mejor importe. Vacío si no hay dos que comparar o falta alguno."""
        amounts = self.amounts(net=net)
        if len(amounts) < 2 or None in amounts.values():
            return ()
        target = min(amounts.values()) if lowest else max(amounts.values())
        return tuple(name for name, amount in amounts.items() if amount == target)

    def gap_minor(self, *, net: bool = False) -> int | None:
        """Lo que separa la plataforma más cara de la más barata."""
        amounts = self.amounts(net=net)
        if len(amounts) < 2 or None in amounts.values():
            return None
        return max(amounts.values()) - min(amounts.values())


@dataclass(frozen=True, slots=True)
class ProductComparison:
    platforms: tuple[str, ...]
    sizes: tuple[SizeComparison, ...]  # solo las que tienen algún precio
    window_days: int
    # Guardados de este tipo que no se comparan, por motivo
    other_currency: int
    other_condition: int
    older: int

    @property
    def without_fee(self) -> tuple[str, ...]:
        found = {n for s in self.sizes for n, p in s.prices.items() if p.net_minor is None}
        return tuple(name for name in self.platforms if name in found)


_LETTER_SIZES = ("XXS", "XS", "S", "M", "L", "XL", "XXL", "XXXL", "ONE SIZE")
_NUMBER = re.compile(r"(\d+(?:\.\d+)?)(?:\s+(\d)/(\d))?")


def _size_order(size: str) -> tuple[str, str, float]:
    """``(sistema, sufijo, número)``: ordena 9.5 antes que 10 y S antes que M."""
    if size in _LETTER_SIZES:
        return "", "", _LETTER_SIZES.index(size)
    system, _, rest = size.partition(" ")
    if (found := _NUMBER.search(rest)) is None:
        return system, rest, 0
    whole, top, bottom = found.groups()
    fraction = int(top) / int(bottom) if top and int(bottom) else 0
    return system, rest[found.end() :].strip(), float(whole) + fraction


def variant_order(variant: Variant) -> tuple[tuple[str, str, float], int]:
    return _size_order(variant.size), variant.id


def mixes_size_systems(variants: Iterable[Variant]) -> bool:
    """Con «EU 42» y «US 9» en filas distintas, la misma zapatilla no se compara."""
    return len({_size_order(v.size)[0] for v in variants}) > 1


def _summarize(
    kind: PriceKind, found: Sequence[MarketObservation], fees: Sequence[FeeSchedule]
) -> PlatformPrice:
    """Ventas: mediana. Precios pedidos: el más bajo. Pujas: la más alta."""
    latest = max(o.observed_at for o in found)
    if kind is not PriceKind.SALES:
        found = [o for o in found if latest - o.observed_at < SAME_CHECK]
    prices = [o.price_minor for o in found]
    price = {PriceKind.SALES: median, PriceKind.ASKS: min, PriceKind.BIDS: max}[kind](prices)
    # Con varias regiones no se sabe cuál toca: se cuenta la comisión más alta.
    fee = max(
        (
            SellingCosts(f.fee_basis_points, 0, fixed_fee_minor=f.fixed_fee_minor).fees_minor(price)
            for f in fees
        ),
        default=None,
    )
    return PlatformPrice(
        price_minor=price,
        samples=len(prices),
        latest_at=latest,
        is_demo=found[0].source.source_type == SourceType.DEMO.value,
        fee_minor=fee,
        net_minor=None if fee is None else price - fee,
    )


def compare_platforms(
    session: Session,
    product: Product,
    kind: PriceKind,
    *,
    condition: Condition = Condition.NEW,
    config: AnalysisConfig,
    now: datetime | None = None,
) -> ProductComparison:
    """Una fila por talla y una columna por plataforma, en EUR y de una sola condición."""
    now = now or datetime.now(UTC)
    days = config.sales_window_days if kind is PriceKind.SALES else config.listings_window_days
    observations = session.scalars(
        select(MarketObservation)
        .options(joinedload(MarketObservation.source))
        .join(Variant)
        .where(
            Variant.product_id == product.id,
            MarketObservation.observation_type.in_([t.value for t in KIND_TYPES[kind]]),
            MarketObservation.discard_reason.is_(None),
        )
    )
    fees: dict[str, list[FeeSchedule]] = {}
    for fee in list_fee_schedules(session):
        if fee.currency == BASE_CURRENCY:
            fees.setdefault(fee.marketplace.casefold(), []).append(fee)
    grouped: dict[int, dict[str, list[MarketObservation]]] = {}
    currency = other_condition = older = 0
    for o in observations:
        if o.currency != BASE_CURRENCY:
            currency += 1
        elif o.condition != condition.value:
            other_condition += 1
        elif not now - timedelta(days=days) <= o.observed_at <= now:
            older += 1
        else:
            grouped.setdefault(o.variant_id, {}).setdefault(o.source.name, []).append(o)
    sizes = [
        SizeComparison(
            variant,
            {
                name: _summarize(kind, found, fees.get(name.casefold(), ()))
                for name, found in grouped[variant.id].items()
            },
        )
        for variant in sorted(product.variants, key=variant_order)
        if variant.id in grouped
    ]
    platforms = sorted({name for s in sizes for name in s.prices}, key=str.casefold)
    return ProductComparison(tuple(platforms), tuple(sizes), days, currency, other_condition, older)
