"""Conector de GOAT con la API oficial de alias, su plataforma para vendedores.

Guarda las ventas completadas recientes de cada variante propia con SKU: artículo nuevo y
caja en buen estado. alias da esos precios en USD y se convierten a EUR con el cambio del
BCE; el importe original y el cambio quedan en la referencia. Los precios pedidos no se
guardan porque la API no dice en qué moneda están. Ver ``docs/GOAT.md``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.config import Settings
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.money import BASE_CURRENCY, Money, convert
from app.domain.sizes import equivalent_sizes
from app.infrastructure.connectors.base import (
    KNOWN_SKU,
    Availability,
    CatalogVariant,
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    PermissionDeniedError,
    RowError,
    SourcePolicy,
)
from app.infrastructure.connectors.exchange import EuroRates, fetch_euro_rates
from app.infrastructure.connectors.http import read_json, request
from app.infrastructure.connectors.matching import size_key, style_key, take_turns

SOURCE_NAME = "GOAT"
API_URL = "https://api.alias.org/api/v1"
TERMS_URL = "https://www.alias.org/terms"
PRICE_CURRENCY = "USD"  # RecentSale.price_cents: «The price in USD cents»
TIMEOUT_SECONDS = 10.0
# alias no publica sus límites: una consulta por segundo es una elección prudente.
PAUSE_SECONDS = 1.0
MIN_INTERVAL = timedelta(hours=6)
# 25 variantes x 20 ventas = 500, el máximo de una carga.
MAX_VARIANTS_PER_RUN = 25
SALES_PER_VARIANT = 20
# El BCE da 90 días de cambios; el análisis usa ventas de 60.
MAX_SALE_AGE = timedelta(days=80)
UNEXPECTED = "respuesta de GOAT con un formato inesperado"

_GENDERS = {"men": "M", "women": "W"}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def us_size(size: str, item: Mapping[str, Any], brand: str = "") -> str:
    """Talla US que pide la API para ``size``, o ``ValueError`` si no hay una segura.

    Usa las tallas que publica alias para ese producto y, si la variante está en otro sistema,
    la tabla de su marca.
    """
    allowed = item.get("allowed_sizes") or []
    unit = item["size_unit"].removeprefix("SIZE_UNIT_")
    if size == "ONE SIZE":
        if len(allowed) != 1:
            raise ValueError("GOAT vende este producto por tallas")
        return _equivalent(allowed[0], unit)
    if unit == "US" and not size.startswith("US "):
        size = _from_brand_chart(size, (item.get("gender") or "").lower(), brand) or size
    system, gender, value = size_key(size)
    if not system:  # tallas de letras
        found = [a for a in allowed if (a.get("display_name") or "").strip().upper() == value]
    else:
        if system != unit:
            raise ValueError(
                f"GOAT usa tallas {unit} para este producto y {size} no tiene equivalencia; "
                f"corrige la talla de la variante a la {unit} de la etiqueta"
            )
        if system == "US":
            _check_gender(size, gender, (item.get("gender") or "").lower())
        try:
            wanted = Decimal(value.removesuffix("Y"))
        except InvalidOperation:
            raise ValueError(f"GOAT no tiene la talla {size}") from None
        found = [a for a in allowed if Decimal(str(a["value"])) == wanted]
    if len(found) != 1:
        raise ValueError(f"GOAT no tiene la talla {size}")
    return _equivalent(found[0], unit)


def _from_brand_chart(size: str, item_gender: str, brand: str) -> str | None:
    row = equivalent_sizes(brand, size)
    if row is None:
        return None
    if item_gender == "women":
        return f"US {row.us_women} W" if row.us_women else None
    # Las infantiles tienen otra numeración.
    return f"US {row.us_men} M" if item_gender == "men" else None


def _equivalent(allowed: Mapping[str, Any], unit: str) -> str:
    value = allowed.get("us_size_equivalent")
    if value is None and unit == "US":
        value = allowed["value"]
    if value is None:
        raise ValueError("GOAT no da la talla US equivalente")
    return str(value)


def _check_gender(size: str, gender: str, item_gender: str) -> None:
    expected = _GENDERS.get(item_gender, "")
    if gender != expected and not (expected == "M" and not gender):
        hint = f"escríbela como {' '.join(size.split()[:2])} {expected}" if expected else "revísala"
        raise ValueError(f"la talla {size} no encaja: en GOAT es de «{item_gender}»; {hint}")


class GoatConnector(MarketConnector):
    def __init__(
        self,
        token: str,
        *,
        terms_accepted: bool,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token
        self._terms_accepted = terms_accepted
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key="goat",
            source_name=SOURCE_NAME,
            source_type=SourceType.MARKETPLACE,
            access_method="API oficial de alias con tu token; solo lectura",
            permission_verified=self._terms_accepted,
            permission_note=(
                "Has confirmado que alias te permite este uso y guardar los precios"
                if self._terms_accepted
                else "Falta que confirmes el permiso con GOAT_TERMS_ACCEPTED=true"
            ),
            min_interval=MIN_INTERVAL,
            by_variant=True,
            terms_url=TERMS_URL,
            policy=SourcePolicy(
                documentation="https://docs.alias.org",
                authentication="Token personal que concede el equipo de alias",
                allowed_data="Catálogo y ventas recientes, en USD",
                rate_limits=(
                    f"Una carga cada 6 horas, {MAX_VARIANTS_PER_RUN} tallas como máximo, "
                    f"{PAUSE_SECONDS} s entre consultas"
                ),
                cost="Consulta las condiciones de tu cuenta de alias",
                attribution="Cada venta conserva la fuente, su importe en USD y el cambio usado",
                retention="La que te confirme alias al darte el token",
                on_error="Suspende la fuente si falla el permiso; si hay límite, espera",
            ),
        )

    def availability(self) -> Availability:
        return Availability(True)

    def check(self) -> None:
        with httpx.Client(
            timeout=TIMEOUT_SECONDS,
            transport=self._transport,
            headers={"Authorization": f"Bearer {self._token}"},
        ) as client:
            found = self._find_item(client, KNOWN_SKU)
        if isinstance(found, ValueError) and str(found) == UNEXPECTED:
            raise ConnectorError("GOAT responde con un formato inesperado")

    def fetch(self, scope: FetchScope) -> FetchResult:
        result = FetchResult()
        wanted = sorted(
            (v for v in scope.variants if v.sku and (scope.skus is None or v.sku in scope.skus)),
            key=lambda v: (v.sku, v.variant_id),
        )
        if not wanted:
            return result
        now = self._clock()
        selected = take_turns(wanted, MAX_VARIANTS_PER_RUN, now, MIN_INTERVAL)
        for variant in wanted:
            if variant not in selected:
                self._reject(result, variant, "queda para la próxima carga")
        items: dict[str, Mapping[str, Any] | ValueError] = {}
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as client:
            # Sin el token: el BCE no debe recibirlo.
            rates = fetch_euro_rates(client, PRICE_CURRENCY)
            client.headers["Authorization"] = f"Bearer {self._token}"
            for variant in selected:
                if variant.sku not in items:
                    items[variant.sku] = self._find_item(client, variant.sku)
                self._fetch_sales(client, variant, items[variant.sku], rates, now, result)
        for number, _ in result.rows[scope.limit :]:
            result.errors.append(RowError(number, (f"supera el límite de {scope.limit}",)))
        del result.rows[scope.limit :]
        return result

    @staticmethod
    def _reject(result: FetchResult, variant: CatalogVariant, reason: object) -> None:
        text = f"{variant.sku} {variant.size}: {reason}"
        result.errors.append(RowError(variant.variant_id, (text,)))

    def _find_item(self, client: httpx.Client, sku: str) -> Mapping[str, Any] | ValueError:
        """Producto con exactamente ese SKU, o el motivo por el que no se puede usar."""
        try:
            # alias escribe los SKU con espacio: «HQ7978 100».
            found = self._get(client, "/catalog", {"query": style_key(sku).replace("-", " ")})
            matches = [
                item
                for item in found.get("catalog_items") or []
                if style_key(item.get("sku") or "") == style_key(sku)
            ]
        except ValueError as exc:
            return exc
        except (LookupError, TypeError, AttributeError):
            return ValueError(UNEXPECTED)
        if len(matches) != 1:
            return ValueError(
                "GOAT tiene varios productos con ese SKU" if matches else "GOAT no tiene ese SKU"
            )
        return matches[0]

    def _fetch_sales(
        self,
        client: httpx.Client,
        variant: CatalogVariant,
        item: Mapping[str, Any] | ValueError,
        rates: EuroRates,
        now: datetime,
        result: FetchResult,
    ) -> None:
        try:
            if isinstance(item, ValueError):
                raise item
            catalog_id = item["catalog_id"]
            answer = self._get(
                client,
                "/pricing_insights/recent_sales",
                {
                    "catalog_id": catalog_id,
                    "size": us_size(variant.size, item, variant.brand),
                    "product_condition": "PRODUCT_CONDITION_NEW",
                    "packaging_condition": "PACKAGING_CONDITION_GOOD_CONDITION",
                    "limit": SALES_PER_VARIANT,
                },
            )
            sales = list(answer.get("recent_sales") or [])[:SALES_PER_VARIANT]
        except (LookupError, TypeError, AttributeError, InvalidOperation):
            self._reject(result, variant, UNEXPECTED)
            return
        except ValueError as exc:
            self._reject(result, variant, exc)
            return
        for sale in sales:
            try:
                observation = self._observation(variant, catalog_id, sale, rates, now)
            except (LookupError, TypeError, AttributeError):
                self._reject(result, variant, UNEXPECTED)
            except ValueError as exc:
                self._reject(result, variant, exc)
            else:
                if observation is not None:
                    result.rows.append((variant.variant_id, observation))

    @staticmethod
    def _observation(
        variant: CatalogVariant,
        catalog_id: str,
        sale: Mapping[str, Any],
        rates: EuroRates,
        now: datetime,
    ) -> ObservationInput | None:
        """Venta en EUR; ``None`` si es más antigua que lo que se analiza."""
        sold_at = datetime.fromisoformat(sale["purchased_at"])
        if sold_at.tzinfo is None:
            raise ValueError("venta sin zona horaria")
        sold_at = sold_at.astimezone(UTC)
        if sold_at > now:
            raise ValueError("venta con fecha futura")
        if sold_at < now - MAX_SALE_AGE:
            return None
        original = Money(int(sale["price_cents"]), PRICE_CURRENCY)
        rate = rates.before(sold_at.date())
        if rate is None:
            raise ValueError(f"sin tipo de cambio para el {sold_at:%d/%m/%Y}")
        converted = convert(original, rate).converted
        if converted.amount_minor <= 0:
            raise ValueError("precio no positivo")
        usd_per_euro = f"{1 / rate.rate:.4f}".replace(".", ",")
        return ObservationInput(
            brand=variant.brand,
            product_name=variant.product_name,
            sku=variant.sku,
            size=variant.size,
            source=SOURCE_NAME,
            observed_at=sold_at,
            price_minor=converted.amount_minor,
            currency=BASE_CURRENCY,
            observation_type=ObservationType.COMPLETED_SALE,
            condition=Condition.NEW,
            source_reference=(
                f"{catalog_id} · {original} · 1 EUR = {usd_per_euro} USD, BCE {rate.as_of:%d/%m/%Y}"
            ),
            variant_id=variant.variant_id,
        )

    def _get(self, client: httpx.Client, path: str, params: dict[str, Any]) -> Any:
        self._sleep(PAUSE_SECONDS)
        response = request(client, SOURCE_NAME, "GET", f"{API_URL}{path}", params=params)
        if response.status_code in (401, 403):
            raise PermissionDeniedError(
                f"GOAT rechaza el token (HTTP {response.status_code}). Revisa GOAT_API_TOKEN y "
                "que incluya el catálogo y las ventas recientes"
            )
        if response.status_code in (400, 404):
            raise ValueError(f"GOAT no admite la consulta (HTTP {response.status_code})")
        if response.status_code != httpx.codes.OK:
            raise ConnectorError(f"GOAT devuelve un error (HTTP {response.status_code})")
        return read_json(SOURCE_NAME, response)


def build_goat(settings: Settings) -> GoatConnector | None:
    """Conector configurado o ``None`` si falta el token."""
    if settings.goat_api_token is None:
        return None
    return GoatConnector(
        settings.goat_api_token.get_secret_value(), terms_accepted=settings.goat_terms_accepted
    )
