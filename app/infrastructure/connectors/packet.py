"""Respaldo: precios pedidos en StockX según Packet, un servicio ajeno a StockX.

Packet sustituye a KicksDB, que ya no admite cuentas nuevas. Solo se pregunta por las tallas sin
precio reciente de StockX o GOAT. Son precios del mercado de EE. UU. en USD, convertidos con el
cambio del BCE. Ver ``docs/PACKET.md``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.config import Settings
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.money import BASE_CURRENCY, ExchangeRate, Money, convert
from app.domain.sources import PACKET_STOCKX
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
    RateLimitError,
    RowError,
    SourcePolicy,
)
from app.infrastructure.connectors.exchange import fetch_euro_rates
from app.infrastructure.connectors.http import read_json, request
from app.infrastructure.connectors.matching import style_key, take_turns
from app.infrastructure.connectors.stockx import match_variant

# Rutas con el formato de KicksDB. Packet las da por antiguas, pero son las únicas que documentan
# la moneda de cada precio.
PRODUCTS_URL = "https://api.pckt.sh/v1/kdb/stockx/products"
# En directo, desde StockX: más caro y más lento.
LIVE_SEARCH_URL = "https://api.pckt.sh/v1/stockx/search"
LIVE_PRODUCT_URL = "https://api.pckt.sh/v1/stockx/product"
HOME_URL = "https://pckt.sh"
MARKET, PRICE_CURRENCY = "US", "USD"
TIMEOUT_SECONDS = 10.0
LIVE_TIMEOUT_SECONDS = 30.0
PAUSE_SECONDS = 1.0
# Su límite es de una petición por segundo: tras un HTTP 429 basta con esperar un poco.
RETRY_AFTER = timedelta(minutes=1)
# Packet renueva sus datos cada 24 horas como mucho.
MIN_INTERVAL = timedelta(hours=24)
# Una consulta por SKU: 8 x 31 = 248 al mes como máximo.
MAX_SKUS_PER_RUN = 8
MAX_AGE = timedelta(days=7)
# Plan gratuito, según su web el 25/12/2026. Packet no dice por API cuántos créditos quedan.
FREE_CREDITS_PER_MONTH = 500
_TENTHS_PER_QUERY, _TENTHS_PER_LIVE_QUERY = 6, 10


def estimated_credits(queries: int, live: int = 0) -> int:
    """Créditos que habrán gastado, redondeados hacia arriba."""
    return -(-(queries * _TENTHS_PER_QUERY + live * _TENTHS_PER_LIVE_QUERY) // 10)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def lowest_ask(variant: CatalogVariant, product: Mapping[str, Any]) -> Mapping[str, Any]:
    """La talla pedida, comparada con todas las equivalencias que da Packet."""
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


def _is_style(node: Mapping[str, Any], sku: str) -> bool:
    """Si un producto en directo lleva exactamente ese SKU."""
    return any(
        style_key(sku) in map(style_key, str(trait.get("value") or "").split("/"))
        for trait in node.get("traits") or []
        if str(trait.get("name")).lower() in ("style", "sku")
    )


def _live_offers(product: Mapping[str, Any]) -> dict[str, Any]:
    """Un producto en directo, con la forma de los guardados."""
    offers = []
    for variant in product.get("variants") or []:
        chart = variant.get("sizeChart") or {}
        state = (variant.get("market") or {}).get("state") or {}
        offers.append(
            {
                "id": variant["id"],
                "hidden": variant.get("hidden"),
                "size": chart.get("baseSize"),
                "size_type": chart.get("baseType"),
                "sizes": chart.get("displayOptions") or [],
                "lowest_ask": (state.get("lowestAsk") or {}).get("amount"),
                "currency": PRICE_CURRENCY,  # la que se ha pedido: la respuesta no la repite
            }
        )
    return {"variants": offers}


class PacketConnector(MarketConnector):
    def __init__(
        self,
        api_key: str,
        *,
        terms_accepted: bool,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._terms_accepted = terms_accepted
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key="packet_stockx",
            source_name=PACKET_STOCKX,
            source_type=SourceType.MARKETPLACE,
            access_method="API de Packet, un servicio ajeno a StockX, con tu clave",
            permission_verified=self._terms_accepted,
            permission_note=(
                "Has confirmado que Packet te permite guardar sus datos. StockX no lo autoriza "
                "ni lo respalda"
                if self._terms_accepted
                else "Falta que confirmes el permiso con PACKET_TERMS_ACCEPTED=true"
            ),
            min_interval=MIN_INTERVAL,
            terms_url=HOME_URL,
            max_retention=MAX_AGE,
            is_backup=True,
            by_variant=True,
            offers_live=True,
            policy=SourcePolicy(
                documentation="https://api.pckt.sh/openapi.json",
                authentication="Clave de API de tu cuenta de Packet",
                allowed_data="Precio pedido más bajo por talla en EE. UU., en USD",
                rate_limits=(
                    f"Una carga al día, con {MAX_SKUS_PER_RUN} SKU como máximo. A mano, cuando "
                    "quieras: una consulta por segundo"
                ),
                cost="Plan gratuito con créditos limitados; cada consulta gasta créditos",
                attribution="Se muestra siempre como Packet, con el importe en USD y el cambio",
                retention="Solo el último precio, 7 días como máximo",
                on_error="Suspende la fuente si falla la clave; sin créditos, espera un día",
            ),
        )

    def availability(self) -> Availability:
        return Availability(True)

    def check(self) -> None:
        with (
            httpx.Client(
                timeout=TIMEOUT_SECONDS,
                transport=self._transport,
                headers={"Authorization": f"Bearer {self._api_key}"},
            ) as client,
            suppress(ValueError),
        ):  # responde, aunque no tenga ese producto
            self._find_product(client, KNOWN_SKU)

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
        timeout = LIVE_TIMEOUT_SECONDS if scope.live else TIMEOUT_SECONDS
        with httpx.Client(timeout=timeout, transport=self._transport) as client:
            # Sin la clave: el BCE no debe recibirla.
            rate = fetch_euro_rates(client, PRICE_CURRENCY).before(now.date())
            if rate is None:
                raise ConnectorError("Sin tipo de cambio para hoy")
            client.headers["Authorization"] = f"Bearer {self._api_key}"
            for position, sku in enumerate(selected):
                try:
                    if scope.live:
                        product = self._live_product(client, sku, scope, result)
                    else:
                        product = self._find_product(client, sku)
                except RateLimitError as exc:
                    if position == 0:
                        raise
                    # Lo ya consultado está pagado: se guarda, y el resto queda para otra vez.
                    for pending in selected[position:]:
                        self._reject(result, groups[pending][0], exc)
                    break
                except (LookupError, TypeError, AttributeError):
                    product = ValueError("respuesta de Packet con un formato inesperado")
                except ValueError as exc:
                    product = exc
                for variant in groups[sku]:
                    self._add(result, variant, product, rate, now, live=scope.live)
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
        *,
        live: bool,
    ) -> None:
        try:
            if isinstance(product, ValueError):
                raise product
            observation = self._observation(variant, product, rate, now, live=live)
        except (LookupError, TypeError, AttributeError):
            self._reject(result, variant, "respuesta de Packet con un formato inesperado")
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
        *,
        live: bool,
    ) -> ObservationInput:
        offer = lowest_ask(variant, product)
        if offer["currency"] != PRICE_CURRENCY:
            raise ValueError(f"Packet responde en {offer['currency']}, no en {PRICE_CURRENCY}")
        if not offer.get("lowest_ask"):
            raise ValueError("Packet no tiene precio ahora")
        if offer.get("updated_at"):
            updated = datetime.fromisoformat(offer["updated_at"])
            if updated.tzinfo is None or updated < now - MAX_AGE:
                raise ValueError("el precio de Packet lleva más de 7 días sin actualizarse")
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
            source=PACKET_STOCKX,
            observed_at=now,
            price_minor=price.amount_minor,
            currency=BASE_CURRENCY,
            observation_type=ObservationType.ASK,
            condition=Condition.NEW,
            region=MARKET,
            source_reference=(
                f"{'Packet en directo' if live else 'Packet'} · {original} · "
                f"1 EUR = {usd_per_euro} USD, BCE {rate.as_of:%d/%m/%Y}"
            ),
            variant_id=variant.variant_id,
        )

    def _find_product(self, client: httpx.Client, sku: str) -> Mapping[str, Any]:
        """Producto con exactamente ese SKU; nunca el más parecido."""
        params = {"query": sku, "market": MARKET, "display[variants]": "true"}
        matches = [
            product
            for product in self._get(client, PRODUCTS_URL, params) or []
            if style_key(sku) in map(style_key, (product.get("sku") or "").split("/"))
        ]
        if len(matches) != 1:
            raise ValueError(
                "Packet tiene varios productos con ese SKU"
                if matches
                else "Packet no tiene ese SKU"
            )
        return matches[0]

    def _live_product(
        self, client: httpx.Client, sku: str, scope: FetchScope, result: FetchResult
    ) -> Mapping[str, Any]:
        """El producto con sus precios de ahora. Buscarlo cuesta una consulta más."""
        region = {"country_code": MARKET, "currency_code": PRICE_CURRENCY}
        reference = scope.references.get(sku)
        if reference is None:
            found = self._get(client, LIVE_SEARCH_URL, {"query": sku, **region}, live=True)
            nodes = [edge["node"] for edge in found["browse"]["results"]["edges"]]
            ids = {node["id"] for node in nodes if _is_style(node, sku)}
            if len(ids) != 1:
                raise ValueError(
                    "StockX tiene varios productos con ese SKU"
                    if ids
                    else "StockX no encuentra ese SKU"
                )
            reference = ids.pop()
        result.references[sku] = None  # hasta comprobar que sigue siendo ese
        data = self._get(client, LIVE_PRODUCT_URL, {"id": reference, **region}, live=True)
        product = data["product"]
        if product is None or not _is_style(product, sku):
            raise ValueError("Packet ha respondido con otro producto. Vuelve a consultarlo")
        offers = _live_offers(product)
        result.references[sku] = reference
        return offers

    def _get(
        self, client: httpx.Client, url: str, params: Mapping[str, str], *, live: bool = False
    ) -> Any:
        self._sleep(PAUSE_SECONDS)
        response = request(client, "Packet", "GET", url, retry_after=RETRY_AFTER, params=params)
        if response.status_code == httpx.codes.PAYMENT_REQUIRED:
            raise RateLimitError(
                "Se acabaron los créditos de Packet. Mira tu saldo en pckt.sh",
                retry_after=MIN_INTERVAL,
            )
        if response.status_code in (401, 403):
            raise PermissionDeniedError(
                f"Packet rechaza la clave (HTTP {response.status_code}). Revisa PACKET_API_KEY "
                "y si te quedan créditos"
            )
        # La ha atendido, encuentre algo o no.
        if live:
            self.paid_live_queries += 1
        else:
            self.paid_queries += 1
        if response.status_code in (400, 404, 422):
            raise ValueError(f"Packet no admite la consulta (HTTP {response.status_code})")
        if response.status_code != httpx.codes.OK:
            raise ConnectorError(f"Packet devuelve un error (HTTP {response.status_code})")
        return read_json("Packet", response)["data"]


def build_packet(settings: Settings) -> PacketConnector | None:
    """El respaldo, o ``None`` si falta la clave."""
    if settings.packet_api_key is None:
        return None
    return PacketConnector(
        settings.packet_api_key.get_secret_value(), terms_accepted=settings.packet_terms_accepted
    )
