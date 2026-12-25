"""Con un precio de compra, cuánto dejaría cada talla de un producto. No guarda nada."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.application.calculator import quote_sale
from app.application.comparison import PriceKind, compare_platforms
from app.domain.analysis_config import AnalysisConfig
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.database.models import Product, Variant


@dataclass(frozen=True, slots=True)
class SizeProfit:
    variants: tuple[Variant, ...]  # la misma talla, quizá escrita en varios sistemas
    sale_price_minor: int  # la mediana de sus ventas recientes
    sales: int
    is_demo: bool
    where: str  # la tarifa que más deja
    profit_minor: int
    roi_basis_points: int | None
    max_price_minor: int | None  # lo máximo que se puede pagar sin perder


def size_names(found: Sequence[SizeProfit]) -> list[str]:
    """Cómo llamar a cada talla. Si se repite, con su color y SKU para no confundirlas."""
    names = [" / ".join(dict.fromkeys(v.size for v in s.variants)) for s in found]
    return [
        name
        if names.count(name) == 1
        else " · ".join(filter(None, (name, s.variants[0].colorway, s.variants[0].sku)))
        for name, s in zip(names, found, strict=True)
    ]


def size_profits(
    session: Session,
    product: Product,
    *,
    acquisition: AcquisitionCosts,
    outbound_shipping_minor: int,
    config: AnalysisConfig,
    now: datetime,
) -> Sequence[SizeProfit]:
    """De más a menos beneficio. Solo tallas con ventas recientes; vacío si no hay tarifas."""
    compared = compare_platforms(session, product, PriceKind.SALES, config=config, now=now)
    found = []
    for size in compared.sizes:
        quotes = quote_sale(
            session,
            sale_price_minor=size.reference.price_minor,
            acquisition=acquisition,
            selling=SellingCosts(None, outbound_shipping_minor),
            roi_basis_points=0,
            config=config,
        )
        if not quotes or quotes[0].estimate.profit_minor is None:
            continue
        best = quotes[0]
        used = [size.prices[name] for name in size.reference.platforms]
        found.append(
            SizeProfit(
                variants=(size.variant, *size.same_size),
                sale_price_minor=size.reference.price_minor,
                sales=sum(price.samples for price in used),
                is_demo=any(price.is_demo for price in used),
                where=best.name,
                profit_minor=best.estimate.profit_minor,
                roi_basis_points=best.estimate.roi_basis_points,
                max_price_minor=best.break_even_minor,
            )
        )
    return sorted(found, key=lambda s: s.profit_minor, reverse=True)
