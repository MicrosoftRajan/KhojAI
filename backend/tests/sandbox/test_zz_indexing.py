"""The indexer and embedder as real containers with a tiny real model: what they can reach, and
one document from upload to indexed and back to nothing. Runs last: it changes the shared
collection."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.sandbox.test_data_plane import MINE, _psql, _secret
from tests.sandbox.test_isolation import BASE, Uploader, docker
from tests.sandbox.test_processing import _start, look

pytestmark = pytest.mark.sandbox

_INSIDE_EMBEDDER = """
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
fields = dict(l.split(":", 1) for l in status.splitlines())
print(json.dumps({
    "uid": os.getuid(),
    "interfaces": sorted(os.listdir("/sys/class/net")),
    "reach": [h for h in ("postgres", "qdrant", "1.1.1.1") if reach(h, 443) or reach(h, 5432)],
    "secrets": os.path.exists("/run/secrets"),
    "app": os.path.exists("/srv/app") or os.path.exists("/opt/venv"),
    "writable": [p for p in ("/", "/tmp", "/models", "/opt/embedder") if writable(p)],
    "env": [k for k in os.environ if "PATRAMIQ" in k or "KEY" in k and k != "GPG_KEY"],
    "caps": fields["CapEff"].strip(),
    "no_new_privs": fields["NoNewPrivs"].strip(),
}))
"""

_ASK = """
import json, socket, struct, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(10)
try:
    s.connect("/run/patramiq-embed/embed.sock")
    raw = sys.argv[1].encode()
    s.sendall(struct.pack(">I", len(raw)) + raw)
    print(json.dumps(s.recv(65536).split(b"\\n")[0].decode()))
except OSError as e:
    print(json.dumps(type(e).__name__))
"""


def _run(service: str, script: str, *args: str, user: str = "") -> Any:
    extra = ["-u", user] if user else []
    base = ["compose", "exec", "-T", *extra, service, "python", "-I", "-c", script, *args]
    return json.loads(docker(*base).strip().splitlines()[-1])


def admin(*args: str) -> str:
    return docker("compose", "run", "--rm", "index-admin", *args)


def vectors(user: Uploader, doc: str) -> int:
    """Of this document only: one delayed by an earlier test may be indexed meanwhile."""
    workspace = user.http.get(f"{BASE}/documents/{doc}", headers=user.auth)
    if workspace.status_code == 200:
        _WORKSPACE_OF[doc] = workspace.json()["workspace_id"]
    must = [
        {"key": "workspace_id", "match": {"value": _WORKSPACE_OF[doc]}},
        {"key": "document_id", "match": {"value": doc}},
    ]
    script = (
        "import json,sys,httpx;"
        f"r=httpx.post('http://qdrant:6333/collections/{MINE}/points/count',"
        "headers={'api-key':sys.argv[1]},json=json.loads(sys.argv[2]));"
        "print(json.dumps(r.json()['result']['count']))"
    )
    body = json.dumps({"exact": True, "filter": {"must": must}})
    return int(_run("api", script, _secret("patramiq_qdrant_api_key"), body))


_WORKSPACE_OF: dict[str, str] = {}


@pytest.fixture(scope="module")
def user() -> Iterator[Uploader]:
    u = Uploader()
    yield u
    u.http.close()


@pytest.fixture(scope="module")
def space() -> None:
    out = admin("create", "--model", "me5-small")
    assert f"me5-small-v1: building, {MINE}" in out
    admin("activate", "me5-small-v1", "--allow-missing")


def test_embedder_has_nothing_but_its_model() -> None:
    facts = _run("embedder", _INSIDE_EMBEDDER)
    # The kernel may list idle tunnel devices everywhere; a network would add eth0.
    assert not [i for i in facts.pop("interfaces") if i.startswith(("eth", "en"))]
    assert facts == {
        "uid": 10007, "reach": [], "secrets": False, "app": False,
        "writable": [], "env": [], "caps": "0000000000000000", "no_new_privs": "1",
    }  # fmt: skip


def test_embedder_answers_only_its_clients() -> None:
    health = '{"op": "health"}'
    assert '"model_id": "test/tiny"' in _run("indexer", _ASK, health)
    assert _run("indexer", _ASK, health, user="10005:10001") in ("", "ConnectionResetError")
    assert _run("indexer", _ASK, health, user="10005:10005") == "PermissionError"
    assert _run("indexer", _ASK, '{"op": "exec"}') == '{"status": "refused"}'


def test_indexer_has_only_its_own_credentials() -> None:
    script = (
        "import json,pathlib;"
        "print(json.dumps({p.name:p.read_text().strip() "
        "for p in pathlib.Path('/run/secrets').iterdir()}))"
    )
    held = _run("indexer", script)
    assert held == {
        "patramiq_db_password": _secret("patramiq_indexer_db_password"),
        "patramiq_qdrant_api_key": _secret("patramiq_qdrant_indexer_token"),
    }
    facts = look("indexer")
    assert facts["uid"] == 10006 and facts["sockets"] == ["patramiq-embed"]
    assert facts["postgres"] and not facts["internet"] and not facts["storage"]
    assert facts["writable"] == [] and int(facts["caps"], 16) == 0


def _wait(user: Uploader, doc: str, wanted: str) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for _ in range(180):
        state = user.http.get(f"{BASE}/documents/{doc}/index", headers=user.auth).json()
        if state["status"] == wanted:
            return state
        time.sleep(0.5)
    raise AssertionError(state)


# The API's own code, settings, database role, Qdrant token and embedder socket. Only the catalog
# entry is replaced, as in tiny_start.py.
_SEARCH = """
import asyncio, json, sys, uuid
sys.path.insert(0, "/srv")
from app.services.embeddings import catalog
spec = catalog.EmbeddingSpec("onnx", "test/tiny", "r1", 384, 512, "tiny-v1")
none = catalog.ModelFile("", "", 0)
catalog.CATALOG["me5-small"] = catalog.CatalogEntry(spec, none, none, "query: ", "passage: ")
from app.core.exceptions import AppError
from app.main import get_app
from app.services.processing.service import Caller
from app.services.rag.query import prepare
async def main():
    app = get_app()
    async with app.router.lifespan_context(app), app.state.session_factory() as session:
        user, workspace = map(uuid.UUID, sys.argv[1:3])
        try:
            r = await app.state.retriever.retrieve(session, user, workspace, prepare(sys.argv[3]))
            a = await app.state.ask_service.ask(
                session, Caller(user, b"x" * 32), workspace, sys.argv[3]
            )
        except AppError as e:
            return {"error": e.code}
        return {
            "answer": a.reason or a.text,
            "quotes": [c.quote for c in a.citations],
            "pages": [c.place.page_start for c in a.citations],
            "searched": [str(d) for d in r.searched],
            "semantic": sum(c.semantic_rank is not None for c in r.candidates),
            "keyword": sum(c.keyword_rank is not None for c in r.candidates),
            "text": bool(r.candidates) and all(c.passage.content for c in r.candidates),
            "dropped": r.dropped,
        }
