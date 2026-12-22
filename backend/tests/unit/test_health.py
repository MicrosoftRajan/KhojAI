from __future__ import annotations

from fastapi.testclient import TestClient


def test_liveness(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_readiness_reports_unavailable_without_leaking_details(client: TestClient) -> None:
    r = client.get("/api/v1/health/ready")
    assert r.status_code == 503
    body = r.json()
    assert body == {
        "status": "not_ready",
        "components": {"database": "unavailable", "qdrant": "unavailable"},
    }
    # No hosts, ports, exception names or driver messages in the response.
    assert "127.0.0.1" not in r.text
    assert "Error" not in r.text
