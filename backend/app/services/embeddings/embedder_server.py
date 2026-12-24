"""The embedder container (Dockerfile target ``embedder``): text in, vectors out.

It has the model files and nothing else: no network, secrets, database or application code.

One request per connection on a Unix socket: uint32 length (big endian) + JSON
  {"op": "embed", "kind": "document"|"query", "texts": [...]}
      ->  {"status": "ok", "count", "dimension", "tokens": [...]}\\n + float32 little endian
  {"op": "health"}  ->  {"status": "ok", "spec": {...}}\\n
Other statuses: refused, too_long, busy, failed. Text is never cut to fit and never logged.
One batch runs at a time; waiting queries go before waiting documents.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import itertools
import json
import os
import queue
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

if TYPE_CHECKING or __package__:
    from app.services.embeddings.catalog import CATALOG, CatalogEntry, ModelFile
else:  # run as a script with -I: the script's own (root-owned, read-only) folder only
    sys.path.insert(0, str(Path(__file__).parent))
    from catalog import CATALOG, CatalogEntry, ModelFile

ort.disable_telemetry_events()  # the container has no network either

DEFAULT_SOCKET = "/run/patramiq-embed/embed.sock"
MAX_REQUEST = 1 << 20
MAX_TEXTS = 16
MAX_CHARS = 16_384
READ_TIMEOUT_S = 5.0
_LENGTH = struct.Struct(">I")
_SO_PEERCRED = 17  # Linux
Reply = tuple[dict[str, Any], bytes]


class RefusedError(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def log(message: str, **facts: object) -> None:
    print(json.dumps({"logger": "patramiq.embedder", "msg": message, **facts}), flush=True)


def verified(folder: Path, file: ModelFile) -> Path:
    path = folder / file.name
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    if path.stat().st_size != file.size or digest.hexdigest() != file.sha256:
        raise SystemExit(f"model file does not match its pinned hash: {file.name}")
    return path


class Model:
    def __init__(self, entry: CatalogEntry, folder: Path, threads: int) -> None:
        self.entry = entry
        self._tokenizer = Tokenizer.from_file(str(verified(folder, entry.tokenizer)))
        self._tokenizer.no_truncation()  # the file may ask for it, which would hide lost text
        self._tokenizer.no_padding()
        self._pad = self._tokenizer.token_to_id("<pad>") or 0
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False  # return memory after a large batch
        self._session = ort.InferenceSession(
            str(verified(folder, entry.weights)), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def embed(self, kind: str, texts: list[str]) -> Reply:
        entry = self.entry
        prefix = entry.query_prefix if kind == "query" else entry.document_prefix
        encoded = [e.ids for e in self._tokenizer.encode_batch([prefix + t for t in texts])]
        lengths = [len(ids) for ids in encoded]
        if max(lengths) > entry.spec.max_tokens:
            raise RefusedError("too_long")
        ids = np.full((len(texts), max(lengths)), self._pad, dtype=np.int64)
        mask = np.zeros_like(ids)
        for row, tokens in enumerate(encoded):
            ids[row, : len(tokens)] = tokens
            mask[row, : len(tokens)] = 1
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        hidden = self._session.run(
            ["last_hidden_state"], {k: v for k, v in feed.items() if k in self._inputs}
        )[0]
        weights = mask[:, :, None].astype(np.float32)
        mean = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
        norm = np.linalg.norm(mean, axis=1, keepdims=True)
        if mean.shape != (len(texts), entry.spec.dimension) or not (
            np.isfinite(mean).all() and (norm > 0).all()
        ):
            raise RefusedError("failed")
        vectors = (mean / norm).astype("<f4")
        head = {
            "status": "ok",
            "count": len(texts),
            "dimension": entry.spec.dimension,
            "tokens": lengths,
        }
        return head, vectors.tobytes()


class Job:
    def __init__(self, kind: str, texts: list[str]) -> None:
        self.kind, self.texts = kind, texts
        self.done = threading.Event()
        self.abandoned = False
        self.reply: Reply = ({"status": "failed"}, b"")


class Runner:
    """The only thread that uses the model."""

    def __init__(self, model: Model, queue_size: int, wait_s: float) -> None:
        self._model = model
        self._queue: queue.PriorityQueue[tuple[int, int, Job]] = queue.PriorityQueue(queue_size)
        self._order = itertools.count()
        self._wait_s = wait_s
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, kind: str, texts: list[str]) -> Reply:
        job = Job(kind, texts)
        try:
            self._queue.put_nowait((0 if kind == "query" else 1, next(self._order), job))
        except queue.Full:
            return {"status": "busy"}, b""
        if not job.done.wait(self._wait_s):
            job.abandoned = True
            return {"status": "busy"}, b""
        return job.reply

    def _loop(self) -> None:
        while True:
            job = self._queue.get()[2]
            if job.abandoned:
                continue
            started = time.monotonic()
            try:
                job.reply = self._model.embed(job.kind, job.texts)
            except RefusedError as exc:
                job.reply = {"status": exc.status}, b""
            except Exception as exc:
                # Type only: messages of the model runtime can quote their input.
                log("embed_failed", error=type(exc).__name__)
            log(
                "embed",
                kind=job.kind,
                texts=len(job.texts),
                status=job.reply[0]["status"],
                ms=round((time.monotonic() - started) * 1000),
            )
            job.done.set()


def parse_request(raw: bytes) -> tuple[str, list[str]] | None:
    """(kind, texts), or None for a health request. Raises RefusedError."""
    try:
        request = json.loads(raw)
    except (ValueError, RecursionError):
        raise RefusedError("refused") from None
    if request == {"op": "health"}:
        return None
    if not isinstance(request, dict) or set(request) != {"op", "kind", "texts"}:
        raise RefusedError("refused")
    kind, texts = request["kind"], request["texts"]
    if (
        request["op"] != "embed"
        or kind not in ("document", "query")
        or not isinstance(texts, list)
        or not 1 <= len(texts) <= MAX_TEXTS
        or not all(isinstance(t, str) and t.strip() and len(t) <= MAX_CHARS for t in texts)
    ):
        raise RefusedError("refused")
    try:
        "".join(texts).encode()
    except UnicodeEncodeError:  # lone surrogates
        raise RefusedError("refused") from None
    return kind, texts


def _receive(conn: socket.socket, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        conn.settimeout(max(0.001, deadline - time.monotonic()))
        block = conn.recv(min(1 << 16, size - len(data)))
        if not block or time.monotonic() > deadline:
            raise RefusedError("refused")
        data += block
    return bytes(data)


def peer_uid(conn: socket.socket) -> int:
    creds = conn.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, 12)
    return int(struct.unpack("3i", creds)[1])


class Server:
    def __init__(self, runner: Runner, entry: CatalogEntry, clients: set[int]) -> None:
        self._runner, self._entry, self._clients = runner, entry, clients
        self._slots = threading.BoundedSemaphore(32)

    def _reply(self, conn: socket.socket) -> Reply:
        try:
            deadline = time.monotonic() + READ_TIMEOUT_S
            size = _LENGTH.unpack(_receive(conn, _LENGTH.size, deadline))[0]
            if size > MAX_REQUEST:
                raise RefusedError("refused")
            request = parse_request(_receive(conn, size, deadline))
        except RefusedError as exc:
            return {"status": exc.status}, b""
        if request is None:
            return {"status": "ok", "spec": dataclasses.asdict(self._entry.spec)}, b""
        return self._runner.submit(*request)

    def handle(self, conn: socket.socket) -> None:
        try:
            with conn, contextlib.suppress(OSError):
                uid = peer_uid(conn)
                if uid != os.getuid() and uid not in self._clients:
                    log("wrong_client")
                    return
                head, body = self._reply(conn)
                conn.settimeout(READ_TIMEOUT_S)
                conn.sendall(json.dumps(head).encode() + b"\n" + body)
        finally:
            self._slots.release()

    def serve(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            path.chmod(0o660)
            server.listen(32)
            log("embedder_ready", model=self._entry.spec.model_id)
            while True:
                conn, _ = server.accept()
                if not self._slots.acquire(blocking=False):
                    conn.close()
                    continue
                threading.Thread(target=self.handle, args=(conn,), daemon=True).start()


def healthcheck(path: str) -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(4)
        conn.connect(path)
        message = b'{"op": "health"}'
        conn.sendall(_LENGTH.pack(len(message)) + message)
        return 0 if conn.recv(4096).startswith(b'{"status": "ok"') else 1


def main() -> None:
    env = os.environ
    path = env.get("EMBEDDER_SOCKET", DEFAULT_SOCKET)
    if sys.argv[1:] == ["--healthcheck"]:
        raise SystemExit(healthcheck(path))
    entry = CATALOG[env.get("EMBEDDER_MODEL", "me5-small")]
    spec = entry.spec
    folder = Path(env.get("EMBEDDER_MODELS", "/models"))
    folder = folder / spec.model_id.replace("/", "--") / spec.model_revision
    model = Model(entry, folder, int(env.get("EMBEDDER_THREADS", "2")))
    runner = Runner(
        model,
        int(env.get("EMBEDDER_QUEUE", "16")),
        float(env.get("EMBEDDER_WAIT_S", "50")),
    )
    clients = {int(uid) for uid in env.get("EMBEDDER_CLIENT_UIDS", "10001,10006").split(",")}
    Server(runner, entry, clients).serve(Path(path))


if __name__ == "__main__":
    main()
