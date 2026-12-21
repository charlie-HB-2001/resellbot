"""Casos de uso de compras, existencias y ventas. El llamador hace ``commit``.

Todo se registra a mano: ninguna función compra ni vende en ninguna tienda.
Cada compra queda marcada como simulada o real según el modo activo al crearla,
y sus lotes y ventas heredan esa marca. Los dos mundos nunca se mezclan: solo se
listan, modifican y suman los registros del modo activo.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, joinedload

from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_changes,
    clean_text,
    get_or_fail,
    require_amounts,
    require_not_future,
)
from app.application.opportunities import OPEN_STATUSES, get_opportunity
from app.application.products import get_variant
from app.domain.models import (
    Condition,
    OpportunityStatus,
    PurchaseStatus,
    SaleStatus,
    is_realized_sale,
)
from app.domain.money import BASE_CURRENCY, Money, MoneyError, sum_money, validate_currency
from app.domain.profitability import (
    AcquisitionCosts,
    allocate_unit_costs,
    net_sale_revenue,
    realized_profit,
)
from app.infrastructure.database.models import InventoryLot, Purchase, Sale, Variant

P, S = PurchaseStatus, SaleStatus
PURCHASE_TRANSITIONS: dict[PurchaseStatus, frozenset[PurchaseStatus]] = {
    P.PLANNED: frozenset({P.ORDERED, P.SHIPPED, P.RECEIVED, P.CANCELLED}),
    P.ORDERED: frozenset({P.SHIPPED, P.RECEIVED, P.CANCELLED}),
    P.SHIPPED: frozenset({P.RECEIVED, P.CANCELLED}),
    P.RECEIVED: frozenset({P.RETURNED}),
    P.CANCELLED: frozenset(),
    P.RETURNED: frozenset(),
}
SALE_TRANSITIONS: dict[SaleStatus, frozenset[SaleStatus]] = {
    S.LISTED: frozenset({S.SOLD_PENDING, S.COMPLETED, S.CANCELLED}),
    S.SOLD_PENDING: frozenset({S.COMPLETED, S.CANCELLED}),
    S.COMPLETED: frozenset({S.REFUNDED}),
    S.REFUNDED: frozenset(),
    S.CANCELLED: frozenset(),
}
SOLD_STATUSES = frozenset({S.SOLD_PENDING, S.COMPLETED})
SALE_AMOUNTS = (
    "gross_sale_minor",
    "platform_fee_minor",
    "outbound_shipping_minor",
    "refund_minor",
    "other_costs_minor",
)
SALE_FIELDS = (*SALE_AMOUNTS, "status", "sold_at", "settled_at", "marketplace", "sale_reference")


def _check_mode(purchase: Purchase, simulation: bool) -> None:
    if purchase.is_simulated != simulation:
        kind = "simulado" if purchase.is_simulated else "real"
        active = "simulación" if simulation else "real"
        raise ConflictError(f"El registro es {kind} y la aplicación está en modo {active}")


# --- Compras ---------------------------------------------------------------


def create_purchase(
    session: Session,
    *,
    variant_id: int,
    quantity: int,
    unit_purchase_price_minor: int,
    simulation: bool,
    currency: str = BASE_CURRENCY,
    status: PurchaseStatus = PurchaseStatus.PLANNED,
    purchase_at: datetime | None = None,
    retailer: str | None = None,
    order_reference: str | None = None,
    inbound_shipping_minor: int = 0,
    taxes_minor: int = 0,
    other_costs_minor: int = 0,
    condition: Condition = Condition.NEW,
    opportunity_id: int | None = None,
) -> Purchase:
    """Anota una compra hecha (o planeada) por el usuario fuera de la aplicación."""
    variant = get_variant(session, variant_id)
    status = PurchaseStatus(status)
    if status in (PurchaseStatus.CANCELLED, PurchaseStatus.RETURNED):
        raise RuleViolation("Una compra nueva no puede empezar cancelada ni devuelta")
    if quantity < 1:
        raise RuleViolation("La cantidad debe ser al menos 1")
    require_amounts(
        unit_purchase_price_minor=unit_purchase_price_minor,
        inbound_shipping_minor=inbound_shipping_minor,
        taxes_minor=taxes_minor,
        other_costs_minor=other_costs_minor,
    )
    require_not_future("La fecha de compra", purchase_at)
    try:
        currency = validate_currency(currency)
    except MoneyError as exc:
        raise RuleViolation(str(exc)) from exc
    retailer, order_reference = clean_text(retailer), clean_text(order_reference)
    if order_reference:
        duplicate = session.scalar(
            select(Purchase).where(
                Purchase.variant_id == variant.id,
                Purchase.order_reference == order_reference,
                Purchase.retailer.is_not_distinct_from(retailer),
                Purchase.is_simulated == simulation,
                Purchase.status != PurchaseStatus.CANCELLED.value,
            )
        )
        if duplicate is not None:
            raise ConflictError(f"Ese pedido ya está registrado (compra {duplicate.id})")
    if purchase_at is None and status is not PurchaseStatus.PLANNED:
        purchase_at = datetime.now(UTC)
    purchase = Purchase(
        variant=variant,
        quantity=quantity,
        unit_purchase_price_minor=unit_purchase_price_minor,
        currency=currency,
        purchase_at=purchase_at,
        retailer=retailer,
        order_reference=order_reference,
        inbound_shipping_minor=inbound_shipping_minor,
        taxes_minor=taxes_minor,
        other_costs_minor=other_costs_minor,
        status=status.value,
        is_simulated=simulation,
    )
    session.add(purchase)
    session.flush()
    if opportunity_id is not None:
        _link_opportunity(session, purchase, opportunity_id)
    if status is PurchaseStatus.RECEIVED:
        _create_lots(session, purchase, condition)
    return purchase


def _link_opportunity(session: Session, purchase: Purchase, opportunity_id: int) -> None:
    opportunity = get_opportunity(session, opportunity_id)
    if opportunity.variant_id != purchase.variant_id:
        raise RuleViolation("La oportunidad es de otra variante")
    if opportunity.status not in OPEN_STATUSES:
        raise ConflictError(f"La oportunidad ya está cerrada ({opportunity.status})")
    # Una compra simulada no cierra la oportunidad: en la realidad sigue disponible.
    if not purchase.is_simulated:
        opportunity.status = OpportunityStatus.PURCHASED.value
        session.flush()


def purchase_total_cost(purchase: Purchase) -> int:
    return AcquisitionCosts(
        unit_price_minor=purchase.unit_purchase_price_minor,
        inbound_shipping_minor=purchase.inbound_shipping_minor,
        taxes_minor=purchase.taxes_minor,
        other_costs_minor=purchase.other_costs_minor,
        quantity=purchase.quantity,
    ).total_minor


def _create_lots(session: Session, purchase: Purchase, condition: Condition) -> None:
    for quantity, unit_cost in allocate_unit_costs(
        purchase_total_cost(purchase), purchase.quantity
    ):
        session.add(
            InventoryLot(
                purchase=purchase,
                variant=purchase.variant,
                quantity_acquired=quantity,
                quantity_available=quantity,
                unit_cost_basis_minor=unit_cost,
                currency=purchase.currency,
                condition=Condition(condition).value,
            )
        )
    session.flush()


def change_purchase_status(
    session: Session,
    purchase_id: int,
    status: PurchaseStatus,
    *,
    simulation: bool,
    condition: Condition = Condition.NEW,
) -> Purchase:
    """Avanza el estado. Al recibir se crean los lotes; al devolver se vacían."""
    purchase = get_or_fail(session, Purchase, purchase_id, "una compra")
    _check_mode(purchase, simulation)
    current, status = PurchaseStatus(purchase.status), PurchaseStatus(status)
    if status not in PURCHASE_TRANSITIONS[current]:
        raise ConflictError(f"Una compra no puede pasar de {current.value} a {status.value}")
    if status is PurchaseStatus.RETURNED:
        for lot in purchase.lots:
            active = any(sale.status != S.CANCELLED.value for sale in lot.sales)
            if active or lot.quantity_available != lot.quantity_acquired:
                raise ConflictError("No se puede devolver: hay unidades vendidas o anunciadas")
            lot.quantity_available = 0
    # Reserva atómica del cambio: si otra petición se adelantó, no se duplican lotes.
    changed = session.execute(
        update(Purchase)
        .where(Purchase.id == purchase.id, Purchase.status == current.value)
        .values(status=status.value)
    )
    if changed.rowcount != 1:
        raise ConflictError("La compra ha cambiado mientras tanto; vuelve a cargarla")
    if purchase.purchase_at is None and status is not PurchaseStatus.CANCELLED:
        purchase.purchase_at = datetime.now(UTC)
    if status is PurchaseStatus.RECEIVED:
        _create_lots(session, purchase, condition)
    session.flush()
    session.refresh(purchase)
    return purchase


def list_purchases(session: Session, *, simulation: bool) -> list[Purchase]:
    return list(
        session.scalars(
            select(Purchase)
            .options(joinedload(Purchase.variant).joinedload(Variant.product))
            .where(Purchase.is_simulated == simulation)
            .order_by(Purchase.id.desc())
        )
    )


# --- Existencias -----------------------------------------------------------


def list_lots(
    session: Session, *, simulation: bool, only_available: bool = True
) -> list[InventoryLot]:
    query = (
        select(InventoryLot)
        .join(Purchase)
        .options(joinedload(InventoryLot.variant).joinedload(Variant.product))
        .where(Purchase.is_simulated == simulation)
    )
    if only_available:
        query = query.where(InventoryLot.quantity_available > 0)
    return list(session.scalars(query.order_by(InventoryLot.id)))


def _take_stock(session: Session, lot: InventoryLot, quantity: int) -> None:
    taken = session.execute(
        update(InventoryLot)
        .where(InventoryLot.id == lot.id, InventoryLot.quantity_available >= quantity)
        .values(quantity_available=InventoryLot.quantity_available - quantity)
        .execution_options(synchronize_session=False)
    )
    if taken.rowcount != 1:
        raise ConflictError(f"No hay {quantity} unidades disponibles en el lote {lot.id}")
    session.refresh(lot)


def _return_stock(session: Session, lot: InventoryLot, quantity: int) -> None:
    session.execute(
        update(InventoryLot)
        .where(InventoryLot.id == lot.id)
        .values(quantity_available=InventoryLot.quantity_available + quantity)
        .execution_options(synchronize_session=False)
    )
    session.refresh(lot)


# --- Ventas ----------------------------------------------------------------


def _validate_sale(values: dict[str, Any], now: datetime) -> None:
    """Comprueba el estado final de una venta y completa ``sold_at`` si falta."""
    require_amounts(**{name: values[name] for name in SALE_AMOUNTS})
    require_not_future("La fecha de venta", values["sold_at"], now)
    require_not_future("La fecha de liquidación", values["settled_at"], now)
    status = SaleStatus(values["status"])
    if status in SOLD_STATUSES and values["sold_at"] is None:
        values["sold_at"] = min(values["settled_at"] or now, now)
    if values["settled_at"] is not None:
        if status not in (S.COMPLETED, S.REFUNDED):
            raise RuleViolation("Solo una venta completada puede estar liquidada")
        if values["settled_at"] < values["sold_at"]:
            raise RuleViolation("La liquidación no puede ser anterior a la venta")
    if values["refund_minor"] > values["gross_sale_minor"]:
        raise RuleViolation("El reembolso no puede superar el importe de la venta")
    if status is S.REFUNDED and values["refund_minor"] == 0:
        raise RuleViolation("Indica el importe reembolsado")
    if status not in (S.COMPLETED, S.REFUNDED) and values["refund_minor"]:
        raise RuleViolation("Solo una venta completada puede tener reembolso")


def create_sale(
    session: Session,
    *,
    inventory_lot_id: int,
    quantity: int,
    gross_sale_minor: int,
    simulation: bool,
    status: SaleStatus = SaleStatus.LISTED,
    platform_fee_minor: int = 0,
    outbound_shipping_minor: int = 0,
    other_costs_minor: int = 0,
    sold_at: datetime | None = None,
    settled_at: datetime | None = None,
    marketplace: str | None = None,
    sale_reference: str | None = None,
) -> Sale:
    """Anota un anuncio o una venta. Los importes son totales, no por unidad.

    Un anuncio (``listed``) no descuenta existencias; una venta sí.
    """
    lot = get_or_fail(session, InventoryLot, inventory_lot_id, "un lote")
    _check_mode(lot.purchase, simulation)
    status = SaleStatus(status)
    if status in (S.REFUNDED, S.CANCELLED):
        raise RuleViolation("Una venta nueva no puede empezar reembolsada ni cancelada")
    if quantity < 1:
        raise RuleViolation("La cantidad debe ser al menos 1")
    values: dict[str, Any] = {
        "status": status.value,
        "gross_sale_minor": gross_sale_minor,
        "platform_fee_minor": platform_fee_minor,
        "outbound_shipping_minor": outbound_shipping_minor,
        "refund_minor": 0,
        "other_costs_minor": other_costs_minor,
        "sold_at": sold_at,
        "settled_at": settled_at,
    }
    _validate_sale(values, datetime.now(UTC))
    if status in SOLD_STATUSES:
        _take_stock(session, lot, quantity)
    elif lot.quantity_available < quantity:
        raise ConflictError(f"No hay {quantity} unidades disponibles en el lote {lot.id}")
    sale = Sale(
        inventory_lot=lot,
        quantity=quantity,
        currency=lot.currency,
        marketplace=clean_text(marketplace),
        sale_reference=clean_text(sale_reference),
        **values,
    )
    session.add(sale)
    session.flush()
    return sale


def update_sale(
    session: Session,
    sale_id: int,
    changes: dict[str, Any],
    *,
    simulation: bool,
    restock: bool = False,
) -> Sale:
    """Cambia estado, importes o fechas de una venta.

    Una venta liquidada solo admite reembolsos: sus demás cifras quedan fijas.
    ``restock`` devuelve las unidades al lote cuando se reembolsa la venta.
    """
    check_changes(changes, SALE_FIELDS, (*SALE_AMOUNTS, "status"))
    sale = get_or_fail(session, Sale, sale_id, "una venta")
    lot = sale.inventory_lot
    _check_mode(lot.purchase, simulation)
    current = SaleStatus(sale.status)
    status = SaleStatus(changes.get("status", current))
    if not SALE_TRANSITIONS[current]:
        raise ConflictError(f"La venta ya está cerrada ({current.value})")
    if status is not current and status not in SALE_TRANSITIONS[current]:
        raise ConflictError(f"Una venta no puede pasar de {current.value} a {status.value}")
    if restock and status is not S.REFUNDED:
        raise RuleViolation("Solo se devuelven unidades al lote al reembolsar la venta")
    if is_realized_sale(current, sale.settled_at):
        frozen = {k for k in changes if k not in ("status", "refund_minor")}
        if frozen:
            raise ConflictError(
                f"La venta está liquidada; no se puede cambiar: {', '.join(sorted(frozen))}"
            )
    values = {name: getattr(sale, name) for name in SALE_FIELDS}
    values.update(changes, status=status.value)
    values["marketplace"] = clean_text(values["marketplace"])
    values["sale_reference"] = clean_text(values["sale_reference"])
    _validate_sale(values, datetime.now(UTC))

    if status is not current:
        changed = session.execute(
            update(Sale)
            .where(Sale.id == sale.id, Sale.status == current.value)
            .values(status=status.value)
        )
        if changed.rowcount != 1:
            raise ConflictError("La venta ha cambiado mientras tanto; vuelve a cargarla")
        if status in SOLD_STATUSES and current not in SOLD_STATUSES:
            _take_stock(session, lot, sale.quantity)
        elif current is S.SOLD_PENDING and status is S.CANCELLED or restock:
            _return_stock(session, lot, sale.quantity)
    for name, value in values.items():
        setattr(sale, name, value)
    session.flush()
    session.refresh(sale)
    return sale


def list_sales(session: Session, *, simulation: bool) -> list[Sale]:
    return list(
        session.scalars(
            select(Sale)
            .join(InventoryLot)
            .join(Purchase)
            .options(
                joinedload(Sale.inventory_lot)
                .joinedload(InventoryLot.variant)
                .joinedload(Variant.product)
            )
            .where(Purchase.is_simulated == simulation)
            .order_by(Sale.id.desc())
        )
    )


def sale_net_revenue(sale: Sale) -> int:
    return net_sale_revenue(
        sale.gross_sale_minor,
        sale.platform_fee_minor,
        sale.outbound_shipping_minor,
        sale.refund_minor,
        sale.other_costs_minor,
    )


def sale_realized_profit(sale: Sale) -> int | None:
    """Beneficio realizado, o ``None`` si la venta aún no cuenta como ingreso."""
    if not is_realized_sale(SaleStatus(sale.status), sale.settled_at):
        return None
    return realized_profit(
        sale_net_revenue(sale), sale.inventory_lot.unit_cost_basis_minor, sale.quantity
    )


# --- Resumen ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CurrencySummary:
    """Totales de una moneda. Nunca se suman monedas distintas."""

    currency: str
    units_in_stock: int
    stock_cost_minor: int
    realized_revenue_minor: int
    realized_profit_minor: int
    unsettled_sales: int
    # Resultado de caja de las ventas reembolsadas (costes no recuperados). No
    # incluye el coste de las unidades y no forma parte del beneficio realizado.
    refunded_net_minor: int


def inventory_summary(session: Session, *, simulation: bool) -> list[CurrencySummary]:
    lots = list_lots(session, simulation=simulation)
    sales = list_sales(session, simulation=simulation)

    def total(amounts: Iterable[int], currency: str) -> int:
        return sum_money((Money(a, currency) for a in amounts), currency).amount_minor

    summaries = []
    for currency in sorted({r.currency for r in (*lots, *sales)}):
        own_lots = [lot for lot in lots if lot.currency == currency]
        own_sales = [sale for sale in sales if sale.currency == currency]
        realized = [s for s in own_sales if sale_realized_profit(s) is not None]
        summaries.append(
            CurrencySummary(
                currency=currency,
                units_in_stock=sum(lot.quantity_available for lot in own_lots),
                stock_cost_minor=total(
                    (x.unit_cost_basis_minor * x.quantity_available for x in own_lots), currency
                ),
                realized_revenue_minor=total((sale_net_revenue(s) for s in realized), currency),
                realized_profit_minor=total((sale_realized_profit(s) for s in realized), currency),
                unsettled_sales=sum(
                    SaleStatus(s.status) in SOLD_STATUSES and s.settled_at is None
                    for s in own_sales
                ),
                refunded_net_minor=total(
                    (sale_net_revenue(s) for s in own_sales if s.status == S.REFUNDED.value),
                    currency,
                ),
            )
        )
    return summaries
