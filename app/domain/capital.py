"""Capital disponible y límites por operación. Reglas puras, en céntimos de EUR.

``disponible = presupuesto total - comprometido - reserva``. El dinero de una
venta no libera capital hasta que está liquidado.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from app.domain.models import Confidence
from app.domain.money import BASE_CURRENCY, Money

_CONFIDENCE_ORDER = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}


@dataclass(frozen=True, slots=True)
class CapitalLimits:
    """Límites elegidos por el usuario. ``None`` = sin límite configurado."""

    total_budget_minor: int | None = None
    reserve_minor: int = 0
    max_per_operation_minor: int | None = None
    max_committed_minor: int | None = None
    max_units_per_product: int | None = None
    min_profit_minor: int | None = None
    min_confidence: Confidence | None = None

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == "min_confidence" or value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field.name} debe ser un entero mayor o igual que 0")
        if self.total_budget_minor is not None and self.reserve_minor > self.total_budget_minor:
            raise ValueError("La reserva no puede superar el presupuesto total")


# Reparto inicial del proyecto (documento 06, §6): 500 € en total, de los que 200 € no se
# usan para comprar (80 de desarrollo, 70 de reserva y 50 sin comprometer).
PROJECT_BUDGET = CapitalLimits(total_budget_minor=50_000, reserve_minor=20_000)


@dataclass(frozen=True, slots=True)
class CapitalStatus:
    committed_minor: int
    limits: CapitalLimits
    # Monedas con dinero comprometido que no se puede sumar sin un tipo de cambio.
    other_currencies: tuple[str, ...] = ()

    @property
    def available_minor(self) -> int | None:
        """``None`` si no hay presupuesto. Puede ser negativo: ver ``integrity_error``."""
        if self.limits.total_budget_minor is None:
            return None
        return self.limits.total_budget_minor - self.committed_minor - self.limits.reserve_minor

    @property
    def integrity_error(self) -> str | None:
        available = self.available_minor
        if available is None or available >= 0:
            return None
        return (
            f"Error de integridad: el capital disponible es negativo ({_money(available)}). "
            "Lo comprometido y la reserva superan el presupuesto: revisa las compras "
            "registradas o los límites configurados."
        )


@dataclass(frozen=True, slots=True)
class LimitCheck:
    """``blocking`` impide registrar la operación salvo confirmación expresa."""

    blocking: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _money(minor: int) -> str:
    return str(Money(minor, BASE_CURRENCY))


def check_purchase(
    status: CapitalStatus,
    *,
    cost_minor: int,
    currency: str,
    units_after: int,
    estimated_profit_minor: int | None,
    confidence: Confidence | None,
) -> LimitCheck:
    """Compara una compra con los límites. ``units_after`` incluye las nuevas."""
    limits = status.limits
    blocking: list[str] = []
    warnings: list[str] = []
    if currency != BASE_CURRENCY:
        if limits.total_budget_minor is not None or limits.max_per_operation_minor is not None:
            warnings.append(
                f"La compra está en {currency}: no se puede comparar con límites en "
                f"{BASE_CURRENCY} ni cuenta como capital comprometido."
            )
    else:
        available = status.available_minor
        if available is not None and cost_minor > available:
            blocking.append(
                f"cuesta {_money(cost_minor)} y hay {_money(available)} de capital disponible"
            )
        maximum = limits.max_per_operation_minor
        if maximum is not None and cost_minor > maximum:
            blocking.append(f"supera el máximo por operación ({_money(maximum)})")
        maximum = limits.max_committed_minor
        if maximum is not None and status.committed_minor + cost_minor > maximum:
            blocking.append(f"supera el máximo comprometido ({_money(maximum)})")
    if limits.max_units_per_product is not None and units_after > limits.max_units_per_product:
        blocking.append(
            f"tendrías {units_after} unidades del producto y el máximo es "
            f"{limits.max_units_per_product}"
        )
    if limits.min_profit_minor is not None:
        if estimated_profit_minor is None:
            warnings.append("No hay beneficio estimado para comparar con tu mínimo.")
        elif estimated_profit_minor < limits.min_profit_minor:
            warnings.append(
                f"El beneficio estimado por unidad ({_money(estimated_profit_minor)}) no llega a "
                f"tu mínimo ({_money(limits.min_profit_minor)})."
            )
    if limits.min_confidence is not None:
        minimum = Confidence(limits.min_confidence)
        if confidence is None:
            warnings.append("No hay confianza calculada para comparar con tu mínimo.")
        elif _CONFIDENCE_ORDER[confidence] < _CONFIDENCE_ORDER[minimum]:
            warnings.append("La confianza de la estimación no llega a tu mínimo.")
    return LimitCheck(tuple(blocking), tuple(warnings))
