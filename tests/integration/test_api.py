"""Recorrido de la API de principio a fin sobre una base temporal."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import get_settings
from app.main import create_app


@pytest.fixture
def client(engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def _post(client: TestClient, path: str, body: dict | None = None, status: int = 201) -> dict:
    response = client.post(path, json=body)
    assert response.status_code == status, response.text
    return response.json()


def test_full_flow(client: TestClient) -> None:
    assert _post(client, "/connectors/demo/run", status=200)["status"] == "ok"
    (product,) = client.get("/products", params={"search": "DEMO-001"}).json()
    variant_id = product["variants"][0]["id"]
    result = _post(
        client,
        "/opportunities/calculate",
        {
            "variant_id": variant_id,
            "purchase_price_minor": 12000,
            "fee_basis_points": 1000,
            "outbound_shipping_minor": 700,
        },
    )
    assert result["alert"] == "disabled"
    opportunity = result["opportunity"]
    assert opportunity["uses_demo_data"] and opportunity["calculation_version"] == "v1"
    listed = client.get("/opportunities", params={"min_score": 1}).json()
    assert [o["id"] for o in listed] == [opportunity["id"]]
    assert client.get("/opportunities", params={"min_score": 101}).status_code == 422

    purchase = _post(
        client,
        "/purchases",
        {
            "variant_id": variant_id,
            "quantity": 1,
            "unit_purchase_price_minor": 12000,
            "opportunity_id": opportunity["id"],
        },
    )
    assert purchase["is_simulated"] is True and purchase["status"] == "planned"
    path = f"/purchases/{purchase['id']}"
    assert client.patch(path, json={"status": "received"}).status_code == 200
    (lot,) = client.get("/inventory").json()
    sale = _post(
        client,
        "/sales",
        {"inventory_lot_id": lot["id"], "quantity": 1, "gross_sale_minor": 18000},
    )
    assert sale["realized_profit_minor"] is None
    changes = {
        "status": "completed",
        "sold_at": "2026-12-01T10:00:00+01:00",
        "settled_at": "2026-12-02T10:00:00Z",
    }
    updated = client.patch(f"/sales/{sale['id']}", json=changes).json()
    assert updated["realized_profit_minor"] == 6000
    assert updated["sold_at"] == "2026-12-01T09:00:00Z"
    summary = client.get("/inventory/summary").json()
    assert summary["simulation_mode"] is True
    assert summary["totals"][0]["realized_profit_minor"] == 6000


def test_drops(client: TestClient) -> None:
    product = _post(client, "/products", {"brand": "Marca", "name": "Modelo"})
    source = _post(client, "/sources", {"name": "Web", "source_type": "official"})
    ids = {"product_id": product["id"], "source_id": source["id"]}
    drop = _post(client, "/drops", ids)
    assert drop["release_status"] == "rumor" and drop["is_confirmed"] is False
    response = client.patch(f"/drops/{drop['id']}", json={"release_status": "confirmed"})
    assert response.json()["is_confirmed"] is True
    assert len(client.get("/drops", params={"confirmed_only": True}).json()) == 1
    naive = {**ids, "release_at": "2027-01-01T10:00:00"}
    assert client.post("/drops", json=naive).status_code == 422


def test_errors(client: TestClient) -> None:
    assert client.get("/products/99").status_code == 404
    assert client.post("/connectors/nada/run").status_code == 404
    body = {"brand": "Marca", "name": "Modelo"}
    _post(client, "/products", body)
    conflict = client.post("/products", json=body)
    assert conflict.status_code == 409 and "Ya existe" in conflict.json()["detail"]
    assert client.post("/products", json={**body, "nombre": "x"}).status_code == 422
    bad = {"variant_id": 1, "quantity": 1, "unit_purchase_price_minor": 10.5}
    assert client.post("/purchases", json=bad).status_code == 422
    # Sin comisión ni envío no se calcula: no se inventan.
    partial = {"variant_id": 1, "purchase_price_minor": 100}
    assert client.post("/opportunities/calculate", json=partial).status_code == 422


def test_there_is_no_way_to_buy_automatically(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if any(w in p for w in ("checkout", "buy", "order"))]
