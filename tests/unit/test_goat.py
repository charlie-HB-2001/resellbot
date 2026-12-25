"""Conector de GOAT con respuestas simuladas según el OpenAPI 1.3.11 de alias."""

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
from app.infrastructure.connectors.goat import (
    MAX_VARIANTS_PER_RUN,
    PAUSE_SECONDS,
    SALES_PER_VARIANT,
    GoatConnector,
    us_size,
)
from app.infrastructure.connectors.registry import build_connectors

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
GRAPE = CatalogVariant(7, "Jordan", "Jordan 5 Grape", "HQ7978-100", "US 7.5 M")
SALES = "/api/v1/pricing_insights/recent_sales"
CATALOG = "/api/v1/catalog"
ECB = "/stats/eurofxref/eurofxref-hist-90d.xml"
RATES = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<gesmes:subject>Reference rates</gesmes:subject>
<Cube>
<Cube time="2026-12-23"><Cube currency="USD" rate="1.25"/><Cube currency="JPY" rate="160"/></Cube>
<Cube time="2026-12-18"><Cube currency="USD" rate="1.20"/></Cube>
<Cube time="2026-10-01"><Cube currency="USD" rate="1.10"/></Cube>
</Cube></gesmes:Envelope>"""


def _item(**changes: object) -> dict:
    return {
        "catalog_id": "air-jordan-5-retro-grape-2025-hq7978-100",
        "sku": "HQ7978 100",
        "gender": "men",
        "size_unit": "SIZE_UNIT_US",
        "allowed_sizes": [
            {"display_name": "7", "value": 7, "us_size_equivalent": 7},
            {"display_name": "7.5", "value": 7.5, "us_size_equivalent": 7.5},
        ],
        **changes,
    }


def _sale(when: str, cents: str) -> dict:
    return {"purchased_at": when, "price_cents": cents, "size": 7.5, "consigned": False}


class Server:
    def __init__(self) -> None:
        self.items = [_item(sku="HQ7978 101", catalog_id="otro"), _item()]
        self.sales = [
            _sale("2026-12-24T09:30:00Z", "20000"),
            _sale("2026-12-21T09:30:00.123456789Z", "18000"),
        ]
        self.failures: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.failures:
            return self.failures[path]
        if path == ECB:
            return httpx.Response(200, text=RATES)
        if path == CATALOG:
            return httpx.Response(200, json={"catalog_items": self.items, "has_more": False})
        assert path == SALES
        return httpx.Response(200, json={"recent_sales": self.sales} if self.sales else {})


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def make(server: Server) -> Callable[..., GoatConnector]:
    def build(terms: bool = True, sleep=lambda _: None) -> GoatConnector:
        return GoatConnector(
            "token-privado",
            terms_accepted=terms,
            transport=httpx.MockTransport(server),
            clock=lambda: NOW,
            sleep=sleep,
        )

    return build


def test_sales_are_converted_with_the_rate_before_each_one(make, server) -> None:
    result = make().fetch(FetchScope(variants=(GRAPE,)))
    assert not result.errors
    first, second = (obs for _, obs in result.rows)
    assert (first.price_minor, first.currency) == (16000, "EUR")  # 200 / 1,25
    assert second.price_minor == 15000  # 180 / 1,20: el lunes 21 vale el cambio del viernes
    assert first.observed_at == datetime(2026, 12, 24, 9, 30, tzinfo=UTC)
    assert first.observation_type is ObservationType.COMPLETED_SALE
    assert (first.condition, first.variant_id, first.region) == (Condition.NEW, 7, None)
    assert "200,00 USD" in first.source_reference
    assert "1,2500 USD, BCE 23/12/2026" in first.source_reference


def test_requests_follow_the_documentation(make, server) -> None:
    pauses = []
    make(sleep=pauses.append).fetch(FetchScope(variants=(GRAPE,)))
    ecb, catalog, sales = server.requests
    assert ecb.url.host == "www.ecb.europa.eu" and "authorization" not in ecb.headers
    assert catalog.url.host == sales.url.host == "api.alias.org"
    assert catalog.headers["authorization"] == "Bearer token-privado"
    assert catalog.url.params["query"] == "HQ7978 100"
    assert dict(sales.url.params) == {
        "catalog_id": "air-jordan-5-retro-grape-2025-hq7978-100",
        "size": "7.5",
        "product_condition": "PRODUCT_CONDITION_NEW",
        "packaging_condition": "PACKAGING_CONDITION_GOOD_CONDITION",
        "limit": str(SALES_PER_VARIANT),
    }
    assert {r.method for r in server.requests} == {"GET"}
    assert pauses == [PAUSE_SECONDS] * 2


def test_nothing_is_requested_without_products(make, server) -> None:
    assert not make().fetch(FetchScope()).rows and not server.requests


def test_one_search_per_sku(make, server) -> None:
    other = CatalogVariant(8, "Jordan", "Jordan 5 Grape", "HQ7978-100", "US 7 M")
    make().fetch(FetchScope(variants=(GRAPE, other)))
    assert [r.url.path for r in server.requests] == [ECB, CATALOG, SALES, SALES]


def test_only_the_exact_sku_counts(make, server) -> None:
    server.items.pop()
    result = make().fetch(FetchScope(variants=(GRAPE,)))
    assert not result.rows and "no tiene ese SKU" in result.errors[0].reasons[0]
    server.items = [_item(), _item(catalog_id="repetido")]
    result = make().fetch(FetchScope(variants=(GRAPE,)))
    assert "varios productos" in result.errors[0].reasons[0]


def test_bad_sales_do_not_affect_the_others(make, server) -> None:
    server.sales = [
        _sale("2026-12-25T09:30:00Z", "20000"),
        _sale("2026-12-24T09:30:00", "20000"),
        _sale("2026-12-24T09:30:00Z", "0"),
        {"price_cents": "100"},
        _sale("2026-10-06T00:00:00Z", "11000"),
        _sale("2026-09-01T00:00:00Z", "11000"),  # demasiado antigua: no se analiza
    ]
    result = make().fetch(FetchScope(variants=(GRAPE,)))
    assert [o.price_minor for _, o in result.rows] == [10000]
    reasons = " | ".join(e.reasons[0] for e in result.errors)
    assert len(result.errors) == 4
    for text in ("futura", "zona horaria", "no positivo", "formato inesperado"):
        assert text in reasons


def test_no_sales_is_not_an_error(make, server) -> None:
    server.sales = []
    result = make().fetch(FetchScope(variants=(GRAPE,)))
    assert not result.rows and not result.errors


@pytest.mark.parametrize(
    ("size", "changes", "expected"),
    [
        ("US 7.5", {}, "7.5"),
        ("US 7 M", {}, "7"),
        ("US 7 W", {"gender": "women"}, "7"),
        ("US 7Y", {"gender": "youth"}, "7"),
        (
            "EU 40",
            {
                "size_unit": "SIZE_UNIT_EU",
                "allowed_sizes": [{"display_name": "40", "value": 40.0, "us_size_equivalent": 7}],
            },
            "7",
        ),
        (
            "M",
            {"allowed_sizes": [{"display_name": "M", "value": 3, "us_size_equivalent": 3}]},
            "3",
        ),
        (
            "ONE SIZE",
            {
                "size_unit": "SIZE_UNIT_NO_SIZE",
                "allowed_sizes": [{"display_name": "OS", "value": 0, "us_size_equivalent": 0}],
            },
            "0",
        ),
    ],
)
def test_sizes_use_only_what_alias_publishes(size: str, changes: dict, expected: str) -> None:
    assert us_size(size, _item(**changes)) == expected


@pytest.mark.parametrize(
    ("size", "changes", "reason"),
    [
        ("EU 40.5", {}, "usa tallas US"),
        ("US 7 W", {}, "no encaja"),
        ("US 7", {"gender": "women"}, "US 7 W"),
        ("US 12", {}, "no tiene la talla"),
        ("XL", {}, "no tiene la talla"),
        ("ONE SIZE", {}, "por tallas"),
    ],
)
def test_doubtful_sizes_are_rejected(size: str, changes: dict, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        us_size(size, _item(**changes))


def test_eu_sizes_use_the_chart_of_the_brand(make, server) -> None:
    assert us_size("EU 40.5", _item(), "Nike") == "7.5"
    women = _item(gender="women")
    assert us_size("EU 38.5", women, "Nike") == "7.5"  # la misma EU que US 6 de hombre
    with pytest.raises(ValueError, match="usa tallas US"):
        us_size("EU 40.5", _item(gender="youth"), "Nike")
    eu = CatalogVariant(9, "Jordan", "Jordan 5 Grape", "HQ7978-100", "EU 40.5")
    result = make().fetch(FetchScope(variants=(eu,)))
    assert server.requests[-1].url.params["size"] == "7.5"
    assert {o.size for _, o in result.rows} == {"EU 40.5"}


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_token_is_a_permission_error(make, server, status: int) -> None:
    server.failures[CATALOG] = httpx.Response(status)
    with pytest.raises(PermissionDeniedError, match="GOAT_API_TOKEN") as error:
        make().fetch(FetchScope(variants=(GRAPE,)))
    assert "token-privado" not in str(error.value)


def test_rate_limit_and_server_errors(make, server) -> None:
    server.failures[SALES] = httpx.Response(429, headers={"Retry-After": "90"})
    with pytest.raises(RateLimitError) as limited:
        make().fetch(FetchScope(variants=(GRAPE,)))
    assert limited.value.retry_after == timedelta(seconds=90)
    server.failures[SALES] = httpx.Response(503)
    with pytest.raises(ConnectorError, match="HTTP 503"):
        make().fetch(FetchScope(variants=(GRAPE,)))


@pytest.mark.parametrize(
    "body", ["no es xml", RATES.replace("USD", "SEK"), RATES.replace("1.25", "0")]
)
def test_without_a_verifiable_rate_nothing_is_saved(make, server, body: str) -> None:
    server.failures[ECB] = httpx.Response(200, text=body)
    with pytest.raises(ConnectorError, match="Banco Central Europeo"):
        make().fetch(FetchScope(variants=(GRAPE,)))
    assert len(server.requests) == 1


def test_many_variants_wait_for_their_turn(make, server) -> None:
    variants = tuple(
        CatalogVariant(n, "Jordan", "Jordan 5 Grape", "HQ7978-100", "US 7.5 M")
        for n in range(MAX_VARIANTS_PER_RUN + 3)
    )
    result = make().fetch(FetchScope(variants=variants))
    assert len(result.rows) == MAX_VARIANTS_PER_RUN * 2
    assert len(result.errors) == 3 and "próxima carga" in result.errors[0].reasons[0]


def test_needs_a_token_and_the_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "goat" not in build_connectors(Settings())
    monkeypatch.setenv("GOAT_API_TOKEN", "token-privado")
    assert not build_connectors(Settings())["goat"].info.permission_verified
    assert "token-privado" not in repr(Settings())
    monkeypatch.setenv("GOAT_TERMS_ACCEPTED", "true")
    assert build_connectors(Settings())["goat"].info.permission_verified
