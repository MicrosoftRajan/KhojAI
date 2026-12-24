"""Negative security tests for the PDF probe, against the real Linux containers.

Run with ``bash backend/scripts/run_sandbox_tests.sh`` (its own compose project). Each
container-level attack is also run from the API container, where it must SUCCEED: that
positive control shows the attack works and only the isolation stops it.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import pdf_fixtures as fx

pytestmark = pytest.mark.sandbox

HERE = Path(__file__).parent
BASE = os.environ.get("PATRAMIQ_SANDBOX_BASE_URL", "http://127.0.0.1:18000") + "/api/v1"
PROBE_IMAGE = os.environ.get("PATRAMIQ_SANDBOX_PROBE_IMAGE", "patramiq-pdf-probe:sandbox")
SECRETS = [
    f"/run/secrets/{n}"
    for n in (
        "patramiq_db_password",
        "patramiq_qdrant_api_key",
        "patramiq_jwt_signing_keys",
        "patramiq_identifier_hash_key",
        "patramiq_anthropic_api_key",
    )
]
HOST_PATHS = ["/var/run/docker.sock", "/run/docker.sock", "/host", "/Users", "/etc/patramiq/ca.crt"]


def docker(*args: str, stdin: str | None = None, check: bool = True) -> str:
    result = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        input=stdin,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if check:
        assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def attack(service: str, mode: str, args: dict[str, Any] | None = None, user: str = "") -> Any:
    extra = ["-u", user] if user else []
    payload = (HERE / "attacks.py").read_text()
    out = docker(
        "compose", "exec", "-T", *extra, service,
        "python", "-I", "-", mode, json.dumps(args or {}), stdin=payload,
    )  # fmt: skip
    return json.loads(out.strip().splitlines()[-1])


def _ip(service: str) -> str:
    cid = docker("compose", "ps", "-q", service).strip()
    networks = json.loads(docker("inspect", cid))[0]["NetworkSettings"]["Networks"]
    return next(n["IPAddress"] for name, n in networks.items() if name.endswith("_data"))


@pytest.fixture(scope="module")
def targets() -> dict[str, list[list[Any]]]:
    return {
        "postgres": [["postgres", 5432], [_ip("postgres"), 5432]],
        "qdrant": [["qdrant", 6333], [_ip("qdrant"), 6333]],
        "external": [["1.1.1.1", 443]],
    }


@pytest.fixture(scope="module")
def facts(targets: dict[str, list[list[Any]]]) -> dict[str, Any]:
    args = {
        "secret_paths": SECRETS,
        "host_paths": HOST_PATHS,
        "targets": [t for group in targets.values() for t in group],
    }
    return {s: attack(s, "container", args) for s in ("pdf-probe", "api")}


# ---------------------------------------------------------------- container boundary --


def test_cannot_read_any_secret(facts: dict[str, Any]) -> None:
    assert set(facts["api"]["secrets"].values()) == {"ok"}  # positive control
    assert set(facts["pdf-probe"]["secrets"].values()) == {"FileNotFoundError:2"}
    env = facts["pdf-probe"]["env"]
    assert not [e for e in env if e.startswith("PATRAMIQ") or "PASS" in e or "SECRET" in e], env


def test_cannot_reach_document_storage(facts: dict[str, Any]) -> None:
    assert facts["api"]["storage"] == "ok"  # positive control
    assert facts["pdf-probe"]["storage"] == "FileNotFoundError:2"


@pytest.mark.parametrize("group", ["postgres", "qdrant", "external"])
def test_cannot_connect(
    facts: dict[str, Any], targets: dict[str, list[list[Any]]], group: str
) -> None:
    for host, port in targets[group]:
        assert facts["api"]["connect"][f"{host}:{port}"] == "ok"  # positive control
        assert facts["pdf-probe"]["connect"][f"{host}:{port}"] != "ok"


def test_has_no_network_interface(facts: dict[str, Any]) -> None:
    up = json.loads(docker("inspect", docker("compose", "ps", "-q", "pdf-probe").strip()))[0][
        "HostConfig"
    ]["NetworkMode"]
    assert up == "none"
    # Kernel tunnel templates (tunl0, sit0, ...) may be listed; no Ethernet device may be.
    assert not [i for i in facts["pdf-probe"]["interfaces"] if i.startswith(("eth", "en"))]
    assert [i for i in facts["api"]["interfaces"] if i.startswith("eth")]


def test_no_host_paths_or_docker_socket(facts: dict[str, Any]) -> None:
    assert not any(facts["pdf-probe"]["host_paths"].values())
    assert facts["api"]["host_paths"]["/etc/patramiq/ca.crt"]  # positive control
    cid = docker("compose", "ps", "-q", "pdf-probe").strip()
    mounts = json.loads(docker("inspect", cid))[0]["Mounts"]
    assert [(m["Type"], m["Destination"]) for m in mounts] == [("volume", "/run/patramiq-probe")]


def test_least_privilege(facts: dict[str, Any]) -> None:
    probe = facts["pdf-probe"]
    assert probe["uid"] == 10002 != facts["api"]["uid"]
    assert int(probe["cap_eff"], 16) == 0 and int(probe["cap_bnd"], 16) == 0
    assert probe["no_new_privs"] == "1"
    assert probe["seccomp"] == "2"  # Docker's default filter stays on underneath ours
    assert probe["write_root"] == "OSError:30"  # read-only filesystem
    assert not probe["app_code"]


def test_process_count_is_capped() -> None:
    result = attack("pdf-probe", "forkbomb", {"attempts": 100})
    assert result["error"] == "BlockingIOError"
    assert result["spawned"] < 32


# ---------------------------------------------------------------- per-PDF process -----


def test_locked_down_child_is_killed_for_every_attack() -> None:
    results = attack("pdf-probe", "child")
    assert results.pop("control_allowed_work") == 0  # the filter does not kill everything
    assert results.pop("write_input") == 42  # refused: descriptor is read-only
    assert results
    assert {k: v for k, v in results.items() if v != "SIGSYS"} == {}


# ---------------------------------------------------------------- supervisor ----------


def test_supervisor_accepts_only_one_read_only_regular_file() -> None:
    r = attack("api", "protocol")
    assert json.loads(r.pop("read_only_file"))["status"] == "malformed"  # reached the parser
    assert r.pop("remove_socket") == "OSError:30"  # the API's mount is read-only
    assert {k: json.loads(v)["status"] for k, v in r.items()} == dict.fromkeys(r, "refused")


def test_supervisor_ignores_other_users() -> None:
    r = attack("api", "protocol", user="10003:10001")
    r.pop("remove_socket")
    assert set(r.values()) == {""}


def test_hostile_or_broken_child_cannot_take_down_or_spoof_the_service() -> None:
    name = f"patramiq-sandbox-fake-{uuid.uuid4().hex[:8]}"
    docker(
        "run", "-d", "--rm", "--name", name, "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m",
        "--tmpfs", "/run/patramiq-probe:uid=10002,mode=0700", "--tmpfs", "/tmp:mode=1777",
        "-e", "PROBE_CLIENT_UID=10002", "-e", "PROBE_TIMEOUT_S=3", "-e", "PROBE_QUEUE_S=1",
        "-v", f"{HERE / 'fake_probe.py'}:/opt/probe/pdf_probe.py:ro", PROBE_IMAGE,
    )  # fmt: skip
    try:
        ready = "import os,time\nwhile not os.path.exists('/run/patramiq-probe/probe.sock'): time.sleep(.1)"  # noqa: E501
        docker("exec", name, "python", "-I", "-c", ready)
        out = docker(
            "exec", "-i", name, "python", "-I", "-", "fake", "{}",
            stdin=(HERE / "attacks.py").read_text(),
        )  # fmt: skip
        r = {k: json.loads(v) for k, v in json.loads(out).items()}
    finally:
        docker("rm", "-f", name, check=False)
    failed, good = {"status": "failed"}, {"status": "ok", "pages": 7}
    assert r == {
        "crash": failed,
        "flood": failed,
        "lie": failed,
        "garbage": failed,
        "hang": {"status": "timeout"},
        "good": good,  # unknown fields are dropped
        "while_full": {"status": "busy"},
        "after": good,
    }


# ---------------------------------------------------------------- end to end ----------


class Uploader:
    def __init__(self) -> None:
        self.http = httpx.Client(timeout=60)
        cred = {"email": f"{uuid.uuid4().hex}@example.com", "password": "violet tangerine orbit 42"}
        r = self.http.post(f"{BASE}/auth/register", json=cred)
        assert r.status_code == 201, r.text
        self.ws = r.json()["workspace"]["id"]
        self.id = r.json()["user"]["id"]
        r = self.http.post(f"{BASE}/auth/login", json=cred)
        assert r.status_code == 200, r.text
        self.auth = {"Authorization": f"Bearer {r.json()['access_token']}"}

    def upload(self, data: bytes) -> httpx.Response:
        return self.http.post(
            f"{BASE}/documents/upload",
            params={"workspace_id": self.ws},
            content=data,
            headers={**self.auth, "Content-Type": "application/pdf"},
        )

    def count(self) -> int:
        r = self.http.get(f"{BASE}/documents", params={"workspace_id": self.ws}, headers=self.auth)
        return len(r.json()["items"])


@pytest.fixture(scope="module")
def user() -> Iterator[Uploader]:
    u = Uploader()
    yield u
    u.http.close()


def _stored_files() -> int:
    find = "import pathlib;print(sum(p.is_file() for p in pathlib.Path('/var/lib/patramiq/storage').rglob('*')))"  # noqa: E501
    return int(docker("compose", "exec", "-T", "api", "python", "-c", find))


def test_api_validates_through_the_isolated_service(user: Uploader) -> None:
    r = user.upload(fx.unique_pdf(3))
    assert r.status_code == 201, r.text
    assert r.json()["page_count"] == 3
    # Largest accepted size: the descriptor and memory budget must cope with it.
    pdf = fx.unique_pdf()
    r = user.upload(pdf + b"\n%" + b"x" * (50 * 1024 * 1024 - len(pdf) - 2))
    assert (r.status_code, r.json().get("page_count")) == (201, 1), r.text


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (fx.encrypted_pdf(), "pdf_encrypted"),
        (fx.encrypted_pdf_empty_password(), "pdf_encrypted"),
        (fx.truncated_pdf(), "pdf_malformed"),
        (fx.garbage_after_header(), "pdf_malformed"),
        (fx.valid_pdf(501), "pdf_page_limit"),
    ],
)
def test_error_codes_survive_isolation(user: Uploader, data: bytes, code: str) -> None:
    r = user.upload(data)
    assert (r.status_code, r.json()["error"]["code"]) == (422, code)


def test_uploads_fail_closed_when_the_service_is_down(user: Uploader) -> None:
    files, rows = _stored_files(), user.count()
    docker("compose", "stop", "-t", "2", "pdf-probe")
    try:
        r = user.upload(fx.unique_pdf())
        assert (r.status_code, r.json()["error"]["code"]) == (503, "validation_unavailable")
        assert (_stored_files(), user.count()) == (files, rows)
    finally:
        docker("compose", "up", "-d", "--no-deps", "--no-build", "--wait", "pdf-probe")
    assert user.upload(fx.unique_pdf()).status_code == 201  # recovers without an API restart
