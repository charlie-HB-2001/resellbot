"""Casos de uso de compras, existencias y ventas. El llamador hace ``commit``.

Todo se registra a mano: ninguna función compra ni vende en ninguna tienda.
Una compra que supera un límite de capital se rechaza, salvo que se confirme de forma
expresa. Los cambios y correcciones dejan historial (``app.application.history``).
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.application.capital import (
    COMMITTING_STATUSES,
    LimitExceededError,
    check_limits,
    purchase_total_cost,
)
from app.application.errors import (
    ConflictError,
    RuleViolation,
    check_changes,
    clean_text,
    get_or_fail,
    require_amounts,
    require_not_future,
    require_text,
)
from app.application.history import record_change
from app.application.opportunities import OPEN_STATUSES, get_opportunity
from app.application.products import get_variant
from app.domain.capital import CapitalLimits
from app.domain.models import (
    ChangeKind,
    Condition,
    OpportunityStatus,
    PurchaseStatus,
    RecordType,
    SaleStatus,
    is_realized_sale,
)
from app.domain.money import BASE_CURRENCY, Money, MoneyError, sum_money, validate_currency
from app.domain.profitability import (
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
LIMIT_PREFIX = "Límite de capital: "
SOLD_STATUSES = frozenset({S.SOLD_PENDING, S.COMPLETED})
SALE_AMOUNTS = (
    "gross_sale_minor",
    "platform_fee_minor",
    "outbound_shipping_minor",
    "refund_minor",
    "other_costs_minor",
)
SALE_CORRECTABLE = (*SALE_AMOUNTS, "sold_at", "settled_at", "marketplace", "sale_reference")
SALE_FIELDS = (*SALE_CORRECTABLE, "status")
PURCHASE_COSTS = (
    "unit_purchase_price_minor",
    "inbound_shipping_minor",
    "taxes_minor",
    "other_costs_minor",
)
PURCHASE_CORRECTABLE = (
    *PURCHASE_COSTS,
    "quantity",
    "purchase_at",
    "return_by_at",
    "retailer",
    "order_reference",
)


def _check_mode(purchase: Purchase, simulation: bool) -> None:
    if purchase.is_simulated != simulation:
        kind = "simulado" if purchase.is_simulated else "real"
        active = "simulación" if simulation else "real"
        raise ConflictError(f"El registro es {kind} y la aplicación está en modo {active}")


def _already_created[T: (Purchase, Sale)](
    session: Session, model: type[T], key: str | None, expected: dict[str, Any]
) -> T | None:
    """Registro creado antes con la misma clave: repetir una acción no lo duplica."""
    if key is None:
        return None
    if not key.strip() or len(key) > 64:
        raise RuleViolation("La clave de idempotencia debe tener entre 1 y 64 caracteres")
    record = session.scalar(select(model).where(model.idempotency_key == key))
    if record is None:
        return None
    if any(getattr(record, name) != value for name, value in expected.items()):
        raise ConflictError("Esa clave de idempotencia ya se usó con otros datos")
    return record


def _flush_new(session: Session) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        # Otra petición con la misma clave se adelantó entre la consulta y el guardado.
        raise ConflictError("La operación ya se estaba registrando; vuelve a cargarla") from exc


# --- Compras ---------------------------------------------------------------


def _find_order(
    session: Session,
    *,
    variant_id: int,
    retailer: str | None,
    order_reference: str | None,
    simulation: bool,
    exclude_id: int = 0,
) -> Purchase | None:
    if not order_reference:
        return None
    closed = [PurchaseStatus.CANCELLED.value, PurchaseStatus.RETURNED.value]
    return session.scalar(
        select(Purchase)
        .where(
            Purchase.variant_id == variant_id,
            Purchase.order_reference == order_reference,
            Purchase.retailer.is_not_distinct_from(retailer),
            Purchase.is_simulated == simulation,
            Purchase.status.not_in(closed),
            Purchase.id != exclude_id,
        )
        .limit(1)
    )


def _apply_limits(
    session: Session,
    purchase: Purchase,
    variant: Variant,
    limits: CapitalLimits,
    *,
    committing: bool,
    ignore: bool,
    opportunity_id: int | None = None,
) -> tuple[str, ...]:
    """Devuelve los avisos, o lanza ``LimitExceededError`` si la compra no cabe.

    Planear una compra no compromete dinero: ahí los límites solo avisan.
    """
    check = check_limits(
        session,
        limits,
        variant=variant,
        quantity=purchase.quantity,
        cost_minor=purchase_total_cost(purchase),
        currency=purchase.currency,
        simulation=purchase.is_simulated,
        opportunity_id=opportunity_id,
    )
    exceeded = "; ".join(check.blocking)
    if not exceeded:
        return check.warnings
    if committing and not ignore:
        raise LimitExceededError(
            f"Compra no registrada: {exceeded}. Si ya la has hecho, confírmalo para "
            "registrarla igualmente."
        )
    return (f"{LIMIT_PREFIX}{exceeded}.", *check.warnings)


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
    return_by_at: datetime | None = None,
    retailer: str | None = None,
    order_reference: str | None = None,
    inbound_shipping_minor: int = 0,
    taxes_minor: int = 0,
    other_costs_minor: int = 0,
    condition: Condition = Condition.NEW,
    opportunity_id: int | None = None,
    limits: CapitalLimits | None = None,
    ignore_limits: bool = False,
    idempotency_key: str | None = None,
) -> Purchase:
    """Anota una compra hecha (o planeada) por el usuario fuera de la aplicación.

    Con una ``idempotency_key`` ya usada devuelve la compra existente.
    """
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
    existing = _already_created(
        session,
        Purchase,
        idempotency_key,
        {
            "variant_id": variant.id,
            "quantity": quantity,
            "unit_purchase_price_minor": unit_purchase_price_minor,
            "currency": currency,
            "is_simulated": simulation,
        },
    )
    if existing is not None:
        return existing
    duplicate = _find_order(
        session,
        variant_id=variant.id,
        retailer=retailer,
        order_reference=order_reference,
        simulation=simulation,
    )
    if duplicate is not None:
        raise ConflictError(f"Ese pedido ya está registrado (compra {duplicate.id})")
    if purchase_at is None and status is not PurchaseStatus.PLANNED:
        purchase_at = datetime.now(UTC)
    _check_return_by(return_by_at, purchase_at)
    purchase = Purchase(
        variant_id=variant.id,
        quantity=quantity,
        unit_purchase_price_minor=unit_purchase_price_minor,
        currency=currency,
        purchase_at=purchase_at,
        return_by_at=return_by_at,
        retailer=retailer,
        order_reference=order_reference,
        inbound_shipping_minor=inbound_shipping_minor,
        taxes_minor=taxes_minor,
        other_costs_minor=other_costs_minor,
        status=status.value,
        is_simulated=simulation,
        idempotency_key=idempotency_key,
    )
    committing = status in COMMITTING_STATUSES
    warnings: tuple[str, ...] = ()
    if limits is not None:
        # Se comprueba antes de guardarla, para que no cuente como ya comprometida.
        warnings = _apply_limits(
            session,
            purchase,
            variant,
            limits,
            committing=committing,
            ignore=ignore_limits,
            opportunity_id=opportunity_id,
        )
    session.add(purchase)
    _flush_new(session)
    _note_override(session, purchase, warnings, committing=committing)
    if opportunity_id is not None:
        _link_opportunity(session, purchase, opportunity_id)
    if status is PurchaseStatus.RECEIVED:
        _create_lots(session, purchase, condition)
    return purchase


def _note_override(
    session: Session, purchase: Purchase, warnings: tuple[str, ...], *, committing: bool
) -> None:
    """Deja los avisos a mano de quien llama y anota el límite superado a sabiendas."""
    purchase.limit_warnings = warnings
    if committing and warnings and warnings[0].startswith(LIMIT_PREFIX):
        record_change(
            session,
            RecordType.PURCHASE,
            purchase.id,
            ChangeKind.LIMIT_OVERRIDE,
            reason=warnings[0],
        )


def _link_opportunity(session: Session, purchase: Purchase, opportunity_id: int) -> None:
    opportunity = get_opportunity(session, opportunity_id)
    if opportunity.variant_id != purchase.variant_id:
        raise RuleViolation("La oportunidad es de otra variante")
    if opportunity.status not in OPEN_STATUSES:
        raise ConflictError(f"La oportunidad ya está cerrada ({opportunity.status})")
    # Se conserva para comparar después lo estimado con lo realizado.
    purchase.opportunity = opportunity
    _close_opportunity(purchase)
    session.flush()


def _close_opportunity(purchase: Purchase) -> None:
    """Cierra la oportunidad al pedir la compra.

    Planearla no la cierra, y una compra simulada tampoco: en la realidad sigue disponible.
    """
    opportunity = purchase.opportunity
    if (
        opportunity is not None
        and not purchase.is_simulated
        and purchase.status in COMMITTING_STATUSES
        and opportunity.status in OPEN_STATUSES
    ):
        opportunity.status = OpportunityStatus.PURCHASED.value


def _check_return_by(return_by_at: datetime | None, purchase_at: datetime | None) -> None:
    if return_by_at is None:
        return
    if return_by_at.tzinfo is None:
        raise RuleViolation("El plazo de devolución debe incluir zona horaria")
    if purchase_at is not None and return_by_at < purchase_at:
        raise RuleViolation("El plazo de devolución no puede acabar antes de la compra")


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
    limits: CapitalLimits | None = None,
    ignore_limits: bool = False,
) -> Purchase:
    """Avanza el estado. Al recibir se crean los lotes; al devolver se vacían."""
    purchase = get_or_fail(session, Purchase, purchase_id, "una compra")
    _check_mode(purchase, simulation)
    current, status = PurchaseStatus(purchase.status), PurchaseStatus(status)
    if status not in PURCHASE_TRANSITIONS[current]:
        raise ConflictError(f"Una compra no puede pasar de {current.value} a {status.value}")
    warnings: tuple[str, ...] = ()
    committing = current is PurchaseStatus.PLANNED and status in COMMITTING_STATUSES
    if limits is not None and committing:
        warnings = _apply_limits(
            session, purchase, purchase.variant, limits, committing=True, ignore=ignore_limits
        )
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
    record_change(
        session,
        RecordType.PURCHASE,
        purchase.id,
        ChangeKind.STATUS,
        before={"status": current.value},
        after={"status": status.value},
    )
    session.refresh(purchase)
    _close_opportunity(purchase)
    _note_override(session, purchase, warnings, committing=committing)
    return purchase


def correct_purchase(
    session: Session, purchase_id: int, changes: dict[str, Any], *, reason: str, simulation: bool
) -> Purchase:
    """Corrige un error al anotar la compra y guarda el valor anterior y el motivo.

    Si ya se recibió, el coste corregido se reparte de nuevo entre sus lotes, y con él
    cambia el beneficio de sus ventas. La cantidad solo se corrige antes de recibirla.
    """
    reason = require_text(reason, "El motivo de la corrección")
    check_changes(changes, PURCHASE_CORRECTABLE, (*PURCHASE_COSTS, "quantity"))
    purchase = get_or_fail(session, Purchase, purchase_id, "una compra")
    _check_mode(purchase, simulation)
    status = PurchaseStatus(purchase.status)
    if status in (PurchaseStatus.CANCELLED, PurchaseStatus.RETURNED):
        raise ConflictError(f"La compra ya está cerrada ({status.value})")
    before = {name: getattr(purchase, name) for name in changes}
    after = dict(changes)
    for name in ("retailer", "order_reference"):
        if name in after:
            after[name] = clean_text(after[name])
    require_amounts(**{name: after[name] for name in PURCHASE_COSTS if name in after})
    require_not_future("La fecha de compra", after.get("purchase_at"))
    if after.get("purchase_at", purchase.purchase_at) is None and status is not P.PLANNED:
        raise RuleViolation("Una compra ya hecha necesita su fecha")
    if "return_by_at" in after or "purchase_at" in after:
        _check_return_by(
            after.get("return_by_at", purchase.return_by_at),
            after.get("purchase_at", purchase.purchase_at),
        )
    if after.get("quantity", purchase.quantity) != purchase.quantity:
        if after["quantity"] < 1:
            raise RuleViolation("La cantidad debe ser al menos 1")
        if status is PurchaseStatus.RECEIVED:
            raise ConflictError(
                "La cantidad no se puede corregir después de recibir la compra: márcala como "
                "devuelta y regístrala de nuevo"
            )
    duplicate = _find_order(
        session,
        variant_id=purchase.variant_id,
        retailer=after.get("retailer", purchase.retailer),
        order_reference=after.get("order_reference", purchase.order_reference),
        simulation=simulation,
        exclude_id=purchase.id,
    )
    if duplicate is not None:
        raise ConflictError(f"Ese pedido ya está registrado (compra {duplicate.id})")
    for name, value in after.items():
        setattr(purchase, name, value)
    if status is PurchaseStatus.RECEIVED and any(
        before[name] != after[name] for name in PURCHASE_COSTS if name in after
    ):
        _reallocate_costs(session, purchase)
    session.flush()
    record_change(
        session,
        RecordType.PURCHASE,
        purchase.id,
        ChangeKind.CORRECTION,
        before=before,
        after=after,
        reason=reason,
    )
    return purchase


def _reallocate_costs(session: Session, purchase: Purchase) -> None:
    """Reparte el coste corregido entre los lotes existentes sin perder céntimos."""
    base, extra = divmod(purchase_total_cost(purchase), purchase.quantity)
    # ``extra`` unidades cuestan un céntimo más. Un lote solo se divide si tiene
    # unidades libres: las vendidas o anunciadas no cambian de lote.
    for lot in sorted(purchase.lots, key=lambda x: x.id):
        lot.unit_cost_basis_minor = base
        if extra == 0:
            continue
        if lot.quantity_acquired <= extra:
            lot.unit_cost_basis_minor = base + 1
            extra -= lot.quantity_acquired
        elif lot.quantity_available - listed_units(lot) >= extra:
            lot.quantity_acquired -= extra
            lot.quantity_available -= extra
            session.add(
                InventoryLot(
                    purchase=purchase,
                    variant_id=lot.variant_id,
                    quantity_acquired=extra,
                    quantity_available=extra,
                    unit_cost_basis_minor=base + 1,
                    currency=lot.currency,
                    condition=lot.condition,
                )
            )
            extra = 0
    if extra:
        raise ConflictError(
            "El coste no se puede repartir en céntimos exactos entre unidades ya vendidas: "
            f"ajusta «otros costes» para que el total sea múltiplo de {purchase.quantity} céntimos"
        )


def purchase_goods_cost(purchase: Purchase) -> int:
    """Precio de las unidades, sin envío, impuestos ni otros costes."""
    return purchase.unit_purchase_price_minor * purchase.quantity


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


def listed_units(lot: InventoryLot) -> int:
    return sum(sale.quantity for sale in lot.sales if sale.status == S.LISTED.value)


def stock_cost(lots: Iterable[InventoryLot], currency: str) -> int:
    """Coste de las unidades disponibles de los lotes de esa moneda; los demás no cuentan."""
    return sum_money(
        (
            Money(lot.unit_cost_basis_minor * lot.quantity_available, currency)
            for lot in lots
            if lot.currency == currency
        ),
        currency,
    ).amount_minor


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
    idempotency_key: str | None = None,
) -> Sale:
    """Anota un anuncio o una venta. Los importes son totales, no por unidad.

    Un anuncio (``listed``) no descuenta existencias; una venta sí. Con una
    ``idempotency_key`` ya usada devuelve la venta existente.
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
    existing = _already_created(
        session,
        Sale,
        idempotency_key,
        {
            "inventory_lot_id": lot.id,
            "quantity": quantity,
            "gross_sale_minor": gross_sale_minor,
        },
    )
    if existing is not None:
        return existing
    marketplace, sale_reference = clean_text(marketplace), clean_text(sale_reference)
    _check_sale_reference(session, marketplace, sale_reference, simulation=simulation)
    if status in SOLD_STATUSES:
        _take_stock(session, lot, quantity)
    elif lot.quantity_available < quantity:
        raise ConflictError(f"No hay {quantity} unidades disponibles en el lote {lot.id}")
    sale = Sale(
        inventory_lot=lot,
        quantity=quantity,
        currency=lot.currency,
        marketplace=marketplace,
        sale_reference=sale_reference,
        idempotency_key=idempotency_key,
        **values,
    )
    session.add(sale)
    _flush_new(session)
    return sale


