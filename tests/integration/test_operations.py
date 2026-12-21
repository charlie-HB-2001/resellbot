"""Límites de capital, idempotencia y correcciones con historial."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application import inventory, products
from app.application.capital import LimitExceededError, capital_status
from app.application.errors import ConflictError, RuleViolation
from app.application.history import list_changes
from app.domain.capital import CapitalLimits
from app.domain.models import PurchaseStatus, RecordType, SaleStatus
from app.infrastructure.database.models import FinancialRecordDeletionError, Variant

T0 = datetime(2026, 11, 1, tzinfo=UTC)
BUDGET = CapitalLimits(total_budget_minor=50000, reserve_minor=10000)


@pytest.fixture
def variant(session: Session) -> Variant:
    product = products.create_product(session, brand="Marca", name="Modelo")
    variant = products.create_variant(session, product.id, size="EU 42")
    session.commit()
    return variant


def _buy(session: Session, variant: Variant, **changes):
    values = dict(
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10000,
        status=PurchaseStatus.RECEIVED,
        purchase_at=T0,
        simulation=False,
    )
    purchase = inventory.create_purchase(session, **(values | changes))
    session.commit()
    return purchase


def _sell(session: Session, lot_id: int, **changes):
    values = dict(
        inventory_lot_id=lot_id,
        quantity=1,
        gross_sale_minor=15000,
        status=SaleStatus.COMPLETED,
        sold_at=T0,
        simulation=False,
    )
    sale = inventory.create_sale(session, **(values | changes))
    session.commit()
    return sale


def _committed(session: Session, simulation: bool = False) -> int:
    return capital_status(session, BUDGET, simulation=simulation).committed_minor


def test_sale_money_is_not_available_until_settled(session: Session, variant: Variant) -> None:
    _buy(session, variant, status=PurchaseStatus.PLANNED)
    assert _committed(session) == 0
    _buy(session, variant, status=PurchaseStatus.ORDERED, unit_purchase_price_minor=3000)
    _buy(session, variant, quantity=2)
    assert _committed(session) == 23000
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id)
    assert _committed(session) == 23000
    inventory.update_sale(session, sale.id, {"settled_at": T0}, simulation=False)
    assert _committed(session) == 13000
    assert capital_status(session, BUDGET, simulation=False).available_minor == 27000
    assert _committed(session, simulation=True) == 0


def test_limit_blocks_unless_confirmed_and_leaves_a_trace(
    session: Session, variant: Variant
) -> None:
    with pytest.raises(LimitExceededError, match="400.00 EUR de capital disponible"):
        _buy(session, variant, unit_purchase_price_minor=40001, limits=BUDGET)
    session.rollback()
    assert inventory.list_purchases(session, simulation=False) == []
    purchase = _buy(
        session, variant, unit_purchase_price_minor=40001, limits=BUDGET, ignore_limits=True
    )
    assert "capital disponible" in purchase.limit_warnings[0]
    (change,) = list_changes(session, RecordType.PURCHASE, purchase.id)
    assert change.kind == "limit_override" and "capital" in change.reason
    assert capital_status(session, BUDGET, simulation=False).integrity_error


def test_planning_only_warns_and_ordering_blocks(session: Session, variant: Variant) -> None:
    limits = CapitalLimits(max_units_per_product=1)
    planned = _buy(session, variant, quantity=2, status=PurchaseStatus.PLANNED, limits=limits)
    assert "2 unidades" in planned.limit_warnings[0]
    move = dict(simulation=False, limits=limits)
    with pytest.raises(LimitExceededError):
        inventory.change_purchase_status(session, planned.id, PurchaseStatus.ORDERED, **move)
    moved = inventory.change_purchase_status(
        session, planned.id, PurchaseStatus.ORDERED, ignore_limits=True, **move
    )
    assert moved.status == "ordered"


def test_repeating_an_action_does_not_duplicate_it(session: Session, variant: Variant) -> None:
    first = _buy(session, variant, idempotency_key="accion-1")
    assert _buy(session, variant, idempotency_key="accion-1") is first
    assert len(inventory.list_purchases(session, simulation=False)) == 1
    with pytest.raises(ConflictError, match="otros datos"):
        _buy(session, variant, quantity=2, idempotency_key="accion-1")
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id, idempotency_key="accion-2")
    assert _sell(session, lot.id, idempotency_key="accion-2") is sale
    assert len(inventory.list_sales(session, simulation=False)) == 1


def test_same_sale_reference_is_rejected(session: Session, variant: Variant) -> None:
    _buy(session, variant, quantity=2)
    (lot,) = inventory.list_lots(session, simulation=False)
    _sell(session, lot.id, marketplace="Mercado", sale_reference="V-1")
    with pytest.raises(ConflictError, match="ya está registrada"):
        _sell(session, lot.id, marketplace="Mercado", sale_reference="V-1")


def test_cost_correction_reaches_stock_and_profit(session: Session, variant: Variant) -> None:
    purchase = _buy(session, variant, quantity=3)
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id, settled_at=T0)
    assert inventory.sale_realized_profit(sale) == 5000
    inventory.correct_purchase(
        session, purchase.id, {"taxes_minor": 301}, reason="Faltaba el IVA", simulation=False
    )
    session.commit()
    lots = inventory.list_lots(session, simulation=False, only_available=False)
    total = sum(x.quantity_acquired * x.unit_cost_basis_minor for x in lots)
    assert total == 30301 and sum(x.quantity_acquired for x in lots) == 3
    assert sum(x.quantity_available for x in lots) == 2
    assert inventory.sale_realized_profit(sale) == 4900
    (change,) = list_changes(session, RecordType.PURCHASE, purchase.id)
    assert json.loads(change.changes) == {"taxes_minor": [0, 301]}
    assert (change.kind, change.reason) == ("correction", "Faltaba el IVA")


def test_indivisible_cent_of_sold_units_is_explained(session: Session, variant: Variant) -> None:
    purchase = _buy(session, variant, quantity=2)
    (lot,) = inventory.list_lots(session, simulation=False)
    _sell(session, lot.id, quantity=2)
    with pytest.raises(ConflictError, match="múltiplo de 2"):
        inventory.correct_purchase(
            session, purchase.id, {"taxes_minor": 1}, reason="x", simulation=False
        )


@pytest.mark.parametrize(
    ("changes", "reason", "error"),
    [
        ({"quantity": 2}, "x", ConflictError),
        ({"taxes_minor": -1}, "x", RuleViolation),
        ({"taxes_minor": 1}, " ", RuleViolation),
        ({"status": "cancelled"}, "x", RuleViolation),
        ({"purchase_at": None}, "x", RuleViolation),
        ({"purchase_at": datetime(2999, 1, 1, tzinfo=UTC)}, "x", RuleViolation),
    ],
)
def test_invalid_purchase_corrections(
    session: Session, variant: Variant, changes: dict, reason: str, error: type[Exception]
) -> None:
    purchase = _buy(session, variant)
    with pytest.raises(error):
        inventory.correct_purchase(session, purchase.id, changes, reason=reason, simulation=False)


def test_settled_sale_can_be_corrected_with_history(session: Session, variant: Variant) -> None:
    _buy(session, variant)
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id, settled_at=T0 + timedelta(days=2))
    inventory.correct_sale(
        session, sale.id, {"platform_fee_minor": 900}, reason="Comisión real", simulation=False
    )
    session.commit()
    assert inventory.sale_realized_profit(sale) == 4100
    (change,) = list_changes(session, RecordType.SALE, sale.id)
    assert json.loads(change.changes) == {"platform_fee_minor": [0, 900]}
    with pytest.raises(RuleViolation, match="anterior a la venta"):
        inventory.correct_sale(
            session,
            sale.id,
            {"settled_at": T0 - timedelta(days=1)},
            reason="x",
            simulation=False,
        )
    session.delete(change)
    with pytest.raises(FinancialRecordDeletionError):
        session.flush()
