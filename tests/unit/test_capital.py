import pytest

from app.domain.capital import CapitalLimits, CapitalStatus, check_purchase
from app.domain.models import Confidence


def _check(status: CapitalStatus, **changes):
    values = dict(
        cost_minor=10000,
        currency="EUR",
        units_after=1,
        estimated_profit_minor=2000,
        confidence=Confidence.MEDIUM,
    )
    return check_purchase(status, **(values | changes))


def test_available_capital_formula() -> None:
    limits = CapitalLimits(total_budget_minor=100000, reserve_minor=20000)
    assert CapitalStatus(30000, limits).available_minor == 50000
    assert CapitalStatus(30000, CapitalLimits()).available_minor is None


def test_negative_capital_always_shows_an_integrity_error() -> None:
    limits = CapitalLimits(total_budget_minor=1000, reserve_minor=200)
    assert CapitalStatus(800, limits).integrity_error is None
    broken = CapitalStatus(801, limits)
    assert broken.available_minor == -1
    assert "Error de integridad" in broken.integrity_error


@pytest.mark.parametrize(
    ("limits", "text"),
    [
        ({"total_budget_minor": 15000, "reserve_minor": 6000}, "capital disponible"),
        ({"max_per_operation_minor": 9999}, "máximo por operación"),
        ({"max_committed_minor": 14999}, "máximo comprometido"),
        ({"max_units_per_product": 0}, "unidades"),
    ],
)
def test_money_and_unit_limits_block(limits: dict, text: str) -> None:
    check = _check(CapitalStatus(5000, CapitalLimits(**limits)))
    assert len(check.blocking) == 1 and text in check.blocking[0]


def test_limits_are_inclusive() -> None:
    limits = CapitalLimits(
        total_budget_minor=10000,
        max_per_operation_minor=10000,
        max_committed_minor=10000,
        max_units_per_product=1,
        min_profit_minor=2000,
        min_confidence=Confidence.MEDIUM,
    )
    check = _check(CapitalStatus(0, limits))
    assert check.blocking == () and check.warnings == ()


def test_quality_thresholds_only_warn() -> None:
    limits = CapitalLimits(min_profit_minor=2001, min_confidence=Confidence.HIGH)
    check = _check(CapitalStatus(0, limits))
    assert check.blocking == () and len(check.warnings) == 2
    unknown = _check(CapitalStatus(0, limits), estimated_profit_minor=None, confidence=None)
    assert len(unknown.warnings) == 2


def test_other_currency_is_never_compared_with_the_budget() -> None:
    check = _check(CapitalStatus(0, CapitalLimits(total_budget_minor=1)), currency="USD")
    assert check.blocking == () and "USD" in check.warnings[0]


def test_reserve_cannot_exceed_budget() -> None:
    with pytest.raises(ValueError, match="reserva"):
        CapitalLimits(total_budget_minor=100, reserve_minor=101)
