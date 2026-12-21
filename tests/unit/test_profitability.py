import pytest

from app.domain.analysis_config import AnalysisConfig
from app.domain.pricing import PriceBasis, SalePriceEstimate
from app.domain.profitability import (
    AcquisitionCosts,
    ProfitabilityError,
    Scenario,
    SellingCosts,
    allocate_unit_costs,
    estimate_profit,
    estimate_scenarios,
    missing_costs,
    net_sale_revenue,
    realized_profit,
    with_higher_costs,
)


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
        lambda: estimate_profit(0, AcquisitionCosts(100), SellingCosts(0, 0)),
    ],
)
def test_invalid_inputs(build) -> None:
    with pytest.raises(ProfitabilityError):
        build()


def test_return_reserve_reduces_net_revenue() -> None:
    result = estimate_profit(20000, AcquisitionCosts(10000), SellingCosts(1000, 500), 300)
    assert result.return_reserve_minor == 600
    assert result.profit_minor == 20000 - 2000 - 500 - 600 - 10000 == 6900
    assert result.margin_basis_points == 3450


def test_zero_cost_has_profit_but_no_roi() -> None:
    result = estimate_profit(1000, AcquisitionCosts(0), SellingCosts(0, 0))
    assert (result.profit_minor, result.roi_basis_points) == (1000, None)


@pytest.mark.parametrize(
    ("acquisition", "selling", "missing"),
    [
        (AcquisitionCosts(None), SellingCosts(1000, 500), "precio de compra"),
        (AcquisitionCosts(100, None), SellingCosts(1000, 500), "envío de entrada"),
        (AcquisitionCosts(100), SellingCosts(None, 500), "comisión de venta"),
        (AcquisitionCosts(100), SellingCosts(1000, None), "envío de salida"),
    ],
)
def test_unknown_cost_is_never_zero(acquisition, selling, missing) -> None:
    result = estimate_profit(20000, acquisition, selling)
    assert result.profit_minor is None and result.roi_basis_points is None
    assert missing_costs(acquisition, selling) == (missing,)


def test_scenarios_use_low_median_and_high_prices() -> None:
    price = SalePriceEstimate(
        PriceBasis.COMPLETED_SALES, 18000, 20000, 22000, 5, 30, 1, 5, 5, 18000, 22000, False, 0
    )
    scenarios = estimate_scenarios(
        price, AcquisitionCosts(10000), SellingCosts(1000, 505, 100), AnalysisConfig()
    )
    low, base, high = (scenarios[s] for s in Scenario)
    # Conservador: comisión del 11 %, fijo de 1,10 y envío de 5,56 (redondeo al alza).
    assert (low.fees_minor, low.shipping_minor) == (1980 + 110, 556)
    assert (base.fees_minor, base.shipping_minor) == (2100, 505)
    assert low.profit_minor < base.profit_minor < high.profit_minor
    assert low.acquisition_cost_minor == base.acquisition_cost_minor == 10000


def test_raised_fee_never_exceeds_the_price() -> None:
    assert with_higher_costs(SellingCosts(9500, 0), 1000).fee_basis_points == 10000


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
