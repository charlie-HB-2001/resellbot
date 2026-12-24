"""Conector de StockX con su API oficial (v2). Solo lee el catálogo y sus precios.

Guarda el precio pedido más bajo (``ask``) y la puja más alta (``bid``) de cada variante
propia con SKU. La API no ofrece ventas completadas y aquí nunca se presentan como tales.
El acceso y sus condiciones están en ``docs/STOCKX.md``.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from app.config import Settings
from app.domain.errors import ErrorKind
from app.domain.models import Condition, ObservationInput, ObservationType, SourceType
from app.domain.money import BASE_CURRENCY, MoneyError, parse_amount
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

SOURCE_NAME = "StockX"
API_URL = "https://api.stockx.com/v2"
AUTH_URL = "https://accounts.stockx.com"
AUDIENCE = "gateway.stockx.com"
SCOPES = "offline_access openid"
TERMS_URL = "https://developer.stockx.com/portal/license-agreement"
TIMEOUT_SECONDS = 10.0
# StockX admite 1 consulta por segundo y 25.000 al día. Hacen falta tres por SKU: con este
# máximo, una carga cabe en los 2 minutos de una tarea.
PAUSE_SECONDS = 1.0
MAX_SKUS_PER_RUN = 20
MIN_INTERVAL = timedelta(hours=6)
# Sus condiciones prohíben archivar los datos (§1.6): solo se guarda el último precio.
MAX_RETENTION = timedelta(days=7)
DEFAULT_RETRY_AFTER = timedelta(hours=1)
CONNECT_HINT = "Ejecuta: python scripts/connect_stockx.py"

_PRICES = (
    ("lowestAskAmount", ObservationType.ASK),
    ("highestBidAmount", ObservationType.BID),
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- Autorización ---------------------------------------------------------------------


class TokenStore:
    """Token de renovación en un archivo local, fuera del repositorio."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> str | None:
        try:
            token = json.loads(self._path.read_text(encoding="utf-8"))["refresh_token"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return token if isinstance(token, str) and token else None

    def save(self, token: str) -> None:
        """Sustituye el archivo de una vez: un corte no deja el token a medias."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({"refresh_token": token}, file)
        temporary.replace(self._path)


def _retry_after(response: httpx.Response) -> timedelta:
    value = response.headers.get("Retry-After", "")
    if value.isascii() and value.isdigit():
        return timedelta(seconds=min(int(value), 7 * 24 * 3600))
    return DEFAULT_RETRY_AFTER


def _request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    try:
        response = client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        # "from None": la excepción original puede incluir credenciales.
        raise ConnectorError(f"StockX no responde ({type(exc).__name__})") from None
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        raise RateLimitError("StockX pide esperar (HTTP 429)", retry_after=_retry_after(response))
    return response


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise ConnectorError("Respuesta de StockX ilegible", kind=ErrorKind.INVALID_DATA) from None


class StockXAuth:
    """OAuth de StockX: el usuario autoriza una vez y después se renueva solo."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        store: TokenStore,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._store = store
        self._transport = transport

    @property
    def connected(self) -> bool:
        return self._store.load() is not None

    def authorize_url(self, state: str) -> str:
        query = {
            "response_type": "code",
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "scope": SCOPES,
            "audience": AUDIENCE,
            "state": state,
        }
        return f"{AUTH_URL}/authorize?{urlencode(query)}"

    def connect(self, code: str) -> None:
        """Cambia el código de autorización por el token de renovación y lo guarda."""
        tokens = self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect_uri,
            }
        )
        if not tokens.get("refresh_token"):
            raise PermissionDeniedError("StockX no ha dado un token de renovación")
        self._store.save(tokens["refresh_token"])

    def access_token(self) -> str:
        refresh = self._store.load()
        if refresh is None:
            raise PermissionDeniedError(f"StockX sin conectar. {CONNECT_HINT}")
        tokens = self._token(
            {"grant_type": "refresh_token", "refresh_token": refresh, "audience": AUDIENCE}
        )
        renewed = tokens.get("refresh_token")
        if renewed and renewed != refresh:
            self._store.save(renewed)
        return tokens["access_token"]

    def _token(self, data: dict[str, str]) -> dict[str, Any]:
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as client:
            response = _request(
                client,
                "POST",
                f"{AUTH_URL}/oauth/token",
                data={"client_id": self._client_id, "client_secret": self._client_secret, **data},
            )
        if response.status_code in (400, 401, 403):
            raise PermissionDeniedError(
                f"StockX rechaza la autorización (HTTP {response.status_code}). {CONNECT_HINT}"
            )
        if response.status_code != httpx.codes.OK:
            raise ConnectorError(f"StockX no autoriza ahora (HTTP {response.status_code})")
        tokens = _json(response)
        if not isinstance(tokens, dict) or not tokens.get("access_token"):
            raise ConnectorError("Respuesta de StockX ilegible", kind=ErrorKind.INVALID_DATA)
        return tokens


# --- Tallas ---------------------------------------------------------------------------

