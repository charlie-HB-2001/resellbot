from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.version import VERSION


def test_health_endpoint() -> None:
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": VERSION,
        "simulation_mode": True,
    }
