"""Estimación pura del precio de venta a partir de observaciones de mercado.

Un anuncio nunca se trata como una venta, y nunca se mezclan monedas ni
condiciones distintas.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition, ObservationType
from app.domain.money import BASE_CURRENCY

BASIS_POINTS = 10_000
LISTING_TYPES = frozenset({ObservationType.ACTIVE_LISTING, ObservationType.ASK})
PRICE_TYPES = LISTING_TYPES | {ObservationType.COMPLETED_SALE}


def divide_half_up(numerator: int, denominator: int) -> int:
    """División entera con redondeo al más cercano (los empates, hacia arriba)."""
    return (2 * numerator + denominator) // (2 * denominator)


@dataclass(frozen=True, slots=True)
class PricePoint:
    price_minor: int
    observed_at: datetime
    observation_type: ObservationType
    currency: str = BASE_CURRENCY
    condition: Condition = Condition.NEW
    region: str | None = None
    source: str = ""
    # Cuándo entró en la base; ``None`` si se guardó antes de registrarlo.
    recorded_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Comparables:
    """Observaciones comparables y cuántas se descartan por cada motivo."""

    points: tuple[PricePoint, ...]
    other_currency: int = 0
    other_condition: int = 0
    other_region: int = 0

    @property
    def excluded(self) -> int:
        return self.other_currency + self.other_condition + self.other_region


def normalize_region(region: str | None) -> str | None:
    return (" ".join(region.split()).upper() or None) if region else None


def select_comparables(
    points: Sequence[PricePoint], condition: Condition, region: str | None = None
) -> Comparables:
    """Deja solo precios en EUR, de la misma condición y sin región contradictoria.

    Una región desconocida no se descarta, pero resta calidad y se avisa.
    """
    region = normalize_region(region)
    kept: list[PricePoint] = []
    currency = other_condition = other_region = 0
    for point in points:
        point_region = normalize_region(point.region)
        if point.observation_type not in PRICE_TYPES:
            continue
        if point.currency != BASE_CURRENCY:
            currency += 1
        elif point.condition is not condition:
            other_condition += 1
        elif region and point_region and point_region != region:
            other_region += 1
        else:
            kept.append(point)
    return Comparables(tuple(kept), currency, other_condition, other_region)


class PriceBasis(StrEnum):
    COMPLETED_SALES = "completed_sales"
    ASKING_PRICES = "asking_prices"


@dataclass(frozen=True, slots=True)
class SalePriceEstimate:
    """Precio bajo, central y alto de una muestra, con lo que se sabe de ella."""

    basis: PriceBasis
    low_minor: int
    base_minor: int
    high_minor: int
    sample_size: int
    window_days: int
    latest_age_days: int
    sales_in_window: int
    sales_recent: int
    q1_minor: int | None  # ``None`` si no hay datos suficientes para cuartiles
    q3_minor: int | None
    sources_conflict: bool
    known_region_count: int

    @property
    def spread_basis_points(self) -> int | None:
        """Rango intercuartílico respecto a la mediana."""
        if self.q1_minor is None or self.q3_minor is None:
            return None
        return divide_half_up((self.q3_minor - self.q1_minor) * BASIS_POINTS, self.base_minor)


def quantile(prices: Sequence[int], numerator: int, denominator: int) -> int:
    """Cuantil con interpolación lineal, redondeado hacia abajo y sin ``float``."""
    ordered = sorted(prices)
    index, rest = divmod((len(ordered) - 1) * numerator, denominator)
    if rest == 0:
        return ordered[index]
    return ordered[index] + (ordered[index + 1] - ordered[index]) * rest // denominator


def median(prices: Sequence[int]) -> int:
    return quantile(prices, 1, 2)


def _sources_conflict(points: Sequence[PricePoint], threshold: int) -> bool:
    """Dos fuentes con al menos dos precios cada una y medianas muy distintas."""
    by_source: dict[str, list[int]] = {}
    for point in points:
        by_source.setdefault(point.source, []).append(point.price_minor)
    medians = [median(prices) for prices in by_source.values() if len(prices) >= 2]
    if len(medians) < 2:
        return False
    return (max(medians) - min(medians)) * BASIS_POINTS > threshold * min(medians)


def _known_region_count(points: Sequence[PricePoint]) -> int:
    regions = [r for r in (normalize_region(p.region) for p in points) if r]
    return len(regions) if len(set(regions)) == 1 else 0


def estimate_sale_price(
    points: Sequence[PricePoint], as_of: datetime, config: AnalysisConfig
) -> SalePriceEstimate | None:
    """Precio esperado a partir de observaciones ya comparables entre sí.

    1. Ventas completadas recientes, si alcanzan el mínimo de comparables.
    2. Si no, todas las ventas completadas de la ventana temporal.
    3. Sin ventas, el anuncio más barato, solo como referencia (``basis``).
    4. Sin nada, ``None``: no se inventa un precio.
    """

    def within(days: int, *types: ObservationType) -> list[PricePoint]:
        start = as_of - timedelta(days=days)
        return [
            p for p in points if p.observation_type in types and start <= p.observed_at <= as_of
        ]

    sales = within(config.sales_window_days, ObservationType.COMPLETED_SALE)
    recent = within(config.recent_window_days, ObservationType.COMPLETED_SALE)
    if sales:
        basis = PriceBasis.COMPLETED_SALES
        enough = len(recent) >= config.min_comparable_sales
        chosen = recent if enough else sales
        window = config.recent_window_days if enough else config.sales_window_days
    else:
        basis = PriceBasis.ASKING_PRICES
        window = config.listings_window_days
        chosen = within(window, *LISTING_TYPES)
    if not chosen:
        return None

    prices = [p.price_minor for p in chosen]
    low, base, high = min(prices), median(prices), max(prices)
    q1 = q3 = None
    if basis is PriceBasis.ASKING_PRICES:
        base, high = low, base
    elif len(prices) >= config.min_sales_for_iqr:
        low, high = q1, q3 = quantile(prices, 1, 4), quantile(prices, 3, 4)
    return SalePriceEstimate(
        basis=basis,
        low_minor=low,
        base_minor=base,
        high_minor=high,
        sample_size=len(prices),
        window_days=window,
        latest_age_days=(as_of - max(p.observed_at for p in chosen)).days,
        sales_in_window=len(sales),
        sales_recent=len(recent),
        q1_minor=q1,
        q3_minor=q3,
        sources_conflict=_sources_conflict(chosen, config.source_conflict_basis_points),
        known_region_count=_known_region_count(chosen),
    )
