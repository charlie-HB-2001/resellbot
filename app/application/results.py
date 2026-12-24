"""Resultados de lo vendido y cobrado: frente a lo estimado al comprar, y por meses.

Solo se comparan ventas completadas y cobradas cuya compra se registró a partir de una
oportunidad. La estimación es la guardada entonces: no se recalcula con datos de hoy.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.application.inventory import (
    list_sales,
    sale_net_revenue,
    sale_realized_profit,
    sale_units_cost,
)
from app.domain.models import Recommendation, SaleStatus
from app.domain.profitability import return_on_cost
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
                actual_cost_minor=sale_units_cost(sale),
                estimated_profit_minor=estimate.estimated_profit_minor * units,
                realized_profit_minor=realized,
                uses_demo_data=estimate.uses_demo_data,
            )
        )
    # Las oportunidades solo existen en una moneda, así que los totales no mezclan divisas.
    currency = results[0].sale.currency if results else None
    return ResultsReport(tuple(results), without, refunded, currency)


# --- Por meses --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MonthResult:
    """Lo cobrado en un mes, en una sola moneda."""

    month: date  # su primer día
    currency: str
    sales: int
    units: int
    gross_minor: int
    selling_costs_minor: int  # comisiones, envíos, otros costes de venta y reembolsos parciales
    units_cost_minor: int
    profit_minor: int

    @property
    def roi_basis_points(self) -> int | None:
        return return_on_cost(self.profit_minor, self.units_cost_minor)


def monthly_results(session: Session, *, simulation: bool, timezone: ZoneInfo) -> list[MonthResult]:
    """Ventas cobradas por mes de cobro en hora local, del más reciente al más antiguo.

    Los meses sin ventas entre el primero y el último aparecen a cero.
    """
    by_month: dict[tuple[str, date], list[Sale]] = {}
    for sale in list_sales(session, simulation=simulation):
        if sale_realized_profit(sale) is not None:
            month = sale.settled_at.astimezone(timezone).date().replace(day=1)
            by_month.setdefault((sale.currency, month), []).append(sale)
    results: list[MonthResult] = []
    for currency in sorted({currency for currency, _ in by_month}):
        used = [month for own, month in by_month if own == currency]
        results += [
            _month_result(month, currency, by_month.get((currency, month), []))
            for month in _months_back(max(used), min(used))
        ]
    return results


def _months_back(last: date, first: date) -> Iterator[date]:
    while last >= first:
        yield last
        previous = last.month - 1
        last = last.replace(month=previous) if previous else date(last.year - 1, 12, 1)


def _month_result(month: date, currency: str, sales: list[Sale]) -> MonthResult:
    gross = sum(s.gross_sale_minor for s in sales)
    return MonthResult(
        month=month,
        currency=currency,
        sales=len(sales),
        units=sum(s.quantity for s in sales),
        gross_minor=gross,
        selling_costs_minor=gross - sum(sale_net_revenue(s) for s in sales),
        units_cost_minor=sum(sale_units_cost(s) for s in sales),
        profit_minor=sum(sale_realized_profit(s) for s in sales),
    )
