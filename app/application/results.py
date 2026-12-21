"""Comparación del beneficio estimado al comprar con el realizado al vender.

Solo se comparan ventas completadas y cobradas cuya compra se registró a partir de una
oportunidad. La estimación es la guardada entonces: no se recalcula con datos de hoy.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.application.inventory import list_sales, sale_realized_profit
from app.domain.models import Recommendation, SaleStatus
from app.infrastructure.database.models import Opportunity, Sale


@dataclass(frozen=True, slots=True)
class SaleResult:
    """Importes totales de la venta, no por unidad."""

    sale: Sale
    estimated_sale_minor: int
    actual_sale_minor: int
    estimated_cost_minor: int
    actual_cost_minor: int
    estimated_profit_minor: int
    realized_profit_minor: int
    uses_demo_data: bool

    @property
    def difference_minor(self) -> int:
        """Negativo si se ganó menos de lo estimado."""
        return self.realized_profit_minor - self.estimated_profit_minor


@dataclass(frozen=True, slots=True)
class ResultsReport:
    results: tuple[SaleResult, ...]
    without_estimate: int  # ventas cobradas que no se pueden comparar
    refunded: int  # no son beneficio realizado, pero tampoco salieron como se estimó
    currency: str | None  # ``None`` si no hay nada que comparar

    @property
    def estimated_profit_minor(self) -> int:
        return sum(r.estimated_profit_minor for r in self.results)

    @property
    def realized_profit_minor(self) -> int:
        return sum(r.realized_profit_minor for r in self.results)

    @property
    def difference_minor(self) -> int:
        return self.realized_profit_minor - self.estimated_profit_minor

    @property
    def below_estimate(self) -> int:
        return sum(r.difference_minor < 0 for r in self.results)


def _usable_estimate(sale: Sale, simulation: bool) -> Opportunity | None:
    estimate = sale.inventory_lot.purchase.opportunity
    if (
        estimate is None
        or estimate.currency != sale.currency
        or estimate.recommendation in (None, Recommendation.INSUFFICIENT_DATA.value)
        or estimate.estimated_profit_minor is None
        # Una estimación con datos ficticios no dice nada de una venta real.
        or (estimate.uses_demo_data and not simulation)
    ):
        return None
    return estimate


def compare_results(session: Session, *, simulation: bool) -> ResultsReport:
    """Ventas cobradas del modo activo frente a lo que se estimó al comprarlas."""
    results: list[SaleResult] = []
    without = refunded = 0
    for sale in list_sales(session, simulation=simulation):
        if sale.status == SaleStatus.REFUNDED.value:
            refunded += 1
        realized = sale_realized_profit(sale)
        if realized is None:
            continue
        estimate = _usable_estimate(sale, simulation)
        if estimate is None:
            without += 1
            continue
        units = sale.quantity  # las oportunidades se calculan por unidad
        results.append(
            SaleResult(
                sale=sale,
                estimated_sale_minor=estimate.estimated_sale_price_minor * units,
                actual_sale_minor=sale.gross_sale_minor,
                estimated_cost_minor=estimate.estimated_acquisition_cost_minor * units,
                actual_cost_minor=sale.inventory_lot.unit_cost_basis_minor * units,
                estimated_profit_minor=estimate.estimated_profit_minor * units,
                realized_profit_minor=realized,
                uses_demo_data=estimate.uses_demo_data,
            )
        )
    # Las oportunidades solo existen en una moneda, así que los totales no mezclan divisas.
    currency = results[0].sale.currency if results else None
    return ResultsReport(tuple(results), without, refunded, currency)
