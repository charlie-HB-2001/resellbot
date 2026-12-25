"""Conector de StockX con respuestas simuladas: ninguna prueba sale a la red."""

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.domain.models import Condition, ObservationType
from app.infrastructure.connectors.base import (
    CatalogVariant,
    ConnectorError,
    FetchScope,
    PermissionDeniedError,
    RateLimitError,
)
from app.infrastructure.connectors.matching import take_turns
from app.infrastructure.connectors.registry import build_connectors
from app.infrastructure.connectors.stockx import (
    MAX_SKUS_PER_RUN,
    MIN_INTERVAL,
    StockXAuth,
    StockXConnector,
    TokenStore,
    match_variant,
)

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
PANDA = CatalogVariant(7, "Nike", "Dunk Low", "DD1391-100", "EU 42.5")


def _variant(variant_id: str, *sizes: tuple[str, str]) -> dict:
    conversions = [{"size": size, "type": kind} for kind, size in sizes]
    return {
        "variantId": variant_id,
        "sizeChart": {"defaultConversion": conversions[0], "availableConversions": conversions},
    }


VARIANTS = [
    _variant("v9", ("us m", "US M 9"), ("us w", "US W 10.5"), ("eu", "EU 42.5")),
    _variant("v10", ("us m", "10"), ("us w", "11.5"), ("eu", "44")),
]


def _responses() -> dict[str, object]:
    return {
        "/oauth/token": {"access_token": "acceso", "refresh_token": "renovado"},
        "/v2/catalog/search": {
            "products": [
                {"productId": "otro", "styleId": "DD1391-103", "urlKey": "otro"},
                {"productId": "p1", "styleId": "DD1391-100", "urlKey": "dunk-panda"},
            ]
        },
        "/v2/catalog/products/p1/variants": VARIANTS,
        "/v2/catalog/products/p1/market-data": [
            {
                "variantId": "v9",
                "currencyCode": "EUR",
                "lowestAskAmount": "120",
                "highestBidAmount": "95.50",
            }
        ],
    }


class Server:
    def __init__(self) -> None:
        self.responses = _responses()
        self.failures: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.failures:
            return self.failures[path]
        return httpx.Response(200, json=self.responses[path])


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def store(tmp_path: Path) -> TokenStore:
    store = TokenStore(tmp_path / "data" / "token.json")
    store.save("inicial")
    return store


@pytest.fixture
def make(server: Server, store: TokenStore) -> Callable[..., StockXConnector]:
    def build(terms: bool = True) -> StockXConnector:
        transport = httpx.MockTransport(server)
        auth = StockXAuth("cliente", "secreto", "https://ejemplo.test/vuelta", store, transport)
        return StockXConnector(
            "clave",
            auth,
            terms_accepted=terms,
            transport=transport,
            clock=lambda: NOW,
            sleep=lambda _: None,
        )

    return build


def test_ask_and_bid_are_saved_and_never_as_sales(make, server, store) -> None:
    result = make().fetch(FetchScope(variants=(PANDA,)))
    assert not result.errors
    found = [obs for _, obs in result.rows]
    assert [(o.observation_type, o.price_minor) for o in found] == [
        (ObservationType.ASK, 12000),
        (ObservationType.BID, 9550),
    ]
    first = found[0]
    assert (first.variant_id, first.currency, first.condition) == (7, "EUR", Condition.NEW)
    assert first.observed_at == NOW and first.source_reference == "https://stockx.com/dunk-panda"
    api = [r for r in server.requests if r.url.host == "api.stockx.com"]
    assert all(r.method == "GET" for r in api)
    assert api[0].headers["authorization"] == "Bearer acceso"
    assert api[0].headers["x-api-key"] == "clave"
    assert api[-1].url.params["currencyCode"] == "EUR"
    assert store.load() == "renovado"


def test_nothing_is_requested_without_products(make, server) -> None:
    result = make().fetch(FetchScope())
    assert not result.rows and not server.requests


def test_only_the_exact_sku_counts(make, server) -> None:
    server.responses["/v2/catalog/search"]["products"].pop()
    result = make().fetch(FetchScope(variants=(PANDA,)))
    assert not result.rows
    assert result.errors[0].row_number == 7 and "no tiene ese SKU" in result.errors[0].reasons[0]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"currencyCode": "USD"}, "USD"),
        ({"lowestAskAmount": "12,5,1"}, "Importe"),
        ({"lowestAskAmount": None, "highestBidAmount": None}, "no tiene precios"),
    ],
)
def test_bad_prices_are_rejected(make, server, change: dict, reason: str) -> None:
    server.responses["/v2/catalog/products/p1/market-data"][0].update(change)
    result = make().fetch(FetchScope(variants=(PANDA,)))
    assert not result.rows and reason in result.errors[0].reasons[0]


