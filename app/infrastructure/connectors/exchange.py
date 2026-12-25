"""Tipos de cambio de referencia del Banco Central Europeo (90 días)."""

from __future__ import annotations

from bisect import bisect_left
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

import httpx

from app.domain.errors import ErrorKind
from app.domain.money import ExchangeRate
from app.infrastructure.connectors.base import ConnectorError
from app.infrastructure.connectors.http import request

NAME = "Banco Central Europeo"
URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
_CUBE = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube"


class EuroRates:
    """Cuánto vale un euro en una moneda, por fecha de publicación."""

    def __init__(self, currency: str, rates: dict[date, Decimal]) -> None:
        self._currency = currency
        self._rates = rates
        self._days = sorted(rates)

    def before(self, day: date) -> ExchangeRate | None:
        """Último cambio publicado antes de ``day``.

        No usa el del propio día porque se publica por la tarde: la misma venta debe
        convertirse igual en todas las cargas.
        """
        position = bisect_left(self._days, day)
        if position == 0:
            return None
        published = self._days[position - 1]
        return ExchangeRate(
            base=self._currency,
            quote="EUR",
            rate=1 / self._rates[published],
            source=NAME,
            as_of=datetime.combine(published, time(), UTC),
        )


def fetch_euro_rates(client: httpx.Client, currency: str) -> EuroRates:
    response = request(client, NAME, "GET", URL)
    if response.status_code != httpx.codes.OK:
        raise ConnectorError(f"{NAME} devuelve un error (HTTP {response.status_code})")
    rates: dict[date, Decimal] = {}
    try:
        for day in ElementTree.fromstring(response.content).iter(_CUBE):
            if "time" not in day.attrib:
                continue
            for cube in day.iter(_CUBE):
                if cube.get("currency") == currency:
                    value = Decimal(cube.attrib["rate"])
                    if not value.is_finite() or value <= 0:
                        raise ValueError("cambio no positivo")
                    rates[date.fromisoformat(day.attrib["time"])] = value
    except (ElementTree.ParseError, KeyError, ValueError, InvalidOperation):
        rates = {}
    if not rates:
        raise ConnectorError(f"Respuesta del {NAME} ilegible", kind=ErrorKind.INVALID_DATA)
    return EuroRates(currency, rates)
