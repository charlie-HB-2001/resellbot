"""Conector de demostración con datos locales FICTICIOS.

No llama a ninguna API ni imita a una real: lee ``demo_observations.json``. La
marca y la fuente contienen "DEMO" para que nunca parezcan datos de mercado.
Las fechas del archivo son relativas (``days_ago``) para que el ejemplo no
caduque; por eso limita su frecuencia a una carga cada 30 días.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.domain.errors import ErrorKind
from app.domain.models import (
    Condition,
    ObservationInput,
    ObservationType,
    SourceType,
    normalize_size,
)
from app.domain.money import parse_amount, validate_currency
from app.infrastructure.connectors.base import (
    Availability,
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    RowError,
    SourcePolicy,
)

DEFAULT_FIXTURE = Path(__file__).with_name("demo_observations.json")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DemoConnector(MarketConnector):
    def __init__(
        self, fixture: Path = DEFAULT_FIXTURE, clock: Callable[[], datetime] = _utc_now
    ) -> None:
        self._fixture = fixture
        self._clock = clock

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key="demo",
            source_name="DEMO (datos ficticios)",
            source_type=SourceType.DEMO,
            access_method="Archivo local incluido en el proyecto; sin red",
            permission_verified=True,
            permission_note="Datos ficticios propios; no proceden de ninguna plataforma",
            min_interval=timedelta(days=30),
            policy=SourcePolicy(
                documentation="docs/FUENTES.md",
                authentication="Ninguna",
                allowed_data="Precios inventados para probar la aplicación",
                rate_limits="Una carga cada 30 días para no duplicar datos",
                cost="Gratis",
                attribution="Se muestra siempre como DEMO y datos ficticios",
                retention="Sin límite: no hay datos de terceros",
                on_error="Se anota en la fuente y no se guarda nada de esa carga",
            ),
        )

    def availability(self) -> Availability:
        if self._fixture.is_file():
            return Availability(True)
        return Availability(False, "No se encuentra el archivo de demostración")

    def fetch(self, scope: FetchScope) -> FetchResult:
        try:
            items = json.loads(self._fixture.read_text(encoding="utf-8"))["observations"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConnectorError(
                f"Archivo de demostración ilegible: {exc}", kind=ErrorKind.INVALID_DATA
            ) from exc
        today = self._clock().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        result = FetchResult()
        for number, item in enumerate(items, start=1):
            try:
                observation = self._normalize(item, today)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                result.errors.append(RowError(number, (f"dato no válido: {exc}",)))
                continue
            if scope.includes(observation) and len(result.rows) < scope.limit:
                result.rows.append((number, observation))
        return result

    def _normalize(self, item: dict, today: datetime) -> ObservationInput:
        currency = validate_currency(item["currency"])
        return ObservationInput(
            brand=item["brand"],
            product_name=item["product_name"],
            sku=item["sku"],
            size=normalize_size(item["size"]),
            source=self.info.source_name,
            observed_at=today - timedelta(days=int(item["days_ago"])),
            price_minor=parse_amount(item["price"], currency),
            currency=currency,
            observation_type=ObservationType(item["observation_type"]),
            condition=Condition(item["condition"]),
            source_reference=item["reference"],
            region=item.get("region"),
            sample_size=item.get("sample_size"),
        )
