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
            "inbound_shipping_minor": 0,
            "fee_basis_points": 1000,
            "outbound_shipping_minor": 700,
        },
    )
    assert result["alert"] == "disabled"
    opportunity = result["opportunity"]
    assert opportunity["uses_demo_data"] and opportunity["calculation_version"] == "v2"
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


def test_unknown_costs_are_reported_not_assumed(client: TestClient) -> None:
    _post(client, "/connectors/demo/run", status=200)
    (product,) = client.get("/products", params={"search": "DEMO-001"}).json()
    body = {"variant_id": product["variants"][0]["id"], "purchase_price_minor": 12000}
    result = _post(client, "/opportunities/calculate", body)["opportunity"]
    assert result["recommendation"] == "insufficient_data"
    assert result["estimated_profit_minor"] is None and result["score"] is None
    assert "envío de entrada, comisión de venta, envío" in result["analysis"]["reasons"][0]


def test_fees_observations_and_backtest(client: TestClient) -> None:
    fee = _post(
        client, "/fees", {"marketplace": "Mercado", "region": "es", "fee_basis_points": 900}
    )
    assert fee["region"] == "ES" and fee["verified_at"] is None
    assert client.get("/fees").json() == [fee]
    product = _post(client, "/products", {"brand": "Marca", "name": "Modelo"})
    variant = _post(client, f"/products/{product['id']}/variants", {"size": "EU 42"})
    observation = {
        "variant_id": variant["id"],
        "source": "Anotado por mí",
        "price_minor": 18000,
        "observation_type": "completed_sale",
        "condition": "new",
        "region": "es",
    }
    for day in range(1, 6):
        observed_at = f"2026-10-0{day}T10:00:00Z"
        saved = _post(client, "/observations", observation | {"observed_at": observed_at})
    assert saved["region"] == "ES" and saved["recorded_at"] and not saved["is_verified"]
    future = observation | {"observed_at": "2099-01-01T10:00:00Z"}
    assert client.post("/observations", json=future).status_code == 422
    _post(client, "/observations", observation | {"observed_at": "2026-10-20T10:00:00Z"})

    body = {
        "variant_id": variant["id"],
        "purchase_price_minor": 10000,
        "inbound_shipping_minor": 0,
        "outbound_shipping_minor": 500,
        "fee_schedule_id": fee["id"],
        "start": "2026-10-10T00:00:00Z",
        "end": "2026-10-10T00:00:00Z",
    }
    result = _post(client, "/opportunities/backtest", body, status=200)
    assert "no demuestra" in result["warning"] and result["metrics"]["small_sample"]
    assert result["decisions"][0]["actual_price_minor"] == 18000
    assert client.get("/opportunities", params={"include_closed": True}).json() == []


def test_there_is_no_way_to_buy_automatically(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert not [p for p in paths if any(w in p for w in ("checkout", "buy", "order"))]


def test_capital_limits_corrections_and_history(
    engine: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("CAPITAL__TOTAL_BUDGET_MINOR", "20000")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        product = _post(client, "/products", {"brand": "Marca", "name": "Modelo"})
        variant = _post(client, f"/products/{product['id']}/variants", {"size": "EU 42"})
        body = {
            "variant_id": variant["id"],
            "quantity": 1,
            "unit_purchase_price_minor": 20001,
            "status": "ordered",
            "idempotency_key": "una-accion",
        }
        refused = client.post("/purchases", json=body)
        assert refused.status_code == 409 and "capital disponible" in refused.json()["detail"]
        body["ignore_limits"] = True
        purchase = _post(client, "/purchases", body)
        assert purchase["limit_warnings"]
        assert _post(client, "/purchases", body)["id"] == purchase["id"]
        capital = client.get("/capital").json()
        assert capital["available_minor"] == -1 and capital["integrity_error"]
        path = f"/purchases/{purchase['id']}"
        fix = {"reason": "Precio mal copiado", "unit_purchase_price_minor": 15000}
        assert _post(client, f"{path}/corrections", fix, status=200)["quantity"] == 1
        latest = client.get(f"{path}/history").json()[0]
        assert latest["changes"] == {"unit_purchase_price_minor": [20001, 15000]}
        assert client.get("/capital").json()["available_minor"] == 5000


def test_system_and_tasks(client: TestClient) -> None:
    system = client.get("/system").json()
    assert system["scheduler_running"] is False and system["simulation_mode"] is True
    assert "recalculate" in {t["key"] for t in system["tasks"]}
    run = _post(client, "/system/tasks/recalculate/run", status=200)
    assert run["status"] == "ok"
    assert client.put("/system/paused", json={"paused": True}).json() == {"paused": True}
    assert _post(client, "/system/tasks/recalculate/run", status=200)["status"] == "skipped"
    assert client.put("/system/tasks/nada/paused", json={"paused": True}).status_code == 404
