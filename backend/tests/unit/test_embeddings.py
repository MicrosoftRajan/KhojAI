"""Embedder server and client on a tiny real ONNX model, and the checks around them."""

from __future__ import annotations

import dataclasses
import json
import math
import os
import socket
import struct
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from app.services.embeddings import embedder_server as server
from app.services.embeddings.base import EmbeddingError, check_vectors
from app.services.embeddings.catalog import CATALOG, CatalogEntry, EmbeddingSpec, ModelFile
from app.services.embeddings.fake import FAKE_SPEC, FakeEmbeddingProvider
from app.services.embeddings.socket_provider import SocketEmbeddingProvider
from tests import tiny_model as tiny

SPEC = EmbeddingSpec("onnx", "test/tiny", "r1", tiny.DIMENSION, tiny.MAX_TOKENS, "test-v1")


@pytest.fixture
def entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CatalogEntry:
    files = {n: ModelFile(n, *facts) for n, facts in tiny.write(tmp_path).items()}
    e = CatalogEntry(SPEC, files["model.onnx"], files["tokenizer.json"], "query: ", "passage: ")
    monkeypatch.setitem(CATALOG, "tiny", e)
    return e


@pytest.fixture
def model(entry: CatalogEntry, tmp_path: Path) -> server.Model:
    return server.Model(entry, tmp_path, 1)


@pytest.fixture
def sock() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        yield Path(d) / "e.sock"


Start = Callable[..., SocketEmbeddingProvider]


@pytest.fixture
def start(
    entry: CatalogEntry, model: server.Model, sock: Path, monkeypatch: pytest.MonkeyPatch
) -> Start:
    monkeypatch.setattr(server, "peer_uid", lambda _: os.getuid())
    # The socket file exists slightly before the server listens, so wait for its own message.
    ready, log = threading.Event(), server.log

    def _log(message: str, **facts: object) -> None:
        log(message, **facts)
        if message == "embedder_ready":
            ready.set()

    monkeypatch.setattr(server, "log", _log)

    def _start(runner_model: Any = None, wait_s: float = 5) -> SocketEmbeddingProvider:
        runner = server.Runner(runner_model or model, 2, wait_s)
        threading.Thread(
            target=server.Server(runner, entry, set()).serve, args=(sock,), daemon=True
        ).start()
        assert ready.wait(10)
        return SocketEmbeddingProvider("tiny", sock, timeout_s=5, backoff_s=0.01)

    return _start


def expected(words: list[str]) -> list[float]:
    ids = [tiny.WORDS.index(w) for w in ["<s>", *words, "</s>"]]
    mean = [sum(c) / len(ids) for c in zip(*(tiny.row(i) for i in ids), strict=True)]
    norm = math.sqrt(sum(x * x for x in mean))
    return [x / norm for x in mean]


# ---------------------------------------------------------------- encoding -------------


async def test_prefix_mask_mean_and_norm(start: Start) -> None:
    provider = start()
    await provider.verify()
    texts = ["leave", "leave days छुट्टी"]  # different lengths: padding must not count
    short, long = await provider.embed_documents(texts)
    assert short.vector == pytest.approx(expected(["passage", ":", "leave"]), abs=1e-6)
    wanted = expected(["passage", ":", "leave", "days", "छुट्टी"])
    assert long.vector == pytest.approx(wanted, abs=1e-6)
    assert (short.tokens, long.tokens) == (5, 7)
    query = await provider.embed_query("leave")
    assert query.vector == pytest.approx(expected(["query", ":", "leave"]), abs=1e-6)


async def test_too_long_text_is_refused_not_cut(start: Start) -> None:
    provider = start()  # the tokenizer file itself asks for truncation at 5
    fits = "days " * (tiny.MAX_TOKENS - 4)
    assert (await provider.embed_query(fits)).tokens == tiny.MAX_TOKENS
    with pytest.raises(EmbeddingError) as e:
        await provider.embed_documents(["leave", fits + "days"])
    assert (e.value.code, e.value.retryable) == ("embedding_too_long", False)


