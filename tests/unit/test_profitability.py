from datetime import UTC, datetime, timedelta

import pytest

from app.domain.models import ObservationType
from app.domain.profitability import (
    AcquisitionCosts,
    PriceBasis,
    PricePoint,
    ProfitabilityError,
    SellingCosts,
    allocate_unit_costs,
    estimate_profit,
    estimate_sale_price,
    net_sale_revenue,
    realized_profit,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
SALE, ASK, LISTING, BID = (
    ObservationType.COMPLETED_SALE,
    ObservationType.ASK,
    ObservationType.ACTIVE_LISTING,
    ObservationType.BID,
)


def _point(price: int, days: int, kind: ObservationType = SALE) -> PricePoint:
    return PricePoint(price, NOW - timedelta(days=days), kind)


def test_profit_breakdown_and_roi() -> None:
    result = estimate_profit(
        18000,
        AcquisitionCosts(12000, inbound_shipping_minor=500, taxes_minor=300, other_costs_minor=200),
        SellingCosts(1000, 700, fixed_fee_minor=50, other_costs_minor=100),
    )
    assert result.acquisition_cost_minor == 13000
    assert result.fees_minor == 1850
    assert result.profit_minor == 18000 - 1850 - 700 - 100 - 13000 == 2350
    assert result.roi_basis_points == 1808  # 18,0769 %


def test_loss_is_negative() -> None:
    result = estimate_profit(10000, AcquisitionCosts(12000), SellingCosts(0, 0))
    assert (result.profit_minor, result.roi_basis_points) == (-2000, -1667)


def test_percentage_fee_rounds_half_up() -> None:
    assert SellingCosts(1000, 0).fees_minor(1005) == 101
    assert SellingCosts(1000, 0).fees_minor(1004) == 100


@pytest.mark.parametrize(
    "build",
    [
        lambda: AcquisitionCosts(-1),
        lambda: AcquisitionCosts(100.5),
        lambda: SellingCosts(10001, 0),
        lambda: SellingCosts(100, -1),
        lambda: estimate_profit(1000, AcquisitionCosts(0), SellingCosts(0, 0)),
        lambda: estimate_profit(0, AcquisitionCosts(100), SellingCosts(0, 0)),
    ],
)
def test_invalid_inputs(build) -> None:
    with pytest.raises(ProfitabilityError):
        build()


def test_completed_sales_win_over_asking_prices() -> None:
    points = [_point(100, 1), _point(300, 2), _point(200, 5), _point(50, 0, LISTING)]
    price = estimate_sale_price(points, NOW)
    assert (price.price_minor, price.basis, price.sample_size) == (
        200,
        PriceBasis.COMPLETED_SALES,
        3,
    )
    assert price.latest_age_days == 1 and price.dispersion_basis_points == 10000


def test_asking_price_fallback_uses_cheapest_and_says_so() -> None:
    price = estimate_sale_price([_point(300, 1, ASK), _point(250, 2, LISTING)], NOW)
    assert (price.price_minor, price.basis) == (250, PriceBasis.ASKING_PRICES)


def test_old_future_and_bid_prices_are_not_used() -> None:
    assert estimate_sale_price([], NOW) is None
    points = [_point(100, 91), _point(100, -1), _point(100, 31, ASK), _point(100, 1, BID)]
    assert estimate_sale_price(points, NOW) is None


@pytest.mark.parametrize(
    ("total", "quantity", "expected"),
    [(100, 3, [(1, 34), (2, 33)]), (90, 3, [(3, 30)]), (2, 3, [(2, 1), (1, 0)])],
)
def test_unit_costs_add_up_exactly(total, quantity, expected) -> None:
    groups = allocate_unit_costs(total, quantity)
    assert groups == expected
    assert sum(units * cost for units, cost in groups) == total


def test_realized_profit() -> None:
    net = net_sale_revenue(20000, 2000, 700, 300, 100)
    assert net == 16900
    assert realized_profit(net, 6000, 2) == 4900
