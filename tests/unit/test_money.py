from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.money import (
    CurrencyMismatchError,
    ExchangeRate,
    Money,
    MoneyError,
    convert,
    parse_amount,
    sum_money,
)


def test_parse_amount_to_minor_units() -> None:
    assert parse_amount("189.99", "EUR") == 18999
    assert parse_amount("189,9", "eur") == 18990
    assert parse_amount("15000", "JPY") == 15000


@pytest.mark.parametrize("text", ["1.999", "abc", "", "NaN", "1.000,00"])
def test_parse_amount_rejects_invalid(text: str) -> None:
    with pytest.raises(MoneyError):
        parse_amount(text, "EUR")


def test_money_requires_integer_minor_units() -> None:
    with pytest.raises(MoneyError):
        Money(10.5, "EUR")  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        Money(100, "EURO")


def test_same_currency_adds() -> None:
    assert Money(1000, "EUR") + Money(250, "EUR") == Money(1250, "EUR")
    assert str(Money(1250, "EUR")) == "12.50 EUR"


def test_incompatible_currencies_are_never_summed() -> None:
    with pytest.raises(CurrencyMismatchError):
        Money(1000, "EUR") + Money(1000, "USD")
    with pytest.raises(CurrencyMismatchError):
        sum_money([Money(1000, "EUR"), Money(500, "GBP")])
    with pytest.raises(CurrencyMismatchError):
        _ = Money(1000, "EUR") < Money(1000, "USD")


def test_conversion_needs_explicit_rate_and_is_estimate() -> None:
    rate = ExchangeRate("USD", "EUR", Decimal("0.9"), "BCE", datetime(2026, 12, 1, tzinfo=UTC))
    result = convert(Money(10000, "USD"), rate)
    assert result.converted == Money(9000, "EUR")
    assert result.original == Money(10000, "USD")
    assert result.is_estimate is True
    with pytest.raises(CurrencyMismatchError):
        convert(Money(100, "GBP"), rate)


def test_exchange_rate_requires_source_and_utc_date() -> None:
    with pytest.raises(MoneyError):
        ExchangeRate("USD", "EUR", Decimal("0.9"), " ", datetime(2026, 12, 1, tzinfo=UTC))
    with pytest.raises(MoneyError):
        ExchangeRate("USD", "EUR", Decimal("0.9"), "BCE", datetime(2026, 12, 1))