@pytest.mark.parametrize("name", ["model.onnx", "tokenizer.json"])
def test_changed_model_file_is_never_loaded(entry: CatalogEntry, tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(SystemExit, match="pinned hash"):
        server.Model(entry, tmp_path, 1)


# ---------------------------------------------------------------- requests -------------

GOOD = {"op": "embed", "kind": "query", "texts": ["a"]}


@pytest.mark.parametrize(
    "request_",
    [
        b"", b"x", b"[" * 5000, b"[]", b"{}",
        {**GOOD, "op": "load"}, {**GOOD, "kind": "raw"}, {**GOOD, "texts": []},
        {**GOOD, "texts": "a"}, {**GOOD, "texts": [1]}, {**GOOD, "texts": [" "]},
        {**GOOD, "texts": ["a"] * 17}, {**GOOD, "texts": ["a" * 16_385]},
        {**GOOD, "texts": ["\ud800"]}, {**GOOD, "path": "/etc/passwd"},
        {"op": "health", "x": 1},
    ],
)  # fmt: skip
def test_malformed_requests_are_refused(request_: Any) -> None:
    raw = request_ if isinstance(request_, bytes) else json.dumps(request_).encode()
    with pytest.raises(server.RefusedError) as e:
        server.parse_request(raw)
    assert e.value.status == "refused"


def test_oversized_request_is_refused_before_reading_it(start: Start, sock: Path) -> None:
    start()
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(sock))
        s.sendall(struct.pack(">I", server.MAX_REQUEST + 1))
        assert s.recv(200) == b'{"status": "refused"}\n'


def test_other_users_get_no_answer(
    start: Start, sock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start()
    monkeypatch.setattr(server, "peer_uid", lambda _: os.getuid() + 1)
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(sock))
        assert s.recv(200) == b""


class Slow:
    def __init__(self) -> None:
        self.gate = threading.Event()
        self.order: list[str] = []

    def embed(self, kind: str, texts: list[str]) -> server.Reply:
        self.gate.wait(10)
        self.order.append(texts[0])
        return {"status": "ok"}, b""


def test_queries_go_first_and_the_queue_is_bounded() -> None:
    slow = Slow()
    runner = server.Runner(slow, 2, 10)  # type: ignore[arg-type]
    replies: dict[str, Any] = {}

    def submit(kind: str, name: str) -> None:
        replies[name] = runner.submit(kind, [name])[0]["status"]

    threads = []
    for kind, name in (("document", "running"), ("document", "waiting"), ("query", "urgent")):
        threads.append(threading.Thread(target=submit, args=(kind, name)))
        threads[-1].start()
        time.sleep(0.1)
    assert runner.submit("query", ["one too many"])[0] == {"status": "busy"}
    slow.gate.set()
    for t in threads:
        t.join(5)
    assert slow.order == ["running", "urgent", "waiting"]
    assert set(replies.values()) == {"ok"}


# ---------------------------------------------------------------- client ---------------


class Broken:
    """Fails for batches above ``limit``; logs nothing of the text."""

    def __init__(self, real: server.Model, limit: int) -> None:
        self.real, self.limit, self.sizes = real, limit, list[int]()

    def embed(self, kind: str, texts: list[str]) -> server.Reply:
        self.sizes.append(len(texts))
        if len(texts) > self.limit:
            raise MemoryError(f"cannot allocate for {texts}")
        return self.real.embed(kind, texts)


