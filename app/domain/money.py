"""Dinero en unidades menores (céntimos) y monedas ISO 4217.

Reglas:

- Los importes son siempre enteros en la unidad menor de la moneda.
- Nunca se suman ni comparan importes de monedas distintas.
- Una conversión solo es posible con un tipo de cambio explícito y
  verificable (fuente y fecha); el resultado queda marcado como estimación.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

BASE_CURRENCY = "EUR"
MAX_AMOUNT_MINOR = 100_000_000_00  # por encima es una errata, y no cabría en la base de datos

# Monedas admitidas y número de decimales de su unidad menor (ISO 4217).
# Se amplía cuando una fuente real lo necesite.
CURRENCY_EXPONENTS: dict[str, int] = {
    "EUR": 2,
    "USD": 2,
    "GBP": 2,
    "CHF": 2,
    "SEK": 2,
    "DKK": 2,
    "NOK": 2,
    "PLN": 2,
    "CAD": 2,
    "AUD": 2,
    "CNY": 2,
    "HKD": 2,
    "JPY": 0,
    "KRW": 0,
}


class MoneyError(ValueError):
    """Error de validación de un importe o moneda."""


class CurrencyMismatchError(MoneyError):
    """Se intentó operar con importes de monedas distintas."""


def validate_currency(code: str) -> str:
    """Devuelve el código normalizado o lanza ``MoneyError`` si no se admite."""
    normalized = code.strip().upper() if isinstance(code, str) else ""
    if normalized not in CURRENCY_EXPONENTS:
        raise MoneyError(f"Moneda no admitida: {code!r}")
    return normalized


def without_thousands(text: str) -> str:
    """Quita los puntos de miles de ``"1.234,50"``. ``"1.234"`` puede ser mil o uno: no se adivina.

    Sin esto, quien escribiera mil euros guardaría uno.
    """
    text = text.strip()
    if re.fullmatch(r"-?\d{1,3}[.,]\d{3}", text):
        plain = re.sub(r"[.,]", "", text)
        raise MoneyError(f"{text!r} es ambiguo. Escríbelo sin separar los miles: {plain}")
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d+", text):
        return text.replace(".", "")
    return text


def without_symbol(text: str, currency: str) -> str:
    """Quita el ``€`` que añade Excel en las celdas con formato de moneda."""
    return text.replace("€", "").strip() if currency == BASE_CURRENCY else text


def parse_amount(text: str, currency: str) -> int:
    """Convierte un importe decimal (``"189.99"``) a unidades menores.

    Rechaza importes con más decimales de los que admite la moneda en lugar de
    redondearlos en silencio. Acepta coma o punto como separador decimal, pero
    no separadores de miles.
    """
    currency = validate_currency(currency)
    exponent = CURRENCY_EXPONENTS[currency]
    cleaned = text.strip().replace(",", ".") if isinstance(text, str) else ""
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise MoneyError(f"Importe no numérico: {text!r}") from exc
    if not value.is_finite():
        raise MoneyError(f"Importe no válido: {text!r}")
    scaled = value.scaleb(exponent)
    if scaled != scaled.to_integral_value():
        raise MoneyError(f"{currency} admite como máximo {exponent} decimales: {text!r}")
    if abs(scaled) > MAX_AMOUNT_MINOR:
        raise MoneyError(f"Importe demasiado grande: {text!r}")
    return int(scaled)


@dataclass(frozen=True, slots=True)
class Money:
    """Importe inmutable en unidades menores de una moneda concreta."""

    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        if isinstance(self.amount_minor, bool) or not isinstance(self.amount_minor, int):
            raise MoneyError("El importe debe ser un entero en unidades menores")
        object.__setattr__(self, "currency", validate_currency(self.currency))

    @classmethod
    def zero(cls, currency: str = BASE_CURRENCY) -> Money:
        return cls(0, currency)

    @classmethod
    def parse(cls, text: str, currency: str) -> Money:
        return cls(parse_amount(text, currency), currency)

    def _check_same_currency(self, other: Money) -> None:
        if not isinstance(other, Money):
            raise TypeError("Solo se puede operar con otro Money")
        if other.currency != self.currency:
            raise CurrencyMismatchError(
                f"No se pueden combinar {self.currency} y {other.currency} sin conversión"
            )

    def __add__(self, other: Money) -> Money:
        self._check_same_currency(other)
        return Money(self.amount_minor + other.amount_minor, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check_same_currency(other)
        return Money(self.amount_minor - other.amount_minor, self.currency)

    def __lt__(self, other: Money) -> bool:
        self._check_same_currency(other)
        return self.amount_minor < other.amount_minor

    def __le__(self, other: Money) -> bool:
        self._check_same_currency(other)
        return self.amount_minor <= other.amount_minor

    def __gt__(self, other: Money) -> bool:
        self._check_same_currency(other)
        return self.amount_minor > other.amount_minor

    def __ge__(self, other: Money) -> bool:
        self._check_same_currency(other)
        return self.amount_minor >= other.amount_minor

    @property
    def is_negative(self) -> bool:
        return self.amount_minor < 0

    def to_decimal(self) -> Decimal:
        return Decimal(self.amount_minor).scaleb(-CURRENCY_EXPONENTS[self.currency])

    def __str__(self) -> str:
        """Como se escribe en España: ``1.234,50 €``; las demás monedas, con su código."""
        text = f"{self.to_decimal():,.{CURRENCY_EXPONENTS[self.currency]}f}"
        text = text.translate(str.maketrans(",.", ".,"))
        return f"{text} {'€' if self.currency == 'EUR' else self.currency}"


def sum_money(amounts: Iterable[Money], currency: str = BASE_CURRENCY) -> Money:
    """Suma importes de una única moneda; falla si hay monedas mezcladas."""
    total = Money.zero(currency)
    for amount in amounts:
        total = total + amount
    return total


@dataclass(frozen=True, slots=True)
class ExchangeRate:
    """Tipo de cambio verificable: 1 unidad de ``base`` = ``rate`` de ``quote``."""

    base: str
    quote: str
    rate: Decimal
    source: str
    as_of: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "base", validate_currency(self.base))
        object.__setattr__(self, "quote", validate_currency(self.quote))
        if not isinstance(self.rate, Decimal) or not self.rate.is_finite() or self.rate <= 0:
            raise MoneyError("El tipo de cambio debe ser un Decimal positivo")
        if not self.source.strip():
            raise MoneyError("El tipo de cambio necesita una fuente")
        if self.as_of.tzinfo is None:
            raise MoneyError("La fecha del tipo de cambio debe incluir zona horaria (UTC)")


@dataclass(frozen=True, slots=True)
class ConvertedMoney:
    """Resultado de una conversión. Siempre es una estimación, nunca un dato real."""

    original: Money
    converted: Money
    rate: ExchangeRate
    is_estimate: bool = True


def convert(amount: Money, rate: ExchangeRate) -> ConvertedMoney:
    """Convierte con un tipo de cambio explícito y conserva el importe original."""
    if amount.currency != rate.base:
        raise CurrencyMismatchError(f"El tipo de cambio es de {rate.base}, no de {amount.currency}")
    value = amount.to_decimal() * rate.rate
    exponent = CURRENCY_EXPONENTS[rate.quote]
    minor = int(value.scaleb(exponent).to_integral_value(rounding=ROUND_HALF_EVEN))
    return ConvertedMoney(original=amount, converted=Money(minor, rate.quote), rate=rate)
