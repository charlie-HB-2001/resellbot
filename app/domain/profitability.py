"""Cálculo puro de costes, beneficio y rentabilidad.

Todo en céntimos enteros y sin ``float``. Los porcentajes se expresan en puntos
básicos (1 % = 100 pb). El beneficio *estimado* (previo a vender) y el
*realizado* (venta liquidada) se calculan con funciones distintas para que
nunca se confundan.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.models import ObservationType

BASIS_POINTS = 10_000
SALES_WINDOW = timedelta(days=90)
ASKS_WINDOW = timedelta(days=30)


class ProfitabilityError(ValueError):
    """Datos insuficientes o inválidos para calcular la rentabilidad."""


def _check_non_negative(obj: object, names: Sequence[str]) -> None:
    for name in names:
        value = getattr(obj, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProfitabilityError(f"{name} debe ser un entero mayor o igual que 0")


def _divide_half_up(numerator: int, denominator: int) -> int:
    """División entera con redondeo al más cercano (los empates, hacia arriba)."""
    return (2 * numerator + denominator) // (2 * denominator)


@dataclass(frozen=True, slots=True)
class AcquisitionCosts:
    """Coste total de adquirir ``quantity`` unidades."""

    unit_price_minor: int
    inbound_shipping_minor: int = 0
    taxes_minor: int = 0
    other_costs_minor: int = 0
    quantity: int = 1

    def __post_init__(self) -> None:
        _check_non_negative(self, tuple(self.__dataclass_fields__))
        if self.quantity < 1:
            raise ProfitabilityError("quantity debe ser al menos 1")

    @property
    def total_minor(self) -> int:
        return (
            self.unit_price_minor * self.quantity
            + self.inbound_shipping_minor
            + self.taxes_minor
            + self.other_costs_minor
        )


@dataclass(frozen=True, slots=True)
class SellingCosts:
    """Supuestos de coste de venta. La comisión depende del precio de venta."""

    fee_basis_points: int
    outbound_shipping_minor: int
    fixed_fee_minor: int = 0
    other_costs_minor: int = 0

    def __post_init__(self) -> None:
        _check_non_negative(self, tuple(self.__dataclass_fields__))
        if self.fee_basis_points > BASIS_POINTS:
            raise ProfitabilityError("La comisión no puede superar el 100 %")

    def fees_minor(self, sale_price_minor: int) -> int:
        percentage = _divide_half_up(sale_price_minor * self.fee_basis_points, BASIS_POINTS)
        return percentage + self.fixed_fee_minor


@dataclass(frozen=True, slots=True)
class ProfitEstimate:
    """Estimación previa a la venta. No es un beneficio realizado."""

    sale_price_minor: int
    fees_minor: int
    shipping_minor: int
    other_costs_minor: int
    acquisition_cost_minor: int
    profit_minor: int
    roi_basis_points: int


def estimate_profit(
    sale_price_minor: int, acquisition: AcquisitionCosts, selling: SellingCosts
) -> ProfitEstimate:
    """Beneficio = venta - comisiones - envío - otros - coste; ROI = beneficio / coste."""
    if sale_price_minor <= 0:
        raise ProfitabilityError("El precio de venta estimado debe ser positivo")
    cost = acquisition.total_minor
    if cost <= 0:
        raise ProfitabilityError("El coste de adquisición debe ser positivo para calcular el ROI")
    fees = selling.fees_minor(sale_price_minor)
    profit = (
        sale_price_minor - fees - selling.outbound_shipping_minor - selling.other_costs_minor - cost
    )
    return ProfitEstimate(
        sale_price_minor=sale_price_minor,
        fees_minor=fees,
        shipping_minor=selling.outbound_shipping_minor,
        other_costs_minor=selling.other_costs_minor,
        acquisition_cost_minor=cost,
        profit_minor=profit,
        roi_basis_points=_divide_half_up(profit * BASIS_POINTS, cost),
    )


@dataclass(frozen=True, slots=True)
class PricePoint:
    price_minor: int
    observed_at: datetime
    observation_type: ObservationType


class PriceBasis(StrEnum):
    COMPLETED_SALES = "completed_sales"
    ASKING_PRICES = "asking_prices"


@dataclass(frozen=True, slots=True)
class SalePriceEstimate:
    price_minor: int
    basis: PriceBasis
    sample_size: int
    latest_age_days: int
    dispersion_basis_points: int  # (máximo - mínimo) / mediana


def _median(prices: Sequence[int]) -> int:
    ordered = sorted(prices)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) // 2


def estimate_sale_price(points: Sequence[PricePoint], as_of: datetime) -> SalePriceEstimate | None:
    """Precio de venta esperado a partir de observaciones de una misma moneda.

    1. Mediana de las ventas completadas de los últimos 90 días.
    2. Si no hay ninguna, el anuncio o ask más barato de los últimos 30 días:
       es un precio pedido, no una venta, y el resultado lo indica en ``basis``.
    3. Si tampoco hay, ``None``: no se inventa un precio.
    """

    def recent(types: set[ObservationType], window: timedelta) -> list[PricePoint]:
        return [
            p
            for p in points
            if p.observation_type in types and as_of - window <= p.observed_at <= as_of
        ]

    basis = PriceBasis.COMPLETED_SALES
    chosen = recent({ObservationType.COMPLETED_SALE}, SALES_WINDOW)
    if not chosen:
        basis = PriceBasis.ASKING_PRICES
        chosen = recent({ObservationType.ACTIVE_LISTING, ObservationType.ASK}, ASKS_WINDOW)
    if not chosen:
        return None
    prices = [p.price_minor for p in chosen]
    median = _median(prices)
    return SalePriceEstimate(
        price_minor=median if basis is PriceBasis.COMPLETED_SALES else min(prices),
        basis=basis,
        sample_size=len(prices),
        latest_age_days=(as_of - max(p.observed_at for p in chosen)).days,
        dispersion_basis_points=_divide_half_up((max(prices) - min(prices)) * BASIS_POINTS, median),
    )


def allocate_unit_costs(total_minor: int, quantity: int) -> list[tuple[int, int]]:
    """Reparte un coste total entre unidades sin perder ni inventar céntimos.

    Devuelve pares ``(unidades, coste unitario)``. Si la división no es exacta,
    hay dos grupos que difieren en un céntimo: 100 entre 3 → [(1, 34), (2, 33)].
    """
    if quantity < 1 or total_minor < 0:
        raise ProfitabilityError("Cantidad o coste total no válidos")
    base, remainder = divmod(total_minor, quantity)
    groups = [(remainder, base + 1), (quantity - remainder, base)]
    return [group for group in groups if group[0] > 0]


def net_sale_revenue(
    gross_minor: int,
    platform_fee_minor: int,
    outbound_shipping_minor: int,
    refund_minor: int,
    other_costs_minor: int,
) -> int:
    """Ingreso neto: cobrado menos comisiones, envío, devoluciones y otros costes."""
    return (
        gross_minor
        - platform_fee_minor
        - outbound_shipping_minor
        - refund_minor
        - other_costs_minor
    )


def realized_profit(net_revenue_minor: int, unit_cost_minor: int, quantity: int) -> int:
    """Beneficio realizado. Solo tiene sentido para ventas completadas y liquidadas."""
    return net_revenue_minor - unit_cost_minor * quantity
