from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app.application import inventory, products
from app.application.errors import ConflictError, RuleViolation
from app.domain.models import PurchaseStatus, SaleStatus
from app.infrastructure.database.models import Opportunity, Variant

T0 = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
def variant(session: Session) -> Variant:
    product = products.create_product(session, brand="Marca", name="Modelo")
    return products.create_variant(session, product.id, size="EU 42")


def _buy(session: Session, variant: Variant, **changes):
    values = dict(
        variant_id=variant.id,
        quantity=3,
        unit_purchase_price_minor=10000,
        inbound_shipping_minor=100,
        status=PurchaseStatus.RECEIVED,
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
        platform_fee_minor=1500,
        outbound_shipping_minor=500,
        status=SaleStatus.COMPLETED,
        sold_at=T0,
        simulation=False,
    )
    return inventory.create_sale(session, **(values | changes))


def test_receiving_creates_lots_with_exact_cost(session: Session, variant: Variant) -> None:
    purchase = _buy(session, variant, status=PurchaseStatus.ORDERED)
    assert inventory.list_lots(session, simulation=False) == []
    inventory.change_purchase_status(
        session, purchase.id, PurchaseStatus.RECEIVED, simulation=False
    )
    lots = inventory.list_lots(session, simulation=False)
    assert [(x.quantity_available, x.unit_cost_basis_minor) for x in lots] == [
        (1, 10034),
        (2, 10033),
    ]
    assert inventory.inventory_summary(session, simulation=False)[0].stock_cost_minor == 30100
    with pytest.raises(ConflictError):
        inventory.change_purchase_status(
            session, purchase.id, PurchaseStatus.RECEIVED, simulation=False
        )


def test_duplicate_order_is_rejected(session: Session, variant: Variant) -> None:
    _buy(session, variant, retailer="Tienda", order_reference="P-1")
    with pytest.raises(ConflictError, match="ya está registrado"):
        _buy(session, variant, retailer="Tienda", order_reference="P-1")
    _buy(session, variant, retailer="Otra", order_reference="P-1")


@pytest.mark.parametrize(
    "changes",
    [
        {"quantity": 0},
        {"unit_purchase_price_minor": -1},
        {"currency": "ZZZ"},
        {"status": PurchaseStatus.CANCELLED},
        {"purchase_at": datetime(2999, 1, 1, tzinfo=UTC)},
    ],
)
def test_invalid_purchases(session: Session, variant: Variant, changes: dict) -> None:
    with pytest.raises(RuleViolation):
        _buy(session, variant, **changes)


def test_only_settled_sales_count_as_realized(session: Session, variant: Variant) -> None:
    _buy(session, variant, quantity=2, inbound_shipping_minor=0)
    (lot,) = inventory.list_lots(session, simulation=False)
    listed = _sell(session, lot.id, status=SaleStatus.LISTED, sold_at=None)
    assert lot.quantity_available == 2
    sale = _sell(session, lot.id)
    assert lot.quantity_available == 1
    assert inventory.sale_realized_profit(sale) is None
    summary = inventory.inventory_summary(session, simulation=False)[0]
    assert (summary.realized_profit_minor, summary.unsettled_sales) == (0, 1)

    inventory.update_sale(
        session, sale.id, {"settled_at": T0 + timedelta(days=3)}, simulation=False
    )
    summary = inventory.inventory_summary(session, simulation=False)[0]
    assert summary.realized_revenue_minor == 13000
    assert (summary.realized_profit_minor, summary.unsettled_sales) == (3000, 0)
    with pytest.raises(ConflictError, match="liquidada"):
        inventory.update_sale(session, sale.id, {"gross_sale_minor": 1}, simulation=False)

    inventory.update_sale(session, listed.id, {"status": SaleStatus.SOLD_PENDING}, simulation=False)
    assert lot.quantity_available == 0 and listed.sold_at is not None
    with pytest.raises(ConflictError, match="disponibles"):
        _sell(session, lot.id)
    inventory.update_sale(session, listed.id, {"status": SaleStatus.CANCELLED}, simulation=False)
    assert lot.quantity_available == 1