_GENDERS = frozenset({"M", "W"})
_SYSTEMS = frozenset({"EU", "US", "UK", "JP", "CM"})


def _size_key(size: str, kind: str = "") -> tuple[str, str, str]:
    """``(sistema, género, talla)``; vacío lo que no se indica. No convierte tallas."""
    words = re.sub(r"(?<=\d)(?=[MW]\b)", " ", f"{kind} {size}".upper()).split()
    system = next((w for w in words if w in _SYSTEMS), "")
    numeric = any(any(c.isdigit() for c in w) for w in words)
    gender = next((w for w in words if w in _GENDERS), "") if numeric else ""
    value = " ".join(w for w in words if w not in ({system, gender} if numeric else {system}))
    # En las tallas de letras (S, M, L) StockX puede añadir un sistema que aquí no se usa.
    return (system if numeric else ""), gender, value


def match_variant(size: str, variants: list[Mapping[str, Any]]) -> str:
    """``variantId`` de la talla pedida o ``ValueError`` si no hay una sola.

    Solo compara con las tallas que publica StockX. ``US 9`` sin género solo sirve si no
    hay una talla US de mujer con el mismo número.
    """
    if size == "ONE SIZE" and len(variants) == 1:
        return variants[0]["variantId"]
    system, gender, value = _size_key(size)
    found: dict[str, set[str]] = {}
    for variant in variants:
        chart = variant["sizeChart"]
        for conversion in [chart["defaultConversion"], *chart["availableConversions"]]:
            if not conversion.get("size"):
                continue
            other = _size_key(conversion["size"], conversion.get("type") or "")
            same_gender = not gender or gender == other[1]
            if (system, value) == (other[0], other[2]) and same_gender:
                found.setdefault(other[1], set()).add(variant["variantId"])
    ids = set().union(*found.values())
    if not ids:
        raise ValueError(f"StockX no tiene la talla {size}")
    if len(ids) > 1 or len(found) > 1:
        raise ValueError(f"la talla {size} es ambigua en StockX; indica el género (US 9 W)")
    return ids.pop()


# --- Conector -------------------------------------------------------------------------


def _style_key(style: str) -> str:
    return re.sub(r"[\s-]+", "-", style.strip().upper())


