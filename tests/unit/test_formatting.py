import pytest

from app.dashboard.formatting import amount, editable_amount
from app.domain.money import Money, MoneyError


@pytest.mark.parametrize(
    ("minor", "currency", "text"),
    [
        (0, "EUR", "0,00 €"),
        (123450, "EUR", "1.234,50 €"),
        (-5, "EUR", "-0,05 €"),
        (123456789, "USD", "1.234.567,89 USD"),
        (1200, "JPY", "1.200 JPY"),
    ],
)
def test_amounts_are_written_the_spanish_way(minor: int, currency: str, text: str) -> None:
    assert str(Money(minor, currency)) == text


@pytest.mark.parametrize(
    ("text", "minor"),
    [("1200", 120000), ("12,5", 1250), ("12.50", 1250), ("1.234,50", 123450), (" 0 ", 0)],
)
def test_written_amounts(text: str, minor: int) -> None:
    assert amount(text, "Precio") == minor


@pytest.mark.parametrize("text", ["1.200", "1,200", "12.000"])
def test_a_thousand_euros_is_never_saved_as_one(text: str) -> None:
    with pytest.raises(MoneyError, match="ambiguo"):
        amount(text, "Precio")


def test_a_saved_amount_can_be_edited_and_saved_again() -> None:
    assert editable_amount(123450, "EUR") == "1234,50"
    for minor in (0, 5, 99999, 123456789):
        assert amount(editable_amount(minor, "EUR"), "Precio") == minor
