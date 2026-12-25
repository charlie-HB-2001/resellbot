"""Conector de KicksDB con respuestas simuladas según su documentación."""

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
from app.infrastructure.connectors.kicksdb import MAX_SKUS_PER_RUN, SHOPS, KicksDbConnector
from app.infrastructure.connectors.registry import build_connectors

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
RATES = """<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<Cube time="2026-12-23"><Cube currency="USD" rate="1.25"/></Cube></Cube>"""
STOCKX, GOAT = SHOPS


def _shoe(size: str, number: int = 7, brand: str = "Nike") -> CatalogVariant:
    return CatalogVariant(number, brand, "Dunk Low", "DD1391-100", size)


class Server:
    def __init__(self) -> None:
        self.found = [{"id": "otro", "sku": "DD1391-101"}, {"id": 55, "sku": "DD1391 100"}]
        self.product = {
            "name": "Dunk Low 'Panda'",
            "slug": "dunk-low-panda-dd1391-100",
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
                    "available": True,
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
        self.failure: httpx.Response | None = None
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "www.ecb.europa.eu":
            return httpx.Response(200, text=RATES)
        if self.failure is not None:
            return self.failure
        found = request.url.path.endswith("/products")
        return httpx.Response(200, json={"data": self.found if found else self.product})


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def fetch(server: Server) -> Callable:
    def run(*variants: CatalogVariant, shop=STOCKX):
        connector = KicksDbConnector(
            "clave-privada",
            shop,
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
    assert (saved.source, saved.region) == ("StockX (KicksDB)", "US")
    assert (saved.observation_type, saved.condition) == (ObservationType.ASK, Condition.NEW)
    assert "200,00 USD" in saved.source_reference
    ecb, search, detail = server.requests
    assert "authorization" not in ecb.headers
    assert search.headers["authorization"] == "Bearer clave-privada"
    assert search.url.path == "/v3/stockx/products" and search.url.params["query"] == "DD1391-100"
    assert detail.url.path == "/v3/stockx/products/55"
    assert dict(detail.url.params) == {
        "display[variants]": "true",
        "market": "US",
        "currency": "USD",
    }


def test_goat_price_does_not_assume_a_new_pair(fetch) -> None:
    ((_, saved),) = fetch(_shoe("EU 42.5"), shop=GOAT).rows
    assert (saved.source, saved.condition) == ("GOAT (KicksDB)", Condition.UNKNOWN)


@pytest.mark.parametrize(
    ("slug", "size", "found"),
    [
        ("dunk-low", "US 9 M", True),
        ("dunk-low", "US 9 W", False),  # es la 7,5 de hombre
        ("wmns-dunk-low", "US 9 W", True),
        ("wmns-dunk-low", "US 9 M", False),
        ("dunk-low-gs", "US 9 M", False),
    ],
)
def test_goat_size_follows_the_gender_in_the_name(fetch, server, slug, size, found) -> None:
    server.product["slug"] = slug
    assert bool(fetch(_shoe(size), shop=GOAT).rows) is found
    # Sin tabla de la marca también se exige la letra que toca.
    assert bool(fetch(_shoe(size, brand="Asics"), shop=GOAT).rows) is found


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


def test_free_plan_is_never_exceeded(fetch, server) -> None:
    variants = [CatalogVariant(n, "Nike", "X", f"SKU-{n}", "US 9 M") for n in range(20)]
    server.found = [{"id": n, "sku": f"SKU-{n}"} for n in range(20)]
    result = fetch(*variants)
    asked = len(server.requests) - 1  # menos la del BCE
    assert asked == MAX_SKUS_PER_RUN * 2
    assert asked * len(SHOPS) * 31 <= 1000
    assert len(result.rows) == MAX_SKUS_PER_RUN and "próxima carga" in _reasons(result)


def test_used_up_quota_waits_for_the_next_month(fetch, server) -> None:
    server.failure = httpx.Response(401, headers={"X-Quota-Current": "1000"})
    with pytest.raises(RateLimitError) as limited:
        fetch(_shoe("US 9 M"))
    assert NOW + limited.value.retry_after == datetime(2027, 1, 1, 1, tzinfo=UTC)
    server.failure = httpx.Response(401, headers={"X-Quota-Current": "12"})
    with pytest.raises(PermissionDeniedError, match="KICKSDB_API_KEY") as rejected:
        fetch(_shoe("US 9 M"))
    assert "clave-privada" not in str(rejected.value)
    server.failure = httpx.Response(500)
    with pytest.raises(ConnectorError, match="HTTP 500"):
        fetch(_shoe("US 9 M"))


def test_needs_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not any(c.info.is_backup for c in build_connectors(Settings()).values())
    monkeypatch.setenv("KICKSDB_API_KEY", "clave-privada")
    backups = [c.info for c in build_connectors(Settings()).values() if c.info.is_backup]
    assert [i.source_name for i in backups] == ["StockX (KicksDB)", "GOAT (KicksDB)"]
    assert all(i.min_interval == timedelta(hours=24) for i in backups)
    assert "clave-privada" not in repr(Settings())
