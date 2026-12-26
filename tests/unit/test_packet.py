"""Conector de Packet con respuestas simuladas según su documentación."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.config import Settings
from app.domain.models import Condition, ObservationType
from app.infrastructure.connectors.base import (
    CatalogVariant,
    ConnectorError,
    FetchScope,
    PermissionDeniedError,
    RateLimitError,
)
from app.infrastructure.connectors.packet import MAX_SKUS_PER_RUN, PacketConnector
from app.infrastructure.connectors.registry import build_connectors

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
RATES = """<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<Cube time="2026-12-23"><Cube currency="USD" rate="1.25"/></Cube></Cube>"""


def _shoe(size: str, number: int = 7, brand: str = "Nike") -> CatalogVariant:
    return CatalogVariant(number, brand, "Dunk Low", "DD1391-100", size)


class Server:
    def __init__(self) -> None:
        self.product = {
            "id": "55",
            "sku": "DD1391 100",
            "variants": [
                {
                    "id": "v9",
                    "size": "9",
                    "size_type": "us m",
                    "sizes": [
                        {"size": "US M 9", "type": "us m"},
                        {"size": "US W 10.5", "type": "us w"},
                        {"size": "EU 42.5", "type": "eu"},
                    ],
                    "lowest_ask": 200,
                    "currency": "USD",
                    "hidden": False,
                    "updated_at": "2026-12-24T06:00:00Z",
                },
                {
                    "id": "v10",
                    "size": "10",
                    "size_type": "us m",
                    "lowest_ask": 0,
                    "currency": "USD",
                },
            ],
        }
        self.found = [{"id": "otro", "sku": "DD1391-101"}, self.product]
        self.failure: httpx.Response | None = None
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "www.ecb.europa.eu":
            return httpx.Response(200, text=RATES)
        if self.failure is not None:
            return self.failure
        return httpx.Response(200, json={"data": self.found})


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def fetch(server: Server) -> Callable:
    def run(*variants: CatalogVariant):
        connector = PacketConnector(
            "clave-privada",
            terms_accepted=True,
            transport=httpx.MockTransport(server),
            clock=lambda: NOW,
            sleep=lambda _: None,
        )
        return connector.fetch(FetchScope(variants=variants))

    return run


def _reasons(result) -> str:
    return " | ".join(e.reasons[0] for e in result.errors)


@pytest.mark.parametrize("size", ["US 9 M", "US 10.5 W", "EU 42.5"])
def test_stockx_price_is_converted_to_euros(fetch, server, size: str) -> None:
    result = fetch(_shoe(size))
    assert not result.errors
    ((number, saved),) = result.rows
    assert (number, saved.price_minor, saved.currency) == (7, 16000, "EUR")  # 200 / 1,25
    assert (saved.source, saved.region) == ("StockX (Packet)", "US")
    assert (saved.observation_type, saved.condition) == (ObservationType.ASK, Condition.NEW)
    assert "200,00 USD" in saved.source_reference
    ecb, search = server.requests
    assert "authorization" not in ecb.headers
    assert search.headers["authorization"] == "Bearer clave-privada"
    assert (search.url.host, search.url.path) == ("api.pckt.sh", "/v1/kdb/stockx/products")
    assert dict(search.url.params) == {
        "query": "DD1391-100",
        "market": "US",
        "display[variants]": "true",
    }


def test_doubtful_prices_are_rejected(fetch, server) -> None:
    offer = server.product["variants"][0]
    assert "no tiene precio" in _reasons(fetch(_shoe("US 10 M")))
    offer["currency"] = "GBP"
    assert "responde en GBP" in _reasons(fetch(_shoe("US 9 M")))
    offer.update(currency="USD", updated_at="2026-12-10T00:00:00Z")
    assert "7 días" in _reasons(fetch(_shoe("US 9 M")))
    del offer["currency"]
    assert "formato inesperado" in _reasons(fetch(_shoe("US 9 M")))
    server.found = [{"id": 1, "sku": "DD1391-101"}]
    assert "no tiene ese SKU" in _reasons(fetch(_shoe("US 9 M")))


def test_each_run_spends_one_request_per_sku_and_takes_turns(fetch, server) -> None:
    variants = [CatalogVariant(n, "Nike", "X", f"SKU-{n}", "US 9 M") for n in range(20)]
    server.found = [server.product | {"sku": f"SKU-{n}"} for n in range(20)]
    result = fetch(*variants)
    assert len(server.requests) - 1 == MAX_SKUS_PER_RUN  # menos la del BCE
    assert len(result.rows) == MAX_SKUS_PER_RUN and "próxima carga" in _reasons(result)


def test_failures_say_what_to_check(fetch, server) -> None:
    server.failure = httpx.Response(402)
    with pytest.raises(RateLimitError, match="créditos"):
        fetch(_shoe("US 9 M"))
    server.failure = httpx.Response(401)
    with pytest.raises(PermissionDeniedError, match="PACKET_API_KEY") as rejected:
        fetch(_shoe("US 9 M"))
    assert "clave-privada" not in str(rejected.value)
    server.failure = httpx.Response(500)
    with pytest.raises(ConnectorError, match="HTTP 500"):
        fetch(_shoe("US 9 M"))


def test_rate_limit_is_short_and_keeps_what_was_paid(fetch, server) -> None:
    server.failure = httpx.Response(429)
    with pytest.raises(RateLimitError) as limited:
        fetch(_shoe("US 9 M"))
    assert limited.value.retry_after == timedelta(minutes=1)
    server.failure = httpx.Response(429, headers={"Retry-After": "5"})
    with pytest.raises(RateLimitError) as limited:
        fetch(_shoe("US 9 M"))
    assert limited.value.retry_after == timedelta(seconds=5)

    server.failure = None
    respond = server.__class__.__call__

    class OnlyOne(Server):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if len(self.requests) == 2:  # la del BCE y la primera zapatilla
                self.failure = httpx.Response(429)
            return respond(self, request)

    connector = PacketConnector(
        "clave-privada",
        terms_accepted=True,
        transport=httpx.MockTransport(OnlyOne()),
        clock=lambda: NOW,
        sleep=lambda _: None,
    )
    second = CatalogVariant(8, "Nike", "X", "ZZ-1", "US 9 M")
    result = connector.fetch(FetchScope(variants=(_shoe("US 9 M"), second)))
    assert [number for number, _ in result.rows] == [7]
    assert "HTTP 429" in _reasons(result)


LIVE_ID = "019df833-309d-74dd-84bb-5977832db5a0"


def _live_product(sku: str = "DD1391-100") -> dict:
    return {
        "id": LIVE_ID,
        "traits": [{"name": "Style", "value": sku}, {"name": "Colorway", "value": "White"}],
        "variants": [
            {
                "id": "v9",
                "hidden": False,
                "sizeChart": {
                    "baseType": "us m",
                    "baseSize": "9",
                    "displayOptions": [
                        {"size": "US M 9", "type": "us m"},
                        {"size": "EU 42.5", "type": "eu"},
                    ],
                },
                "market": {"state": {"lowestAsk": {"amount": 250}, "highestBid": None}},
            },
            {
                "id": "v10",
                "sizeChart": {"baseType": "us m", "baseSize": "10", "displayOptions": None},
                "market": {"state": {"lowestAsk": None}},
            },
        ],
    }


class LiveServer(Server):
    def __init__(self) -> None:
        super().__init__()
        self.live = _live_product()
        self.nodes = [_live_product("DD1391-101") | {"id": "otro"}, _live_product()]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/stockx/search":
            self.requests.append(request)
            edges = [{"node": node} for node in self.nodes]
            return httpx.Response(200, json={"data": {"browse": {"results": {"edges": edges}}}})
        if request.url.path == "/v1/stockx/product":
            self.requests.append(request)
            return httpx.Response(200, json={"data": {"product": self.live}})
        return super().__call__(request)


def test_live_price_searches_once_and_then_goes_straight() -> None:
    server = LiveServer()
    connector = PacketConnector(
        "clave-privada",
        terms_accepted=True,
        transport=httpx.MockTransport(server),
        clock=lambda: NOW,
        sleep=lambda _: None,
    )

    def ask(size: str = "EU 42.5", references: dict | None = None):
        server.requests.clear()
        scope = FetchScope(variants=(_shoe(size),), live=True, references=references or {})
        result = connector.fetch(scope)
        return result, [r.url.path.rsplit("/", 1)[1] for r in server.requests[1:]]

    first, paths = ask()
    ((_, saved),) = first.rows
    assert (saved.price_minor, saved.observation_type) == (20000, ObservationType.ASK)  # 250 / 1,25
    assert "en directo · 250,00 USD" in saved.source_reference
    assert paths == ["search", "product"] and first.references == {"DD1391-100": LIVE_ID}
    assert dict(server.requests[-1].url.params) == {
        "id": LIVE_ID,
        "country_code": "US",
        "currency_code": "USD",
    }
    _, paths = ask(references=first.references)
    assert paths == ["product"]
    assert (connector.paid_live_queries, connector.paid_queries) == (3, 0)
    assert "no tiene precio" in _reasons(ask("US 10 M")[0])
    # Si el identificador guardado ya es de otro producto, se olvida y no se guarda su precio.
    server.live = _live_product("DD1391-101")
    changed, _ = ask(references=first.references)
    assert not changed.rows and changed.references == {"DD1391-100": None}
    server.nodes = []
    assert "no encuentra" in _reasons(ask()[0])


def test_needs_a_key_and_accepted_terms(monkeypatch: pytest.MonkeyPatch) -> None:
    def backups():
        return [c.info for c in build_connectors(Settings()).values() if c.info.is_backup]

    assert backups() == []
    monkeypatch.setenv("PACKET_API_KEY", "clave-privada")
    (info,) = backups()
    assert info.source_name == "StockX (Packet)" and not info.permission_verified
    assert "PACKET_TERMS_ACCEPTED" in info.permission_note
    monkeypatch.setenv("PACKET_TERMS_ACCEPTED", "true")
    assert backups()[0].permission_verified
    assert "clave-privada" not in repr(Settings())
