"""Comparación de lo estimado al comprar con lo realizado al vender (documento 06, fase 8)."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.application import inventory, opportunities, products
from app.application.market_data import add_manual_observation
from app.application.results import ResultGroup, compare_results, grouped_results, monthly_results
from app.domain.models import Condition, ObservationType, PurchaseStatus, SaleStatus
from app.domain.profitability import AcquisitionCosts, SellingCosts
from app.infrastructure.database.models import Opportunity, Variant


@pytest.fixture
def variant(session: Session) -> Variant:
    product = products.create_product(session, brand="Marca", name="Modelo")
    return products.create_variant(session, product.id, size="EU 42")


def _estimate(session: Session, variant: Variant, sales: int = 5) -> Opportunity:
    now = datetime.now(UTC)
    for days in range(1, sales + 1):
        add_manual_observation(
            session,
            variant_id=variant.id,
            source="Fuente",
            observed_at=now - timedelta(days=days),
            price_minor=18000,
            observation_type=ObservationType.COMPLETED_SALE,
            condition=Condition.NEW,
        )
    found = opportunities.calculate_opportunity(
        session, variant.id, AcquisitionCosts(10000), SellingCosts(1000, 500)
    )
    session.commit()
    return found


def _buy_and_sell(session: Session, variant: Variant, *, gross: int, units: int = 1, **buy):
    values = dict(status=PurchaseStatus.RECEIVED, simulation=False) | buy
    purchase = inventory.create_purchase(
        session, variant_id=variant.id, quantity=units, unit_purchase_price_minor=11000, **values
    )
    now = datetime.now(UTC)
    sale = inventory.create_sale(
        session,
        inventory_lot_id=purchase.lots[0].id,
        quantity=units,
        gross_sale_minor=gross,
        platform_fee_minor=gross // 10,
        outbound_shipping_minor=500,
        status=SaleStatus.COMPLETED,
        sold_at=now,
        settled_at=now,
        simulation=values["simulation"],
    )
    session.commit()
    return sale


def test_settled_sale_is_compared_with_its_estimate(session: Session, variant: Variant) -> None:
    estimate = _estimate(session, variant)
    _buy_and_sell(session, variant, gross=32000, units=2, opportunity_id=estimate.id)
    report = compare_results(session, simulation=False)
    (result,) = report.results
    # Estimado por unidad: 180 - 18 - 5 - 5,40 (reserva) - 100 = 51,60
    assert result.estimated_profit_minor == 2 * 5160
    assert (result.estimated_sale_minor, result.actual_sale_minor) == (36000, 32000)
    assert (result.estimated_cost_minor, result.actual_cost_minor) == (20000, 22000)
    assert result.realized_profit_minor == 32000 - 3200 - 500 - 22000
    assert report.difference_minor == result.difference_minor == 6300 - 10320
    assert (report.below_estimate, report.currency) == (1, "EUR")
    assert compare_results(session, simulation=True).results == ()


def test_later_calculations_do_not_change_the_comparison(
    session: Session, variant: Variant
) -> None:
    estimate = _estimate(session, variant)
    _buy_and_sell(session, variant, gross=18000, opportunity_id=estimate.id)
    before = compare_results(session, simulation=False).results
    opportunities.calculate_opportunity(
        session, variant.id, AcquisitionCosts(1), SellingCosts(0, 0)
    )
    session.commit()
    assert compare_results(session, simulation=False).results == before


def test_what_cannot_be_compared_is_counted_not_invented(
    session: Session, variant: Variant
) -> None:
    insufficient = _estimate(session, variant, sales=1)
    assert insufficient.recommendation == "insufficient_data"
    _buy_and_sell(session, variant, gross=18000, opportunity_id=insufficient.id)
    _buy_and_sell(session, variant, gross=18000)
    fictional = _estimate(session, variant)
    fictional.uses_demo_data = True
    _buy_and_sell(session, variant, gross=18000, opportunity_id=fictional.id)
    refunded = _buy_and_sell(session, variant, gross=18000)
    inventory.update_sale(
        session,
        refunded.id,
        {"status": SaleStatus.REFUNDED, "refund_minor": 18000},
        simulation=False,
    )
    report = compare_results(session, simulation=False)
    assert (report.results, report.without_estimate, report.refunded) == ((), 3, 1)


def test_planned_purchase_keeps_its_estimate_and_closes_it_when_ordered(
    session: Session, variant: Variant
) -> None:
    estimate = _estimate(session, variant)
    purchase = inventory.create_purchase(
        session,
        variant_id=variant.id,
        quantity=1,
        unit_purchase_price_minor=10000,
        opportunity_id=estimate.id,
        simulation=False,
    )
    assert purchase.opportunity_id == estimate.id and estimate.status == "review"
    inventory.change_purchase_status(session, purchase.id, PurchaseStatus.ORDERED, simulation=False)
    session.commit()
    assert estimate.status == "purchased"


def test_results_endpoint(
    session: Session, variant: Variant, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    estimate = _estimate(session, variant)
    _buy_and_sell(session, variant, gross=18000, opportunity_id=estimate.id, simulation=True)
    monkeypatch.setenv("DATABASE_URL", db_url)
    from app.main import create_app

    with TestClient(create_app()) as client:
        body = client.get("/sales/results").json()
    assert body["simulation_mode"] is True
    assert body["results"][0]["realized_profit_minor"] == 18000 - 1800 - 500 - 11000
    assert body["difference_minor"] == 4700 - 5160


def test_monthly_results_use_the_local_month_and_show_empty_ones(
    session: Session, variant: Variant
) -> None:
    december = _buy_and_sell(session, variant, gross=20000)
    february = _buy_and_sell(session, variant, gross=32000, units=2)
    refunded = _buy_and_sell(session, variant, gross=20000)
    _buy_and_sell(session, variant, gross=20000, simulation=True)
    # En Madrid ya era 1 de diciembre; en UTC seguía siendo noviembre.
    december.sold_at = december.settled_at = datetime(2024, 11, 30, 23, 30, tzinfo=UTC)
    february.sold_at = february.settled_at = datetime(2025, 2, 10, tzinfo=UTC)
    session.commit()
    inventory.update_sale(
        session,
        refunded.id,
        {"status": SaleStatus.REFUNDED, "refund_minor": 20000},
        simulation=False,
    )
    months = monthly_results(session, simulation=False, timezone=ZoneInfo("Europe/Madrid"))
    assert [m.month for m in months] == [
        date(2025, 2, 1),
        date(2025, 1, 1),
        date(2024, 12, 1),
    ]
    last, empty, first = months
    assert (last.sales, last.units, last.gross_minor) == (1, 2, 32000)
    # 320 - 32 (comisión) - 5 (envío) - 2 x 110
    assert (last.selling_costs_minor, last.units_cost_minor, last.profit_minor) == (
        3700,
        22000,
        6300,
    )
    assert last.roi_basis_points == 2864
    assert (empty.sales, empty.profit_minor, empty.roi_basis_points) == (0, 0, None)
    assert first.profit_minor == 20000 - 2000 - 500 - 11000
    summary = inventory.inventory_summary(session, simulation=False)
    assert sum(m.profit_minor for m in months) == summary[0].realized_profit_minor


def test_monthly_results_without_settled_sales(session: Session) -> None:
    assert monthly_results(session, simulation=False, timezone=ZoneInfo("Europe/Madrid")) == []


def test_grouped_results_order_by_profit_and_keep_unknowns_apart(
    session: Session, variant: Variant
) -> None:
    small = _buy_and_sell(session, variant, gross=16000)
    big = _buy_and_sell(session, variant, gross=40000, units=2)
    unnamed = _buy_and_sell(session, variant, gross=20000)
    _buy_and_sell(session, variant, gross=90000, simulation=True)
    for sale, name, days in ((small, "Mercado", 10), (big, "MERCADO", 40), (unnamed, None, 5)):
        sale.marketplace = name
        sale.inventory_lot.purchase.purchase_at = sale.sold_at - timedelta(days=days)
    session.commit()

    def grouped(by: ResultGroup):
        return grouped_results(session, by=by, simulation=False)

    named, unknown = grouped(ResultGroup.MARKETPLACE)
    assert named.name.lower() == "mercado" and unknown.name is None
    assert (named.sales, named.units, named.average_days) == (2, 3, 30)  # (10 + 2 x 40) / 3
    assert unknown.average_days == 5
    (brand,) = grouped(ResultGroup.BRAND)
    assert brand.profit_minor == named.profit_minor + unknown.profit_minor
    summary = inventory.inventory_summary(session, simulation=False)
    assert brand.profit_minor == summary[0].realized_profit_minor
    (product,) = grouped(ResultGroup.PRODUCT)
    assert product.name == f"{variant.product.brand} {variant.product.name}"
    big.inventory_lot.purchase.purchase_at = None
    assert grouped(ResultGroup.BRAND)[0].average_days is None