print(json.dumps(asyncio.run(main())))
"""


def test_api_searches_its_own_workspace_through_the_real_services(
    user: Uploader, space: None
) -> None:
    doc = _start(user, 3)
    _wait(user, doc, "completed")

    def ask() -> dict[str, Any]:
        return _run("api", _SEARCH, user.id, user.ws, "synthetic fixture page")  # type: ignore[no-any-return]

    found = ask()
    assert doc in found["searched"] and found["dropped"] == 0
    assert found["semantic"] and found["keyword"] and found["text"]
    # The fake model repeats a sentence; the quote, its page and the usage row are real.
    assert found["answer"] == found["quotes"][0] and found["pages"][0] >= 1
    usage = "SELECT outcome FROM ask_requests ORDER BY created_at DESC LIMIT 1;\n"
    assert "answered" in _psql(usage)

    stranger = Uploader()
    stranger.http.close()
    denied = _run("api", _SEARCH, stranger.id, user.ws, "synthetic fixture page")
    assert denied == {"error": "not_found"}

    docker("compose", "stop", "embedder")
    try:
        assert ask() == {"error": "search_unavailable"}
        assert user.http.get(f"{BASE}/documents/{doc}", headers=user.auth).status_code == 200
    finally:
        docker("compose", "up", "-d", "--no-build", "--no-deps", "--wait", "embedder")
    assert ask() == found


def test_upload_to_index_to_deletion(user: Uploader, space: None) -> None:
    doc = _start(user, 4)
    done = _wait(user, doc, "completed")  # starts by itself after extraction
    assert done["chunk_count"] == vectors(user, doc) > 0

    r = user.http.delete(f"{BASE}/documents/{doc}", headers=user.auth)
    assert r.status_code == 204
    assert vectors(user, doc) == done["chunk_count"]  # the purge waits for old leases
    _psql("UPDATE embedding_jobs SET run_after = now() WHERE operation = 'purge';\n")
    for _ in range(60):
        if vectors(user, doc) == 0:
            break
        time.sleep(0.5)
    assert vectors(user, doc) == 0


def test_killed_indexer_is_replaced_and_counts_match(user: Uploader, space: None) -> None:
    docker("compose", "stop", "embedder")  # keeps the job in progress
    doc = _start(user, 3)
    _wait(user, doc, "processing")
    docker("compose", "kill", "-s", "KILL", "indexer")
    docker("compose", "up", "-d", "--no-build", "--no-deps", "--wait", "embedder")
    _psql("UPDATE embedding_jobs SET lease_expires_at = now() WHERE status = 'processing';\n")
    docker("compose", "up", "-d", "--no-build", "--no-deps", "--wait", "indexer")
    done = _wait(user, doc, "completed")
    assert done["attempt"] == 2 and done["chunk_count"] == vectors(user, doc)
    assert "orphans=0, incomplete=0, failed_purges=0, unattributed=0" in admin(
        "reconcile", "me5-small-v1"
    )


def test_logs_have_no_content_or_secrets() -> None:
    logs = docker("compose", "logs", "--no-color", "indexer", "embedder")
    assert "index_job_finished" in logs and "embedder_ready" in logs
    for text in (
        "Synthetic",
        "fixture provider",
        _secret("patramiq_indexer_db_password"),
        _secret("patramiq_qdrant_indexer_token"),
    ):
        assert text not in logs
