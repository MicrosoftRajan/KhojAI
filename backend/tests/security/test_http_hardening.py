"""Security tests for HTTP-layer controls implemented in Phase 1."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.unit.test_config import READ_TOKEN


def _assert_error_shape(body: dict[str, object], code: str) -> None:
    err = body["error"]
    assert isinstance(err, dict)
    assert err["code"] == code
    assert isinstance(err["request_id"], str) and len(err["request_id"]) == 32


# --- Security headers -------------------------------------------------------------


def test_security_headers_present(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    h = r.headers
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "no-referrer"
    assert h["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert h["cache-control"] == "no-store"
    assert "strict-transport-security" not in h  # only in staging/prod


def test_hsts_enabled_when_production_like(app_factory: Callable[..., FastAPI]) -> None:
    from pathlib import Path

    app = app_factory(
        env="staging",
        pdf_probe_mode="isolated",
        trusted_hosts=["testserver"],
        db_ssl_mode="verify-full",
        db_ssl_root_cert=Path("/nonexistent/ca.crt"),
        db_password="pw",
        qdrant_api_key=READ_TOKEN,
        qdrant_allow_insecure_transport=True,
        cors_allowed_origins=["https://app.example.com"],
        jwt_signing_keys='{"k1": "' + "a" * 43 + '"}',
        identifier_hash_key="i" * 40,
        anthropic_api_key="k",
        llm_real_documents_approved=True,
        ask_min_similarity=0.8,
    )
    # Lifespan is not started (would try to load the CA file); liveness needs no deps.
    r = TestClient(app).get("/api/v1/health")
    assert r.headers["strict-transport-security"].startswith("max-age=")


# --- Request id ---------------------------------------------------------------------


def test_request_id_is_server_generated(client: TestClient) -> None:
    r = client.get("/api/v1/health", headers={"X-Request-ID": "attacker\nforged"})
    rid = r.headers["x-request-id"]
    assert rid != "attacker\nforged"
    assert len(rid) == 32 and all(c in "0123456789abcdef" for c in rid)


# --- Body size limits ------------------------------------------------------------------


def test_body_over_limit_rejected_via_content_length(client: TestClient) -> None:
    r = client.post("/_test/echo-size", content=b"x" * 2048)
    assert r.status_code == 413
    _assert_error_shape(r.json(), "payload_too_large")


def test_chunked_body_over_limit_rejected(client: TestClient) -> None:
    def gen() -> Iterator[bytes]:
        for _ in range(8):
            yield b"x" * 512  # no Content-Length: chunked transfer

    r = client.post("/_test/echo-size", content=gen())
    assert r.status_code == 413


def test_body_under_limit_accepted(client: TestClient) -> None:
    r = client.post("/_test/echo-size", content=b"x" * 100)
    assert r.status_code == 200
    assert r.json() == {"size": 100}


def test_invalid_content_length_rejected(client: TestClient) -> None:
    r = client.post("/_test/echo-size", content=b"x", headers={"Content-Length": "abc"})
    assert r.status_code == 400


# --- Host header / CORS ------------------------------------------------------------------


def test_untrusted_host_rejected(client: TestClient) -> None:
    r = client.get("/api/v1/health", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_cors_disallowed_origin_gets_no_allow_header(
    app_factory: Callable[..., FastAPI],
) -> None:
    app = app_factory(cors_allowed_origins=["https://app.example.com"])
    with TestClient(app) as c:
        ok = c.get("/api/v1/health", headers={"Origin": "https://app.example.com"})
        bad = c.get("/api/v1/health", headers={"Origin": "https://evil.example.com"})
    assert ok.headers.get("access-control-allow-origin") == "https://app.example.com"
    assert "access-control-allow-origin" not in bad.headers


def test_no_cors_headers_when_no_origins_configured(client: TestClient) -> None:
    r = client.get("/api/v1/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in r.headers


# --- Safe error handling ------------------------------------------------------------------


def test_unhandled_exception_returns_generic_500(client: TestClient) -> None:
    r = client.get("/_test/boom")
    assert r.status_code == 500
    _assert_error_shape(r.json(), "internal_error")
    assert "secret internal detail" not in r.text
    assert "postgresql" not in r.text
    assert "Traceback" not in r.text


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    payload = {"name": "ok", "is_admin": "<script>INJECTED</script>"}
    r = client.post("/_test/strict", json=payload)
    assert r.status_code == 422  # extra field rejected: mass-assignment protection
    _assert_error_shape(r.json(), "validation_error")
    assert "INJECTED" not in r.text


def test_unknown_route_uses_standard_error_shape(client: TestClient) -> None:
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    _assert_error_shape(r.json(), "not_found")


def test_docs_disabled_by_default(client: TestClient) -> None:
    assert client.get("/api/v1/docs").status_code == 404
    assert client.get("/api/v1/openapi.json").status_code == 404