async def test_batch_is_halved_once_when_the_model_fails(
    start: Start, model: server.Model, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = Broken(model, 2)
    provider = start(broken)
    result = await provider.embed_documents(["leave", "days", "छुट्टी", "leave days"])
    assert [r.tokens for r in result] == [5, 5, 5, 6] and broken.sizes == [4, 2, 2]
    broken.limit = 0
    with pytest.raises(EmbeddingError, match="embedding_failed"):
        await provider.embed_documents(["leave", "छुट्टी"])
    out = capsys.readouterr().out
    assert "MemoryError" in out and "छुट्टी" not in out and "\\u091b" not in out


async def test_client_checks_the_served_spec(
    start: Start, sock: Path, entry: CatalogEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    start()
    for change in ({"model_revision": "r2"}, {"dimension": 8}, {"encoding_version": "v9"}):
        spec = dataclasses.replace(SPEC, **change)  # type: ignore[arg-type]
        monkeypatch.setitem(CATALOG, "other", dataclasses.replace(entry, spec=spec))
        with pytest.raises(EmbeddingError) as e:
            await SocketEmbeddingProvider("other", sock).verify()
        assert (e.value.code, e.value.retryable) == ("embedder_wrong_model", False)


def _serve_raw(sock: Path, reply: bytes) -> None:
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(sock))
    listener.listen(8)

    def loop() -> None:
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(reply)

    threading.Thread(target=loop, daemon=True).start()


def _raw(vector: list[float], **head: Any) -> bytes:
    h = {"status": "ok", "count": 1, "dimension": 4, "tokens": [3], **head}
    return json.dumps(h).encode() + b"\n" + struct.pack(f"<{len(vector)}f", *vector)


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (_raw([1, 0, 0, 0]), None),
        (_raw([math.nan, 0, 0, 0]), "embedding_invalid"),
        (_raw([math.inf, 0, 0, 0]), "embedding_invalid"),
        (_raw([0, 0, 0, 0]), "embedding_invalid"),
        (_raw([1, 1, 0, 0]), "embedding_invalid"),
        (_raw([1, 0, 0]), "embedding_count"),
        (_raw([1, 0, 0], dimension=3), "embedding_dimension"),
        (_raw([1, 0, 0, 0], tokens=[]), "embedding_count"),
        (_raw([1, 0, 0, 0], tokens=[13]), "embedding_count"),
        (_raw([1, 0, 0, 0], status="busy"), "embedder_busy"),
        (_raw([0.0] * 9000), "embedder_unavailable"),
        (b"garbage\n", "embedder_unavailable"),
        (b"", "embedder_unavailable"),
    ],
)
async def test_client_accepts_only_exact_answers(
    entry: CatalogEntry, sock: Path, reply: bytes, code: str | None
) -> None:
    _serve_raw(sock, reply)
    provider = SocketEmbeddingProvider("tiny", sock, timeout_s=2, backoff_s=0.001)
    if code is None:
        assert (await provider.embed_query("x")).vector == [1, 0, 0, 0]
        return
    with pytest.raises(EmbeddingError) as e:
        await provider.embed_query("x")
    assert e.value.code == code


async def test_missing_embedder_is_retryable(entry: CatalogEntry, sock: Path) -> None:
    with pytest.raises(EmbeddingError) as e:
        await SocketEmbeddingProvider("tiny", sock, backoff_s=0.001).verify()
    assert (e.value.code, e.value.retryable) == ("embedder_unavailable", True)


async def test_fake_is_deterministic_and_valid() -> None:
    fake = FakeEmbeddingProvider()
    a, b, c = await fake.embed_documents(["casual leave days", "leave days", "नीति दस्तावेज़"])
    check_vectors([a.vector, b.vector, c.vector], 3, FAKE_SPEC)
    assert (await fake.embed_query("casual leave days")).vector == a.vector

    def dot(x: Any, y: Any) -> float:
        return sum(i * j for i, j in zip(x.vector, y.vector, strict=True))

    assert dot(a, b) > 0.7 > dot(a, c)


async def test_client_of_another_user_sees_an_unavailable_embedder(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = start()
    await provider.verify()
    monkeypatch.setattr(server, "peer_uid", lambda _: 54321)
    with pytest.raises(EmbeddingError, match="embedder_unavailable"):
        await provider.verify()