@pytest.mark.parametrize(("restock", "available"), [(True, 3), (False, 2)])
def test_refund(session: Session, variant: Variant, restock: bool, available: int) -> None:
    _buy(session, variant, inbound_shipping_minor=0)
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id, settled_at=T0)
    with pytest.raises(RuleViolation, match="reembolsado"):
        inventory.update_sale(session, sale.id, {"status": SaleStatus.REFUNDED}, simulation=False)
    inventory.update_sale(
        session,
        sale.id,
        {"status": SaleStatus.REFUNDED, "refund_minor": 15000},
        simulation=False,
        restock=restock,
    )
    assert lot.quantity_available == available
    summary = inventory.inventory_summary(session, simulation=False)[0]
    assert (summary.realized_profit_minor, summary.refunded_net_minor) == (0, -2000)
    with pytest.raises(ConflictError, match="cerrada"):
        inventory.update_sale(session, sale.id, {"refund_minor": 1}, simulation=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": SaleStatus.LISTED, "settled_at": T0},
        {"settled_at": T0 - timedelta(days=1)},
        {"settled_at": datetime(2999, 1, 1, tzinfo=UTC)},
        {"status": SaleStatus.REFUNDED},
        {"platform_fee_minor": -1},
        {"quantity": 0},
    ],
)
def test_invalid_sales(session: Session, variant: Variant, changes: dict) -> None:
    _buy(session, variant)
    lot = inventory.list_lots(session, simulation=False)[0]
    with pytest.raises(RuleViolation):
        _sell(session, lot.id, **changes)


def test_return_requires_untouched_stock(session: Session, variant: Variant) -> None:
    purchase = _buy(session, variant, inbound_shipping_minor=0)
    (lot,) = inventory.list_lots(session, simulation=False)
    sale = _sell(session, lot.id, status=SaleStatus.LISTED, sold_at=None)
    returned = PurchaseStatus.RETURNED
    with pytest.raises(ConflictError, match="anunciadas"):
        inventory.change_purchase_status(session, purchase.id, returned, simulation=False)
    inventory.update_sale(session, sale.id, {"status": SaleStatus.CANCELLED}, simulation=False)
    inventory.change_purchase_status(session, purchase.id, returned, simulation=False)
    assert inventory.list_lots(session, simulation=False) == []


def test_currencies_are_never_added_together(session: Session, variant: Variant) -> None:
    _buy(session, variant)
    _buy(session, variant, currency="USD")
    totals = inventory.inventory_summary(session, simulation=False)
    assert [(t.currency, t.stock_cost_minor) for t in totals] == [("EUR", 30100), ("USD", 30100)]


def test_simulated_and_real_records_never_mix(session: Session, variant: Variant) -> None:
    real, simulated = _buy(session, variant), _buy(session, variant, simulation=True)
    assert inventory.list_purchases(session, simulation=False) == [real]
    assert inventory.list_purchases(session, simulation=True) == [simulated]
    assert inventory.inventory_summary(session, simulation=False)[0].units_in_stock == 3
    lot = inventory.list_lots(session, simulation=True)[0]
    with pytest.raises(ConflictError, match="simulado"):
        _sell(session, lot.id)
    with pytest.raises(ConflictError, match="simulado"):
        inventory.change_purchase_status(
            session, simulated.id, PurchaseStatus.RETURNED, simulation=False
        )


@pytest.mark.parametrize(("simulation", "expected"), [(True, "review"), (False, "purchased")])
def test_only_a_real_purchase_closes_the_opportunity(
    session: Session, variant: Variant, simulation: bool, expected: str
) -> None:
    opportunity = Opportunity(
        variant=variant,
        estimated_sale_price_minor=1,
        estimated_fees_minor=0,
        estimated_shipping_minor=0,
        estimated_other_costs_minor=0,
        estimated_profit_minor=0,
        estimated_roi_basis_points=0,
        calculation_version="v1",
        status="review",
    )
    session.add(opportunity)
    session.commit()
    _buy(session, variant, simulation=simulation, opportunity_id=opportunity.id)
    assert opportunity.status == expected


def test_only_a_cost_change_splits_the_lots_again(session: Session, variant: Variant) -> None:
    purchase = _buy(session, variant, inbound_shipping_minor=0)

    def correct(**changes) -> list[tuple[int, int]]:
        inventory.correct_purchase(session, purchase.id, changes, reason="x", simulation=False)
        session.refresh(purchase)
        return [(x.quantity_acquired, x.unit_cost_basis_minor) for x in purchase.lots]

    lots = correct(inbound_shipping_minor=1)  # no cabe exacto entre tres
    assert sorted(lots) == [(1, 10001), (2, 10000)]
    for lot in list(purchase.lots):
        _sell(session, lot.id, quantity=lot.quantity_available)
    assert correct(retailer="Tienda") == lots