class StockXConnector(MarketConnector):
    def __init__(
        self,
        api_key: str,
        auth: StockXAuth,
        *,
        terms_accepted: bool,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._auth = auth
        self._terms_accepted = terms_accepted
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    @property
    def info(self) -> ConnectorInfo:
        return ConnectorInfo(
            key="stockx",
            source_name=SOURCE_NAME,
            source_type=SourceType.MARKETPLACE,
            access_method="API oficial v2 con tu cuenta de desarrollador; solo lectura",
            permission_verified=self._terms_accepted,
            permission_note=(
                "Has confirmado que StockX aprobó tu acceso y que sus condiciones permiten este uso"
                if self._terms_accepted
                else "Falta que confirmes las condiciones con STOCKX_TERMS_ACCEPTED=true"
            ),
            min_interval=MIN_INTERVAL,
            terms_url=TERMS_URL,
            max_retention=MAX_RETENTION,
            policy=SourcePolicy(
                documentation="https://developer.stockx.com",
                authentication="Clave de API y OAuth con la cuenta del usuario",
                allowed_data="Catálogo, precio pedido más bajo y puja más alta. Sin ventas",
                rate_limits=(
                    f"Una carga cada 6 horas, {MAX_SKUS_PER_RUN} SKU como máximo, "
                    f"{PAUSE_SECONDS} s entre consultas"
                ),
                cost="Consulta las condiciones de tu cuenta de desarrollador",
                attribution="Cada precio conserva la fuente StockX y el enlace al producto",
                retention="Solo el último precio, 7 días como máximo: no se pueden archivar",
                on_error="Suspende la fuente si falla el permiso; si hay límite, espera",
            ),
        )

    def availability(self) -> Availability:
        if self._auth.connected:
            return Availability(True)
        return Availability(False, f"StockX sin conectar. {CONNECT_HINT}")

    def fetch(self, scope: FetchScope) -> FetchResult:
        groups: dict[str, list[CatalogVariant]] = {}
        for variant in scope.variants:
            if variant.sku and (scope.skus is None or variant.sku in scope.skus):
                groups.setdefault(variant.sku, []).append(variant)
        result = FetchResult()
        if not groups:
            return result
        now = self._clock()
        selected = self._select(sorted(groups), now)
        for sku in sorted(groups.keys() - set(selected)):
            result.errors.append(
                RowError(groups[sku][0].variant_id, (f"{sku}: queda para la próxima carga",))
            )
        headers = {
            "Authorization": f"Bearer {self._auth.access_token()}",
            "x-api-key": self._api_key,
        }
        with httpx.Client(
            timeout=TIMEOUT_SECONDS, transport=self._transport, headers=headers
        ) as client:
            for sku in selected:
                self._fetch_sku(client, sku, groups[sku], now, result)
        if len(result.rows) > scope.limit:
            for number, _ in result.rows[scope.limit :]:
                result.errors.append(RowError(number, (f"supera el límite de {scope.limit}",)))
            del result.rows[scope.limit :]
        return result

    @staticmethod
    def _select(skus: list[str], now: datetime) -> list[str]:
        """Como mucho ``MAX_SKUS_PER_RUN``; si hay más, cada carga sigue por donde toca."""
        if len(skus) <= MAX_SKUS_PER_RUN:
            return skus
        turn = int(now.timestamp() // MIN_INTERVAL.total_seconds())
        start = turn * MAX_SKUS_PER_RUN % len(skus)
        return (skus[start:] + skus[:start])[:MAX_SKUS_PER_RUN]

    def _fetch_sku(
        self,
        client: httpx.Client,
        sku: str,
        wanted: list[CatalogVariant],
        now: datetime,
        result: FetchResult,
    ) -> None:
        def reject(variant: CatalogVariant, reason: object) -> None:
            result.errors.append(RowError(variant.variant_id, (f"{sku} {variant.size}: {reason}",)))

        try:
            product = self._find_product(client, sku)
            path = f"/catalog/products/{quote(product['productId'], safe='')}"
            variants = self._get(client, f"{path}/variants")
            market = {
                item["variantId"]: item
                for item in self._get(
                    client, f"{path}/market-data", {"currencyCode": BASE_CURRENCY}
                )
            }
        except (LookupError, TypeError, AttributeError):
            for variant in wanted:
                reject(variant, "respuesta de StockX con un formato inesperado")
            return
        except ValueError as exc:
            for variant in wanted:
                reject(variant, exc)
            return
        reference = f"https://stockx.com/{product['urlKey']}" if product.get("urlKey") else None
        for variant in wanted:
            try:
                data = market.get(match_variant(variant.size, variants)) or {}
                prices = self._prices(data)
            except (LookupError, TypeError, AttributeError):
                reject(variant, "respuesta de StockX con un formato inesperado")
                continue
            except ValueError as exc:
                reject(variant, exc)
                continue
            if not prices:
                reject(variant, "StockX no tiene precios ahora")
            for kind, price_minor in prices:
                observation = ObservationInput(
                    brand=variant.brand,
                    product_name=variant.product_name,
                    sku=variant.sku,
                    size=variant.size,
                    source=SOURCE_NAME,
                    observed_at=now,
                    price_minor=price_minor,
                    currency=BASE_CURRENCY,
                    observation_type=kind,
                    condition=Condition.NEW,
                    source_reference=reference,
                    variant_id=variant.variant_id,
                )
                result.rows.append((variant.variant_id, observation))

    @staticmethod
    def _prices(data: Mapping[str, Any]) -> list[tuple[ObservationType, int]]:
        if data and data["currencyCode"] != BASE_CURRENCY:
            raise ValueError(f"StockX responde en {data['currencyCode']}, no en {BASE_CURRENCY}")
        prices = []
        for name, kind in _PRICES:
            if data.get(name) is None:
                continue
            try:
                price = parse_amount(str(data[name]), BASE_CURRENCY)
            except MoneyError as exc:
                raise ValueError(str(exc)) from None
            if price > 0:
                prices.append((kind, price))
        return prices

    def _find_product(self, client: httpx.Client, sku: str) -> Mapping[str, Any]:
        """Producto cuyo ``styleId`` es exactamente el SKU; nunca el más parecido."""
        found = self._get(client, "/catalog/search", {"query": sku, "pageSize": 50})
        matches = [
            product
            for product in found["products"]
            if _style_key(sku) in map(_style_key, (product.get("styleId") or "").split("/"))
        ]
        if not matches:
            raise ValueError("StockX no tiene ese SKU")
        if len(matches) > 1:
            raise ValueError("StockX tiene varios productos con ese SKU")
        return matches[0]

    def _get(self, client: httpx.Client, path: str, params: dict[str, Any] | None = None) -> Any:
        self._sleep(PAUSE_SECONDS)
        response = _request(client, "GET", f"{API_URL}{path}", params=params)
        if response.status_code in (401, 403):
            raise PermissionDeniedError(
                f"StockX rechaza el acceso (HTTP {response.status_code}). Revisa la clave de API"
            )
        if response.status_code == httpx.codes.NOT_FOUND:
            raise ValueError("StockX no encuentra el producto")
        if response.status_code != httpx.codes.OK:
            raise ConnectorError(f"StockX devuelve un error (HTTP {response.status_code})")
        return _json(response)


def build_auth(settings: Settings) -> StockXAuth | None:
    if not settings.stockx_configured:
        return None
    return StockXAuth(
        settings.stockx_client_id,
        settings.stockx_client_secret.get_secret_value(),
        settings.stockx_redirect_uri,
        TokenStore(Path(settings.stockx_token_file)),
    )


def build_stockx(settings: Settings) -> StockXConnector | None:
    """Conector configurado o ``None`` si faltan las credenciales."""
    auth = build_auth(settings)
    if auth is None:
        return None
    return StockXConnector(
        settings.stockx_api_key.get_secret_value(),
        auth,
        terms_accepted=settings.stockx_terms_accepted,
    )
