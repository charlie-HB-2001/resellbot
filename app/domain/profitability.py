"""Cálculo puro de costes, beneficio y rentabilidad.

Todo en céntimos enteros y sin ``float``. Los porcentajes se expresan en puntos
básicos (1 % = 100 pb). El beneficio *estimado* (previo a vender) y el
*realizado* (venta liquidada) se calculan con funciones distintas para que
nunca se confundan. Un coste desconocido es ``None``, nunca 0: sin él no hay
beneficio estimado.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from app.domain.analysis_config import AnalysisConfig
from app.domain.pricing import BASIS_POINTS, SalePriceEstimate, divide_half_up


class ProfitabilityError(ValueError):
    """Datos inválidos para calcular la rentabilidad."""


def _check_non_negative(obj: object, names: Sequence[str], optional: Sequence[str] = ()) -> None:
    for name in names:
        value = getattr(obj, name)
        if value is None and name in optional:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProfitabilityError(f"{name} debe ser un entero mayor o igual que 0")


@dataclass(frozen=True, slots=True)
class AcquisitionCosts:
    """Coste total de adquirir ``quantity`` unidades. ``None`` = desconocido."""

    unit_price_minor: int | None
    inbound_shipping_minor: int | None = 0
    taxes_minor: int = 0
    other_costs_minor: int = 0
    quantity: int = 1

    def __post_init__(self) -> None:
        _check_non_negative(
            self,
            tuple(self.__dataclass_fields__),
            optional=("unit_price_minor", "inbound_shipping_minor"),
        )
        if self.quantity < 1:
            raise ProfitabilityError("quantity debe ser al menos 1")

    @property
    def total_minor(self) -> int | None:
        if self.unit_price_minor is None or self.inbound_shipping_minor is None:
            return None
        return (
            self.unit_price_minor * self.quantity
            + self.inbound_shipping_minor
            + self.taxes_minor
            + self.other_costs_minor
        )


@dataclass(frozen=True, slots=True)
class SellingCosts:
    """Costes de venta. La comisión depende del precio; ``None`` = desconocido."""

    fee_basis_points: int | None
    outbound_shipping_minor: int | None
    fixed_fee_minor: int = 0
    other_costs_minor: int = 0

    def __post_init__(self) -> None:
        _check_non_negative(
            self,
            tuple(self.__dataclass_fields__),
            optional=("fee_basis_points", "outbound_shipping_minor"),
        )
        if self.fee_basis_points is not None and self.fee_basis_points > BASIS_POINTS:
            raise ProfitabilityError("La comisión no puede superar el 100 %")

    def fees_minor(self, sale_price_minor: int) -> int | None:
        if self.fee_basis_points is None:
            return None
        percentage = divide_half_up(sale_price_minor * self.fee_basis_points, BASIS_POINTS)
        return percentage + self.fixed_fee_minor


def missing_costs(acquisition: AcquisitionCosts, selling: SellingCosts) -> tuple[str, ...]:
    """Nombres legibles de los costes desconocidos."""
    checks = (
        ("precio de compra", acquisition.unit_price_minor),
        ("envío de entrada", acquisition.inbound_shipping_minor),
        ("comisión de venta", selling.fee_basis_points),
        ("envío de salida", selling.outbound_shipping_minor),
    )
    return tuple(name for name, value in checks if value is None)


@dataclass(frozen=True, slots=True)
class ProfitEstimate:
    """Estimación previa a la venta. No es un beneficio realizado."""

    sale_price_minor: int
    fees_minor: int | None
    shipping_minor: int | None
    other_costs_minor: int
    return_reserve_minor: int
    acquisition_cost_minor: int | None
    profit_minor: int | None  # ``None`` si falta algún coste
    roi_basis_points: int | None  # ``None`` si el coste es 0 o desconocido
    margin_basis_points: int | None  # beneficio sobre el precio de venta

    @property
    def net_revenue_minor(self) -> int | None:
        """Lo que quedaría de la venta antes de restar la compra. ``None`` si falta algún coste."""
        if self.fees_minor is None or self.shipping_minor is None:
            return None
        return (
            self.sale_price_minor
            - self.fees_minor
            - self.shipping_minor
            - self.other_costs_minor
            - self.return_reserve_minor
        )


def return_on_cost(profit_minor: int, cost_minor: int) -> int | None:
    """ROI en puntos básicos, o ``None`` si no hubo coste con el que compararlo."""
    return divide_half_up(profit_minor * BASIS_POINTS, cost_minor) if cost_minor > 0 else None


def estimate_profit(
    sale_price_minor: int,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    return_reserve_basis_points: int = 0,
) -> ProfitEstimate:
    """Beneficio = venta - comisión - envío - otros - reserva por devoluciones - coste."""
    if sale_price_minor <= 0:
        raise ProfitabilityError("El precio de venta estimado debe ser positivo")
    cost = acquisition.total_minor
    fees = selling.fees_minor(sale_price_minor)
    shipping = selling.outbound_shipping_minor
    reserve = divide_half_up(sale_price_minor * return_reserve_basis_points, BASIS_POINTS)
    profit = roi = margin = None
    if cost is not None and fees is not None and shipping is not None:
        profit = sale_price_minor - fees - shipping - selling.other_costs_minor - reserve - cost
        margin = divide_half_up(profit * BASIS_POINTS, sale_price_minor)
        roi = return_on_cost(profit, cost)
    return ProfitEstimate(
        sale_price_minor=sale_price_minor,
        fees_minor=fees,
        shipping_minor=shipping,
        other_costs_minor=selling.other_costs_minor,
        return_reserve_minor=reserve,
        acquisition_cost_minor=cost,
        profit_minor=profit,
        roi_basis_points=roi,
        margin_basis_points=margin,
    )


def max_unit_price(
    estimate: ProfitEstimate, acquisition: AcquisitionCosts, roi_basis_points: int = 0
) -> int | None:
    """Lo máximo que se puede pagar por unidad para lograr ese ROI; con 0, para no perder dinero.

    Se redondea hacia abajo. ``None`` si falta algún coste o si ni regalado compensaría. No
    depende del precio de compra indicado, que puede ser desconocido.
    """
    if acquisition.quantity != 1 or roi_basis_points < 0:
        raise ProfitabilityError("Se calcula para una unidad y un ROI de 0 o más")
    net, inbound = estimate.net_revenue_minor, acquisition.inbound_shipping_minor
    if net is None or inbound is None:
        return None
    affordable = net * BASIS_POINTS // (BASIS_POINTS + roi_basis_points)
    price = affordable - inbound - acquisition.taxes_minor - acquisition.other_costs_minor
    return price if price >= 0 else None


def min_sale_price(
    unit_cost_minor: int,
    selling: SellingCosts,
    roi_basis_points: int = 0,
    return_reserve_basis_points: int = 0,
) -> int | None:
    """Precio de venta más bajo que logra ese ROI; con 0, el que no pierde dinero.

    ``None`` si falta algún coste o si comisión y reserva se llevan toda la venta.
    """
    if unit_cost_minor < 0 or roi_basis_points < 0:
        raise ProfitabilityError("El coste y el ROI no pueden ser negativos")
    if selling.fee_basis_points is None or selling.outbound_shipping_minor is None:
        return None
    kept = BASIS_POINTS - selling.fee_basis_points - return_reserve_basis_points
    if kept <= 0:
        return None
    free = AcquisitionCosts(0)

    def net(price: int) -> int:
        return estimate_profit(price, free, selling, return_reserve_basis_points).net_revenue_minor

    needed = -(-unit_cost_minor * (BASIS_POINTS + roi_basis_points) // BASIS_POINTS)
    fixed = selling.outbound_shipping_minor + selling.fixed_fee_minor + selling.other_costs_minor
    # La fórmula exacta puede fallar por el redondeo de la comisión y la reserva: se ajusta.
    price = max((needed + fixed) * BASIS_POINTS // kept, 1)
    while net(price) < needed:
        price += 1
    while price > 1 and net(price - 1) >= needed:
        price -= 1
    return price


class Scenario(StrEnum):
    CONSERVATIVE = "conservative"
    BASE = "base"
    OPTIMISTIC = "optimistic"


def with_higher_costs(selling: SellingCosts, uplift_basis_points: int) -> SellingCosts:
    """Costes de venta aumentados, redondeando siempre hacia arriba."""

    def raised(value: int | None) -> int | None:
        if value is None:
            return None
        return -(-value * (BASIS_POINTS + uplift_basis_points) // BASIS_POINTS)

    fee = raised(selling.fee_basis_points)
    return replace(
        selling,
        fee_basis_points=None if fee is None else min(fee, BASIS_POINTS),
        outbound_shipping_minor=raised(selling.outbound_shipping_minor),
        fixed_fee_minor=raised(selling.fixed_fee_minor),
        other_costs_minor=raised(selling.other_costs_minor),
    )


def estimate_scenarios(
    price: SalePriceEstimate,
    acquisition: AcquisitionCosts,
    selling: SellingCosts,
    config: AnalysisConfig,
) -> dict[Scenario, ProfitEstimate]:
    """Conservador: precio bajo y costes altos. Base: mediana. Optimista: precio alto."""
    reserve = config.return_reserve_basis_points
    higher = with_higher_costs(selling, config.conservative_cost_uplift_basis_points)
    return {
        Scenario.CONSERVATIVE: estimate_profit(price.low_minor, acquisition, higher, reserve),
        Scenario.BASE: estimate_profit(price.base_minor, acquisition, selling, reserve),
        Scenario.OPTIMISTIC: estimate_profit(price.high_minor, acquisition, selling, reserve),
    }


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
