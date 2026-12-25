from datetime import UTC, datetime

import pytest

from app.domain.models import (
    ObservationType,
    ReleaseStatus,
    SaleStatus,
    SizeError,
    is_actual_sale_price,
    is_confirmed_release,
    is_realized_sale,
    normalize_size,
    size_in_system,
)


def test_active_listing_is_not_a_sale_price() -> None:
    assert is_actual_sale_price(ObservationType.COMPLETED_SALE)
    assert not is_actual_sale_price(ObservationType.ACTIVE_LISTING)
    assert not is_actual_sale_price(ObservationType.ASK)


def test_rumor_is_never_confirmed() -> None:
    assert not is_confirmed_release(ReleaseStatus.RUMOR)
    assert not is_confirmed_release(ReleaseStatus.EXPECTED)
    assert is_confirmed_release(ReleaseStatus.CONFIRMED)


def test_only_completed_and_settled_sale_is_realized() -> None:
    settled = datetime(2026, 12, 1, tzinfo=UTC)
    assert is_realized_sale(SaleStatus.COMPLETED, settled)
    assert not is_realized_sale(SaleStatus.COMPLETED, None)
    assert not is_realized_sale(SaleStatus.SOLD_PENDING, settled)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("eu  42", "EU 42"),
        ("US 9.5", "US 9.5"),
        ("uk 8", "UK 8"),
        ("m", "M"),
        ("one size", "ONE SIZE"),
    ],
)
def test_normalize_size_keeps_system(raw: str, expected: str) -> None:
    assert normalize_size(raw) == expected


@pytest.mark.parametrize("raw", ["42", "", "   ", "grande"])
def test_ambiguous_size_rejected(raw: str) -> None:
    with pytest.raises(SizeError):
        normalize_size(raw)


@pytest.mark.parametrize(
    ("raw", "system", "expected"),
    [
        ("42", "EU", "EU 42"),
        (" 42 2/3 ", "EU", "EU 42 2/3"),
        ("9,5", "US W", "US 9.5 W"),
        ("us 9 m", "EU", "US 9 M"),  # manda lo que se escribe
        ("xl", "EU", "XL"),
    ],
)
def test_a_bare_number_takes_the_chosen_system(raw: str, system: str, expected: str) -> None:
    assert size_in_system(raw, system) == expected