def test_unexpected_format_is_reported(make, server) -> None:
    server.responses["/v2/catalog/products/p1/variants"] = {"otra": "cosa"}
    result = make().fetch(FetchScope(variants=(PANDA,)))
    assert "formato inesperado" in result.errors[0].reasons[0]


@pytest.mark.parametrize(
    ("size", "expected"),
    [("EU 42.5", "v9"), ("US 9 M", "v9"), ("US 9M", "v9"), ("US 11.5 W", "v10")],
)
def test_sizes_match_without_conversions(size: str, expected: str) -> None:
    assert match_variant(size, VARIANTS) == expected


def test_doubtful_sizes_are_rejected() -> None:
    mixed = [*VARIANTS, _variant("w9", ("us w", "US W 9"))]
    with pytest.raises(ValueError, match="ambigua"):
        match_variant("US 9", mixed)
    with pytest.raises(ValueError, match="no tiene la talla"):
        match_variant("UK 8", VARIANTS)
    letters = [_variant("m", ("us", "M")), _variant("l", ("us", "L"))]
    assert match_variant("M", letters) == "m"
    assert match_variant("ONE SIZE", [_variant("unica", ("", ""))]) == "unica"


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_access_is_a_permission_error(make, server, status: int) -> None:
    server.failures["/v2/catalog/search"] = httpx.Response(status)
    with pytest.raises(PermissionDeniedError):
        make().fetch(FetchScope(variants=(PANDA,)))


def test_expired_authorization_asks_to_connect_again(make, server) -> None:
    server.failures["/oauth/token"] = httpx.Response(403, json={"error": "invalid_grant"})
    with pytest.raises(PermissionDeniedError, match="Ajustes"):
        make().fetch(FetchScope(variants=(PANDA,)))


def test_rate_limit_and_server_errors(make, server) -> None:
    server.failures["/v2/catalog/search"] = httpx.Response(429, headers={"Retry-After": "90"})
    with pytest.raises(RateLimitError) as limited:
        make().fetch(FetchScope(variants=(PANDA,)))
    assert limited.value.retry_after == timedelta(seconds=90)
    server.failures["/v2/catalog/search"] = httpx.Response(500)
    with pytest.raises(ConnectorError, match="HTTP 500"):
        make().fetch(FetchScope(variants=(PANDA,)))


@pytest.mark.parametrize("every_turns", [1, 2, 4, 28])  # 28 cargas de 6 horas son una semana
@pytest.mark.parametrize("times", [1.5, 2, 4])
def test_many_skus_take_turns(every_turns: int, times: float) -> None:
    """Nadie se queda sin turno, tampoco si solo se enciende el equipo una vez al día."""
    skus = [f"SKU-{n:03}" for n in range(int(MAX_SKUS_PER_RUN * times))]
    seen: set[str] = set()
    for turn in range(0, 25 * every_turns, every_turns):
        chosen = take_turns(skus, MAX_SKUS_PER_RUN, NOW + turn * MIN_INTERVAL, MIN_INTERVAL)
        assert len(set(chosen)) == MAX_SKUS_PER_RUN
        seen.update(chosen)
    assert seen == set(skus)


def test_authorization_flow(make, server, store, tmp_path) -> None:
    empty = TokenStore(tmp_path / "vacio.json")
    auth = StockXAuth("cliente", "secreto", "https://e.test/v", empty, httpx.MockTransport(server))
    assert not auth.connected
    query = parse_qs(urlsplit(auth.authorize_url("estado")).query)
    assert query["state"] == ["estado"] and "offline_access" in query["scope"][0]
    auth.connect("codigo")
    assert empty.load() == "renovado"
    assert "secreto" not in auth.authorize_url("estado")


def test_token_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "token.json"
    TokenStore(path).save("uno")
    TokenStore(path).save("dos")
    assert TokenStore(path).load() == "dos"
    if os.name == "posix":  # en Windows mandan los permisos de la carpeta
        assert path.stat().st_mode & 0o077 == 0


def test_terms_must_be_accepted(make) -> None:
    assert make(terms=False).info.permission_verified is False
    assert make().info.permission_verified is True


def test_settings_need_every_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "stockx" not in build_connectors(Settings())
    monkeypatch.setenv("STOCKX_API_KEY", "clave-privada")
    with pytest.raises(ValidationError, match="STOCKX_CLIENT_ID") as error:
        Settings()
    assert "clave-privada" not in str(error.value)
    monkeypatch.setenv("STOCKX_CLIENT_ID", "a")
    monkeypatch.setenv("STOCKX_CLIENT_SECRET", "b")
    monkeypatch.setenv("STOCKX_REDIRECT_URI", "https://e.test/v")
    connector = build_connectors(Settings())["stockx"]
    assert not connector.info.permission_verified and not connector.availability().available
