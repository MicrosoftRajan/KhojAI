"""Qdrant credentials and PostgreSQL logging, against the real containers of the sandbox
compose project (``bash backend/scripts/run_sandbox_tests.sh``)."""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import jwt
import pytest

from tests.sandbox.test_isolation import docker

pytestmark = pytest.mark.sandbox

HERE = Path(__file__).parent
SECRETS = HERE.parents[2] / "infrastructure" / "secrets"
MINE, OTHER = "chunks__me5-small__d384__v1", "chunks__other__d2__v1"
READS = {"list", "read", "scroll"}
WRITES = {"upsert", "delete_points", "index"}


def _secret(name: str) -> str:
    return (SECRETS / name).read_text().strip()


def _token(claims: dict[str, Any], key: str | None = None) -> str:
    return jwt.encode(claims, key or _secret("patramiq_qdrant_jwt_secret"), algorithm="HS256")


@pytest.fixture(scope="module")
def results() -> dict[str, dict[str, int]]:
    hour = int(time.time()) + 3600
    read = {"access": [{"collection": MINE, "access": "r"}], "exp": hour}
    manage = {"access": "m", "exp": hour}
    args = {
        "admin": _secret("patramiq_qdrant_api_key"),
        "mine": MINE,
        "other": OTHER,
        "credentials": {
            "indexer": _token({"access": [{"collection": MINE, "access": "rw"}], "exp": hour}),
            "none": "",
            "wrong_key": "x" * 40,
            "expired": _token({**read, "exp": int(time.time()) - 120}),
            "no_access_claim": _token({"exp": hour}),
            "misspelled_claim": _token({"Access": read["access"], "exp": hour}),
            "signed_with_admin_key": _token(manage, _secret("patramiq_qdrant_api_key")),
            "signed_with_other_key": _token(manage, "y" * 40),
            "unsigned": jwt.encode(manage, None, algorithm="none"),
        },
    }
    script = f"import json\nARGS = json.loads({json.dumps(args)!r})\n"
    script += (HERE / "qdrant_access.py").read_text()
    out = docker("compose", "exec", "-T", "api", "python", "-I", "-", stdin=script)
    return json.loads(out.strip().splitlines()[-1])  # type: ignore[no-any-return]


def _allowed(statuses: dict[str, int]) -> set[str]:
    unexpected = {op: s for op, s in statuses.items() if s not in (200, 401, 403)}
    assert not unexpected, unexpected  # a 400 or 404 would prove nothing
    return {op for op, s in statuses.items() if s == 200}


def test_admin_control_every_operation_works(results: dict[str, dict[str, int]]) -> None:
    assert set(results["admin"].values()) == {200}, results["admin"]


def test_api_credential_is_read_only_on_one_collection(results: dict[str, Any]) -> None:
    assert _allowed(results["mounted"]) == READS
    assert results["visible"] == [MINE]


def test_indexer_token_writes_only_its_collection(results: dict[str, Any]) -> None:
    assert _allowed(results["indexer"]) == READS | WRITES


@pytest.mark.parametrize(
    "who",
    [
        "none", "wrong_key", "expired", "no_access_claim", "misspelled_claim",
        "signed_with_admin_key", "signed_with_other_key", "unsigned",
    ],
)  # fmt: skip
def test_invalid_credentials_get_nothing(results: dict[str, Any], who: str) -> None:
    # 401: no usable credential. 403: a token that is expired or not signed with the JWT secret.
    assert set(results[who].values()) <= {401, 403}, results[who]


def test_admin_key_and_signing_secret_never_reach_the_api() -> None:
    dump = "import pathlib,os;print(''.join(p.read_text() for p in pathlib.Path('/run/secrets').iterdir()),dict(os.environ))"  # noqa: E501
    seen = docker("compose", "exec", "-T", "api", "python", "-c", dump)
    assert _secret("patramiq_qdrant_api_token") in seen  # positive control
    assert _secret("patramiq_qdrant_api_key") not in seen
    assert _secret("patramiq_qdrant_jwt_secret") not in seen


def test_only_the_api_holds_the_anthropic_key() -> None:
    services = json.loads(docker("compose", "config", "--format", "json"))["services"]
    holders = {
        name
        for name, service in services.items()
        if any(s["source"] == "patramiq_anthropic_api_key" for s in service.get("secrets", []))
    }
    assert holders == {"api"}


# ---------------------------------------------------------------- PostgreSQL log ------


def _psql(sql: str) -> str:
    """Returns what the CLIENT is told, which does include DETAIL and CONTEXT."""
    psql = ["psql", "-U", "postgres", "-d", "patramiq", "-f", "-"]
    r = subprocess.run(  # noqa: S603
        ["docker", "compose", "exec", "-T", "-u", "postgres", "postgres", *psql],  # noqa: S607
        input=sql,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return r.stdout + r.stderr


def _log_until(marker: str) -> str:
    for _ in range(20):
        log = docker("compose", "logs", "--no-color", "postgres")
        if marker in log:
            return log
        time.sleep(0.25)
    raise AssertionError("the marker never reached the log")


def test_rejected_document_text_stays_out_of_the_postgres_log() -> None:
    canary, marker = f"CANARY{uuid.uuid4().hex}", f"marker_{uuid.uuid4().hex}"
    statements = [
        # Not-null violation (DETAIL: failing row), invalid JSON (DETAIL and CONTEXT).
        f"INSERT INTO document_elements (text) VALUES ($1) \\bind '{canary}row' \\g",  # noqa: S608
        f"SELECT $1::jsonb \\bind '{{\"{canary}json' \\g",
        f"SELECT 1 FROM {marker};\n",  # noqa: S608
    ]
    client = _psql("\n".join(statements))
    assert f"{canary}row" in client and f"{canary}json" in client  # both errors quote it
    log = _log_until(marker)
    assert "violates not-null constraint" in log  # errors ARE logged
    assert "invalid input syntax for type json" in log
    assert canary not in log


def test_session_level_parameter_logging_cannot_leak_text() -> None:
    """Any role may turn this setting on for itself; `terse` must still drop the values."""
    canary, marker = f"CANARY{uuid.uuid4().hex}", f"marker_{uuid.uuid4().hex}"
    statements = [
        "SET SESSION AUTHORIZATION patramiq_app;",
        "SET log_parameter_max_length_on_error = -1;",
        f"SELECT 1/(length($1) - length($1)) \\bind '{canary}' \\g",
        f"SELECT 1 FROM {marker};\n",  # noqa: S608
    ]
    client = _psql("\n".join(statements))
    assert "division by zero" in client and "permission denied" not in client
    log = _log_until(marker)
    assert "division by zero" in log
    assert canary not in log


def test_runtime_roles_cannot_make_the_log_verbose() -> None:
    for role in ("patramiq_app", "patramiq_worker", "patramiq_broker", "patramiq_indexer"):
        for setting in (
            "log_error_verbosity = 'default'",
            "log_statement = 'all'",
            "log_parameter_max_length = -1",
            "log_min_duration_statement = 0",
        ):
            out = _psql(f"SET SESSION AUTHORIZATION {role};\nSET {setting};\n")
            assert "permission denied to set parameter" in out, (role, setting, out)