def _check_sale_reference(
    session: Session,
    marketplace: str | None,
    reference: str | None,
    *,
    simulation: bool,
    exclude_id: int = 0,
) -> None:
    if not reference:
        return
    duplicate = session.scalar(
        select(Sale.id)
        .join(InventoryLot)
        .join(Purchase)
        .where(
            Sale.sale_reference == reference,
            Sale.marketplace.is_not_distinct_from(marketplace),
            Sale.status != S.CANCELLED.value,
            Sale.id != exclude_id,
            Purchase.is_simulated == simulation,
        )
        .limit(1)
    )
    if duplicate is not None:
        raise ConflictError(f"Esa venta ya está registrada (venta {duplicate})")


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
    before, values = _changed_sale(session, sale, {**changes, "status": status.value}, simulation)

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
    record_change(session, RecordType.SALE, sale.id, ChangeKind.STATUS, before=before, after=values)
    session.refresh(sale)
    return sale


def _changed_sale(
    session: Session, sale: Sale, changes: dict[str, Any], simulation: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Valores anteriores y nuevos, ya validados, de una venta."""
    before = {name: getattr(sale, name) for name in SALE_FIELDS}
    values = before | changes
    values["marketplace"] = clean_text(values["marketplace"])
    values["sale_reference"] = clean_text(values["sale_reference"])
    _validate_sale(values, datetime.now(UTC))
    _check_sale_reference(
        session,
        values["marketplace"],
        values["sale_reference"],
        simulation=simulation,
        exclude_id=sale.id,
    )
    return before, values


def correct_sale(
    session: Session, sale_id: int, changes: dict[str, Any], *, reason: str, simulation: bool
) -> Sale:
    """Corrige importes, fechas o referencias, incluso de una venta ya liquidada.

    Guarda el valor anterior y el motivo. El estado se cambia con ``update_sale``.
    """
    reason = require_text(reason, "El motivo de la corrección")
    check_changes(changes, SALE_CORRECTABLE, SALE_AMOUNTS)
    sale = get_or_fail(session, Sale, sale_id, "una venta")
    _check_mode(sale.inventory_lot.purchase, simulation)
    if sale.status == S.CANCELLED.value:
        raise ConflictError("La venta está cancelada")
    before, values = _changed_sale(session, sale, changes, simulation)
    for name, value in values.items():
        setattr(sale, name, value)
    session.flush()
    record_change(
        session,
        RecordType.SALE,
        sale.id,
        ChangeKind.CORRECTION,
        before=before,
        after=values,
        reason=reason,
    )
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


def sale_units_cost(sale: Sale) -> int:
    """Lo que costaron las unidades vendidas."""
    return sale.inventory_lot.unit_cost_basis_minor * sale.quantity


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
                stock_cost_minor=stock_cost(own_lots, currency),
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
