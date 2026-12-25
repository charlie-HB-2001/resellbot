"""Respaldo: precios pedidos en StockX y GOAT según KicksDB, un servicio ajeno a las dos.

Solo se pregunta por las tallas sin precio reciente de StockX o GOAT. Cada plataforma es una
fuente aparte. Son precios del mercado de EE. UU. en USD, convertidos con el cambio del BCE.
El plan gratuito da 1.000 consultas al mes, y de ahí salen los límites. Ver ``docs/KICKSDB.md``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.money import BASE_CURRENCY, ExchangeRate, Money, convert
from app.domain.sizes import equivalent_sizes
from app.domain.sources import KICKSDB_GOAT, KICKSDB_STOCKX
from app.infrastructure.connectors.base import (
    Availability,
    CatalogVariant,
    ConnectorError,
    ConnectorInfo,
    FetchResult,
    FetchScope,
    MarketConnector,
    PermissionDeniedError,
    RateLimitError,
    RowError,
    SourcePolicy,
)
from app.infrastructure.connectors.exchange import fetch_euro_rates
from app.infrastructure.connectors.http import read_json, request
from app.infrastructure.connectors.matching import size_key, style_key, take_turns
from app.infrastructure.connectors.stockx import match_variant

API_URL = "https://api.kicks.dev/v3"
TERMS_URL = "https://kicks.dev/terms"
MARKET, PRICE_CURRENCY = "US", "USD"
TIMEOUT_SECONDS = 10.0
PAUSE_SECONDS = 1.0
MONTHLY_REQUESTS = 1000
# KicksDB renueva sus datos cada 24 horas como mucho.
MIN_INTERVAL = timedelta(hours=24)
# Dos consultas por SKU, dos plataformas y 31 días: 8 x 2 x 2 x 31 = 992.
MAX_SKUS_PER_RUN = 8
MAX_AGE = timedelta(days=7)

_CHILD_OR_BABY = re.compile(r"\b(gs|ps|td|kids|youth|toddler|infant)\b")
_WOMEN = re.compile(r"\b(wmns|women|womens)\b")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _next_month(now: datetime) -> datetime:
    year, month = divmod(now.year * 12 + now.month, 12)
    return now.replace(year=year, month=month + 1, day=1, hour=1, minute=0)


def stockx_ask(variant: CatalogVariant, product: Mapping[str, Any]) -> Mapping[str, Any]:
    """La talla pedida, comparada con todas las equivalencias que da KicksDB."""
    offered = {v["id"]: v for v in product.get("variants") or [] if not v.get("hidden")}
    charts = [
        {
            "variantId": key,
            "sizeChart": {
                "defaultConversion": {"size": v["size"], "type": v.get("size_type")},
                "availableConversions": v.get("sizes") or [],
            },
        }
        for key, v in offered.items()
    ]
    return offered[match_variant(variant.size, charts)]


def goat_ask(variant: CatalogVariant, product: Mapping[str, Any]) -> Mapping[str, Any]:
    """La talla pedida. KicksDB no dice el género en GOAT: se deduce del nombre del producto."""
    names = f"{product.get('name') or ''} {product.get('slug') or ''}".lower().replace("-", " ")
    if _CHILD_OR_BABY.search(names):
        raise ValueError("es un producto infantil y no se puede asegurar la talla")
    row = equivalent_sizes(variant.brand, variant.size)
    women = _WOMEN.search(names) is not None
    if row is not None:
        wanted = row.us_women if women else row.us_men
    else:
        system, gender, value = size_key(variant.size)
        wanted = value if (system, gender) == ("US", "W" if women else "M") else None
    if wanted is None:
        raise ValueError(f"no hay equivalencia segura de {variant.size}")
    found = [
        v
        for v in product.get("variants") or []
        if str(v["size"]).removesuffix(".0") == wanted and v.get("available") is not False
    ]
    if len(found) != 1:
        raise ValueError(f"no tiene precio de la talla {variant.size}")
    return found[0]


@dataclass(frozen=True, slots=True)
class Shop:
    key: str
    path: str
    source_name: str
    condition: Condition
    pick: Callable[[CatalogVariant, Mapping[str, Any]], Mapping[str, Any]]
    options: Mapping[str, str]


SHOPS = (
    Shop(
        "kicksdb_stockx",
        "stockx",
        KICKSDB_STOCKX,
        Condition.NEW,
        stockx_ask,
        {"display[variants]": "true", "market": MARKET, "currency": PRICE_CURRENCY},
    ),
    # KicksDB no dice si el precio de GOAT es de un par nuevo: no se supone.
    Shop("kicksdb_goat", "goat", KICKSDB_GOAT, Condition.UNKNOWN, goat_ask, {"market": MARKET}),
)


class KicksDbConnector(MarketConnector):
    def __init__(
        self,
        api_key: str,
        shop: Shop,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._shop = shop
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key=self._shop.key,
            source_name=self._shop.source_name,
            source_type=SourceType.MARKETPLACE,
            access_method="API de KicksDB, un servicio ajeno a la plataforma, con tu clave",
            permission_verified=True,
            permission_note=(
                "Respaldo que elegiste usar. Las condiciones de KicksDB permiten guardar sus "
                "datos, pero la plataforma no lo autoriza ni lo respalda"
            ),
            min_interval=MIN_INTERVAL,
            terms_url=TERMS_URL,
            max_retention=MAX_AGE,
            is_backup=True,
            policy=SourcePolicy(
                documentation="https://docs.kicks.dev",
                authentication="Clave de API de tu cuenta de KicksDB",
                allowed_data="Precio pedido más bajo por talla en EE. UU., en USD",
                rate_limits=(
                    f"Una carga al día, {MAX_SKUS_PER_RUN} SKU como máximo, para no pasar de "
                    f"{MONTHLY_REQUESTS} consultas al mes"
                ),
                cost="Gratis hasta 1.000 consultas al mes",
                attribution="Se muestra siempre como KicksDB, con el importe en USD y el cambio",
                retention="Solo el último precio, 7 días como máximo",
                on_error="Suspende la fuente si falla la clave; sin cupo, espera al mes siguiente",
            ),
        )

    def availability(self) -> Availability:
        return Availability(True)

    def fetch(self, scope: FetchScope) -> FetchResult:
        result = FetchResult()
        groups: dict[str, list[CatalogVariant]] = {}
        for variant in scope.variants:
            if variant.sku and (scope.skus is None or variant.sku in scope.skus):
                groups.setdefault(variant.sku, []).append(variant)
        if not groups:
            return result
        now = self._clock()
        selected = take_turns(sorted(groups), MAX_SKUS_PER_RUN, now, MIN_INTERVAL)
        for sku in sorted(groups.keys() - set(selected)):
            self._reject(result, groups[sku][0], "queda para la próxima carga")
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as client:
            # Sin la clave: el BCE no debe recibirla.
            rate = fetch_euro_rates(client, PRICE_CURRENCY).before(now.date())
            if rate is None:
                raise ConnectorError("Sin tipo de cambio para hoy")
            client.headers["Authorization"] = f"Bearer {self._api_key}"
            for sku in selected:
                try:
                    product = self._find_product(client, sku, now)
                except (LookupError, TypeError, AttributeError):
                    product = ValueError("respuesta de KicksDB con un formato inesperado")
                except ValueError as exc:
                    product = exc
                for variant in groups[sku]:
                    self._add(result, variant, product, rate, now)
        for number, _ in result.rows[scope.limit :]:
            result.errors.append(RowError(number, (f"supera el límite de {scope.limit}",)))
        del result.rows[scope.limit :]
        return result

    @staticmethod
    def _reject(result: FetchResult, variant: CatalogVariant, reason: object) -> None:
        text = f"{variant.sku} {variant.size}: {reason}"
        result.errors.append(RowError(variant.variant_id, (text,)))

    def _add(
        self,
        result: FetchResult,
        variant: CatalogVariant,
        product: Mapping[str, Any] | ValueError,
        rate: ExchangeRate,
        now: datetime,
    ) -> None:
        try:
            if isinstance(product, ValueError):
                raise product
            observation = self._observation(variant, product, rate, now)
        except (LookupError, TypeError, AttributeError):
            self._reject(result, variant, "respuesta de KicksDB con un formato inesperado")
        except ValueError as exc:
            self._reject(result, variant, exc)
        else:
            result.rows.append((variant.variant_id, observation))

    def _observation(
        self,
        variant: CatalogVariant,
        product: Mapping[str, Any],
        rate: ExchangeRate,
        now: datetime,
    ) -> ObservationInput:
        offer = self._shop.pick(variant, product)
        if offer["currency"] != PRICE_CURRENCY:
            raise ValueError(f"KicksDB responde en {offer['currency']}, no en {PRICE_CURRENCY}")
        if not offer.get("lowest_ask"):
            raise ValueError("KicksDB no tiene precio ahora")
        if offer.get("updated_at"):
            updated = datetime.fromisoformat(offer["updated_at"])
            if updated.tzinfo is None or updated < now - MAX_AGE:
                raise ValueError("el precio de KicksDB lleva más de 7 días sin actualizarse")
        original = Money.parse(str(offer["lowest_ask"]), PRICE_CURRENCY)
        price = convert(original, rate).converted
        if price.amount_minor <= 0:
            raise ValueError("precio no positivo")
        usd_per_euro = f"{1 / rate.rate:.4f}".replace(".", ",")
        return ObservationInput(
            brand=variant.brand,
            product_name=variant.product_name,
            sku=variant.sku,
            size=variant.size,
            source=self._shop.source_name,
            observed_at=now,
            price_minor=price.amount_minor,
            currency=BASE_CURRENCY,
            observation_type=ObservationType.ASK,
            condition=self._shop.condition,
            region=MARKET,
            source_reference=(
                f"KicksDB · {original} · 1 EUR = {usd_per_euro} USD, BCE {rate.as_of:%d/%m/%Y}"
            ),
            variant_id=variant.variant_id,
        )

    def _find_product(self, client: httpx.Client, sku: str, now: datetime) -> Mapping[str, Any]:
        """Producto con exactamente ese SKU; nunca el más parecido."""
        path = f"/{self._shop.path}/products"
        matches = [
            product
            for product in self._get(client, path, {"query": sku}, now) or []
            if style_key(sku) in map(style_key, (product.get("sku") or "").split("/"))
        ]
        if len(matches) != 1:
            raise ValueError(
                "KicksDB tiene varios productos con ese SKU"
                if matches
                else "KicksDB no tiene ese SKU"
            )
        product_id = quote(str(matches[0]["id"]), safe="")
        return self._get(client, f"{path}/{product_id}", self._shop.options, now)

    def _get(
        self, client: httpx.Client, path: str, params: Mapping[str, str], now: datetime
    ) -> Any:
        self._sleep(PAUSE_SECONDS)
        response = request(client, "KicksDB", "GET", f"{API_URL}{path}", params=params)
        if response.status_code in (401, 403):
            # También responde 401 cuando se acaba el cupo del mes.
            used = response.headers.get("X-Quota-Current", "")
            if used.isdecimal() and int(used) >= MONTHLY_REQUESTS:
                raise RateLimitError(
                    "Se acabaron las consultas de este mes en KicksDB",
                    retry_after=_next_month(now) - now,
                )
            raise PermissionDeniedError(
                f"KicksDB rechaza la clave (HTTP {response.status_code}). Revisa KICKSDB_API_KEY "
                "y si te quedan consultas este mes"
            )
        if response.status_code in (400, 404, 422):
            raise ValueError(f"KicksDB no admite la consulta (HTTP {response.status_code})")
        if response.status_code != httpx.codes.OK:
            raise ConnectorError(f"KicksDB devuelve un error (HTTP {response.status_code})")
        return read_json("KicksDB", response)["data"]


def build_kicksdb(settings: Settings) -> list[KicksDbConnector]:
    """Una fuente por plataforma, o ninguna si falta la clave."""
    if settings.kicksdb_api_key is None:
        return []
    key = settings.kicksdb_api_key.get_secret_value()
    return [KicksDbConnector(key, shop) for shop in SHOPS]
