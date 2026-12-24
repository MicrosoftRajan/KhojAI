"""The ingestion worker and storage broker as real containers, with the FIXTURE provider:
what they can reach, and one document from upload to extracted pages."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tests import pdf_fixtures as fx
from tests.sandbox.test_isolation import BASE, Uploader, docker

pytestmark = pytest.mark.sandbox

_LOOK = """
import json, os, pathlib, socket
def reach(host, port):
    try:
        socket.create_connection((host, port), 2).close()
        return True
    except OSError:
        return False
def writable(path):
    try:
        p = pathlib.Path(path, "x")
        p.touch()
        p.unlink()
        return True
    except OSError:
        return False
status = pathlib.Path("/proc/self/status").read_text()
print(json.dumps({
    "uid": os.getuid(),
    "secrets": sorted(p.name for p in pathlib.Path("/run/secrets").iterdir()),
    "password": pathlib.Path("/run/secrets/patramiq_db_password").read_text().strip(),
    "sockets": sorted(p.name for p in pathlib.Path("/run").iterdir() if "patramiq" in p.name),
    "storage": os.path.isdir("/var/lib/patramiq/storage")
        and os.access("/var/lib/patramiq/storage", os.R_OK),
    "writable": [p for p in ("/", "/app", "/var/lib/patramiq/storage", "/run/patramiq-render")
        if writable(p)],
    "postgres": reach("postgres", 5432),
    "internet": reach("1.1.1.1", 443),
    "caps": [l.split()[1] for l in status.splitlines() if l.startswith("CapEff")][0],
}))
"""

_ASK = """
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(10)
try:
    s.connect("/run/patramiq-broker/broker.sock")
    s.sendall(sys.argv[1].encode() + b"\\n")
    reply, fds, _, _ = socket.recv_fds(s, 200, 4)
    print(json.dumps({"reply": reply.decode(), "fds": len(fds)}))
except OSError as e:
    print(json.dumps({"reply": type(e).__name__, "fds": 0}))
"""


@pytest.fixture(scope="module")
def user() -> Iterator[Uploader]:
    u = Uploader()
    yield u
    u.http.close()


def look(service: str) -> dict[str, Any]:
    out = docker("compose", "exec", "-T", service, "python", "-I", "-c", _LOOK)
    return json.loads(out.strip().splitlines()[-1])  # type: ignore[no-any-return]


def ask(service: str, token: str, user: str = "") -> dict[str, Any]:
    extra = ["-u", user] if user else []
    args = ["compose", "exec", "-T", *extra, service, "python", "-I", "-c", _ASK, token]
    return json.loads(docker(*args).strip().splitlines()[-1])  # type: ignore[no-any-return]


def test_worker_has_only_its_own_password_and_two_sockets() -> None:
    worker, broker, api = look("ingestion-worker"), look("storage-broker"), look("api")
    assert worker["uid"] == 10005 and broker["uid"] == 10001
    assert worker["secrets"] == broker["secrets"] == ["patramiq_db_password"]
    assert len({worker["password"], broker["password"], api["password"]}) == 3
    assert worker["sockets"] == ["patramiq-broker", "patramiq-render"]
    assert broker["sockets"] == ["patramiq-broker"]
    assert worker["postgres"] and not worker["internet"] and not broker["internet"]
    assert not worker["storage"] and broker["storage"]
    assert worker["writable"] == broker["writable"] == []
    assert int(worker["caps"], 16) == int(broker["caps"], 16) == 0
    assert "/var/lib/patramiq/storage" in api["writable"]  # positive control


def test_api_has_no_processing_socket() -> None:
    assert look("api")["sockets"] == ["patramiq-embed", "patramiq-probe"]


def test_broker_refuses_strangers_and_dead_tokens() -> None:
    dead = "x" * 43
    assert ask("ingestion-worker", dead) == {"reply": '{"status": "no_lease"}\n', "fds": 0}
    assert ask("ingestion-worker", "short") == {"reply": '{"status": "refused"}\n', "fds": 0}
    # Same group, other uid: may connect, gets no answer.
    assert ask("ingestion-worker", dead, "10006:10001")["reply"] in ("", "ConnectionResetError")
    # Neither uid nor group: cannot even connect.
    assert ask("ingestion-worker", dead, "10006:10006")["reply"] == "PermissionError"


def _wait(user: Uploader, doc: str, wanted: str, seconds: float = 60) -> dict[str, Any]:
    state: dict[str, Any] = {}
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = user.http.get(f"{BASE}/documents/{doc}/processing", headers=user.auth).json()
        if state["status"] == wanted:
            return state
        time.sleep(0.5)
    raise AssertionError(state)


def _start(user: Uploader, pages: int) -> str:
    data = fx.valid_pdf(pages, salt=uuid.uuid4().bytes)
    doc = str(user.upload(data).json()["id"])
    r = user.http.post(f"{BASE}/documents/{doc}/process", headers=user.auth)
    assert r.status_code == 202, r.text
    return doc


def test_upload_to_extracted_pages(user: Uploader) -> None:
    doc = _start(user, 5)
    assert _wait(user, doc, "completed")["pages_done"] == 5
    page = user.http.get(f"{BASE}/documents/{doc}/pages/5", headers=user.auth).json()
    assert page["elements"][0]["text"] == "Synthetic page 5"


def test_killed_worker_leaves_nothing_half_done_and_work_goes_on(user: Uploader) -> None:
    docker("compose", "kill", "-s", "KILL", "ingestion-worker")
    doc = _start(user, 3)
    assert _wait(user, doc, "queued", 2)["pages_done"] == 0
    docker("compose", "up", "-d", "--no-build", "--no-deps", "--wait", "ingestion-worker")
    _wait(user, doc, "completed")


def test_broker_outage_delays_but_does_not_fail_the_job(user: Uploader) -> None:
    docker("compose", "stop", "storage-broker")
    try:
        doc = _start(user, 1)
        for _ in range(60):
            state = _wait(user, doc, "queued", 30)
            if state["attempt"] == 1:
                break
            time.sleep(0.5)
        assert state["error_code"] == "storage_unavailable" and state["next_attempt_at"]
    finally:
        docker("compose", "up", "-d", "--no-build", "--no-deps", "--wait", "storage-broker")


def test_logs_have_no_content_or_secrets() -> None:
    password = look("ingestion-worker")["password"]
    logs = docker("compose", "logs", "--no-color", "ingestion-worker", "storage-broker", "api")
    assert "job_finished" in logs and "broker_reply" in logs
    for text in ("Synthetic page", "fixture provider, not from", password):
        assert text not in logs
