"""A cuánto se vende ahora lo que hay en stock, con los precios guardados. No guarda nada."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.application.comparison import PriceKind, compare_platforms
from app.domain.analysis_config import AnalysisConfig
from app.domain.models import Condition
from app.domain.money import BASE_CURRENCY
from app.infrastructure.database.models import InventoryLot


@dataclass(frozen=True, slots=True)
class StockPrice:
    price_minor: int  # la mediana de las ventas recientes de esa talla
    is_demo: bool


@dataclass(frozen=True, slots=True)
class StockValue:
    total_minor: int
    units: int  # las que tienen precio
    units_without_price: int


def stock_prices(
    session: Session, lots: Iterable[InventoryLot], *, config: AnalysisConfig, now: datetime
) -> dict[int, StockPrice]:
    """Precio de cada lote en EUR, por su id. Falta el que no tiene ventas recientes guardadas."""
    lots = [lot for lot in lots if lot.currency == BASE_CURRENCY]
    products = {(lot.variant.product_id, lot.condition): lot.variant.product for lot in lots}
    found: dict[tuple[int, str], StockPrice] = {}
    for (_, condition), product in products.items():
        compared = compare_platforms(
            session,
            product,
            PriceKind.SALES,
            condition=Condition(condition),
            config=config,
            now=now,
        )
        for size in compared.sizes:
            demo = any(size.prices[name].is_demo for name in size.reference.platforms)
            price = StockPrice(size.reference.price_minor, demo)
            for variant in (size.variant, *size.same_size):
                found[variant.id, condition] = price
    return {
        lot.id: found[lot.variant_id, lot.condition]
        for lot in lots
        if (lot.variant_id, lot.condition) in found
    }


def stock_value(lots: Sequence[InventoryLot], prices: Mapping[int, StockPrice]) -> StockValue:
    """Lo que sumarían las unidades disponibles a esos precios, antes de comisiones y envíos.

    Los precios DEMO no cuentan: no son dinero.
    """
    priced = [lot for lot in lots if lot.id in prices and not prices[lot.id].is_demo]
    units = sum(lot.quantity_available for lot in priced)
    return StockValue(
        sum(lot.quantity_available * prices[lot.id].price_minor for lot in priced),
        units,
        sum(lot.quantity_available for lot in lots) - units,
    )
