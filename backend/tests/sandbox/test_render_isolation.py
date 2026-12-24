"""The page renderer against its real Linux container: every attack of the PDF probe suite, plus
hostile pages and missing fonts (``bash backend/scripts/run_sandbox_tests.sh``).

``render-client`` stands in for the ingestion worker and uses the real client code.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests import pdf_fixtures as fx
from tests import render_fixtures as rx
from tests.sandbox.test_isolation import HOST_PATHS, SECRETS, _ip, attack, docker

pytestmark = pytest.mark.sandbox

HERE = Path(__file__).parent
SOCKET = "/run/patramiq-render/render.sock"
IMAGE = "patramiq-pdf-render:sandbox"

_CLIENT = """
import asyncio, base64, json, os, sys
from pathlib import Path
from app.services.documents.rendering import PageRenderError, render_page

async def one(i, job):
    path = f"/tmp/page-{i}.pdf"
    with open(path, "wb") as f:
        f.write(base64.b64decode(job["pdf"]) + b"\\n" * job["padding"])
    fd = os.open(path, os.O_RDONLY)
    os.unlink(path)
    try:
        r = await render_page(fd, job["page"], socket_path=Path(sys.argv[1]), timeout_s=90)
        return {"png": base64.b64encode(r.png).decode(), "fonts": r.substituted_fonts,
                "images": r.unreadable_images}
    except PageRenderError as e:
        return {"error": e.code, "retryable": e.retryable}
    finally:
        os.close(fd)

async def main():
    jobs = json.load(sys.stdin)
    return await asyncio.gather(*(one(i, j) for i, j in enumerate(jobs)))

print(json.dumps(asyncio.run(main())))
"""


class Page:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.error: str | None = reply.get("error")
        self.retryable: bool | None = reply.get("retryable")
        self.fonts: int | None = reply.get("fonts")
        self.images: int | None = reply.get("images")
        self.png = base64.b64decode(reply.get("png", ""))
        self.width, self.height, self.rgb = rx.decode_png(self.png) if self.png else (0, 0, b"")

    @property
    def ink(self) -> int:
        return sum(v < 128 for v in self.rgb[::3])


def render(*pdfs: bytes, page: int = 1, padding: int = 0) -> list[Page]:
    """Render the same page of several PDFs at the same time."""
    jobs = [{"pdf": base64.b64encode(p).decode(), "page": page, "padding": padding} for p in pdfs]
    out = docker(
        "compose", "exec", "-T", "render-client", "python", "-c", _CLIENT, SOCKET,
        stdin=json.dumps(jobs),
    )  # fmt: skip
    return [Page(r) for r in json.loads(out)]


# ---------------------------------------------------------------- container boundary --


@pytest.fixture(scope="module")
def facts() -> dict[str, dict[str, Any]]:
    args = {
        "secret_paths": SECRETS,
        "host_paths": HOST_PATHS,
        "targets": [
            ["postgres", 5432], [_ip("postgres"), 5432],
            ["qdrant", 6333], [_ip("qdrant"), 6333],
            ["1.1.1.1", 443],
        ],
    }  # fmt: skip
    return {s: attack(s, "container", args) for s in ("pdf-render", "api")}


def _inspect(service: str) -> dict[str, Any]:
    cid = docker("compose", "ps", "-q", service).strip()
    return json.loads(docker("inspect", cid))[0]


def test_no_secrets_storage_or_host_paths(facts: dict[str, Any]) -> None:
    api, renderer = facts["api"], facts["pdf-render"]
    assert set(api["secrets"].values()) == {"ok"} and api["storage"] == "ok"  # positive control
    assert set(renderer["secrets"].values()) == {"FileNotFoundError:2"}
    assert renderer["storage"] == "FileNotFoundError:2"
    env = renderer["env"]
    assert not [e for e in env if e.startswith("PATRAMIQ") or "PASS" in e or "SECRET" in e], env
    assert api["host_paths"]["/etc/patramiq/ca.crt"]  # positive control
    assert not any(renderer["host_paths"].values())
    assert not renderer["app_code"]


def test_no_network(facts: dict[str, Any]) -> None:
    assert set(facts["api"]["connect"].values()) == {"ok"}  # positive control
    assert "ok" not in facts["pdf-render"]["connect"].values()
    assert _inspect("pdf-render")["HostConfig"]["NetworkMode"] == "none"
    assert not [i for i in facts["pdf-render"]["interfaces"] if i.startswith(("eth", "en"))]


def test_least_privilege(facts: dict[str, Any]) -> None:
    renderer = facts["pdf-render"]
    assert renderer["uid"] == 10004
    assert int(renderer["cap_eff"], 16) == 0 and int(renderer["cap_bnd"], 16) == 0
    assert renderer["no_new_privs"] == "1"
    assert renderer["seccomp"] == "2"
    assert renderer["write_root"] == "OSError:30"


def test_only_the_worker_stand_in_shares_the_socket() -> None:
    def mounts(service: str) -> list[tuple[str, str, bool]]:
        found = _inspect(service)["Mounts"]
        return [(m["Type"], m["Destination"], m["RW"]) for m in found]

    folder = "/run/patramiq-render"
    assert mounts("pdf-render") == [("volume", folder, True)]
    assert mounts("render-client") == [("volume", folder, False)]
    for service in ("api", "pdf-probe"):
        assert folder not in [m[1] for m in mounts(service)]


def test_process_count_is_capped() -> None:
    result = attack("pdf-render", "forkbomb", {"attempts": 100})
    assert result["error"] == "BlockingIOError"
    assert result["spawned"] < 32


# ---------------------------------------------------------------- per-page process ----


def test_renderer_is_locked_down_before_it_touches_the_pdf() -> None:
    results = attack("pdf-render", "render_child")
    assert results.pop("control_allowed_work") == 0  # the filter does not kill everything
    assert results.pop("write_input") == 42  # refused: descriptor is read-only
    assert len(results) >= 13
    assert {k: v for k, v in results.items() if v != "SIGSYS"} == {}


# ---------------------------------------------------------------- supervisor ----------

PROTOCOL = {"socket": SOCKET, "message": "R\0\0\0\1"}


def test_supervisor_accepts_only_one_read_only_regular_file() -> None:
    r = attack("render-client", "protocol", PROTOCOL)
    assert json.loads(r.pop("read_only_file"))["status"] == "malformed"  # reached the parser
    assert r.pop("remove_socket") == "OSError:30"  # the client's mount is read-only
    assert {k: json.loads(v)["status"] for k, v in r.items()} == dict.fromkeys(r, "refused")


@pytest.mark.parametrize("message", ["P", "R", "R\0\0\0", "R\0\0\0\1\1", "H"])
def test_supervisor_refuses_other_messages(message: str) -> None:
    r = attack("render-client", "protocol", {**PROTOCOL, "message": message})
    assert json.loads(r["read_only_file"])["status"] == "refused"


def test_supervisor_ignores_other_users() -> None:
    r = attack("render-client", "protocol", PROTOCOL, user="10003:10001")
    r.pop("remove_socket")
    assert set(r.values()) == {""}


def test_hostile_child_cannot_take_down_or_spoof_the_service() -> None:
    name = f"patramiq-sandbox-fake-{uuid.uuid4().hex[:8]}"
    docker(
        "run", "-d", "--rm", "--name", name, "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m",
        "--tmpfs", "/run/patramiq-render:uid=10004,mode=0700", "--tmpfs", "/tmp:mode=1777",  # noqa: S108
        "-e", "RENDER_CLIENT_UID=10004", "-e", "RENDER_TIMEOUT_S=3",
        "-e", "RENDER_QUEUE_S=1",
        "-v", f"{HERE / 'fake_render.py'}:/opt/render/pdf_render.py:ro", IMAGE,
    )  # fmt: skip
    kinds = [
        "crash", "flood", "huge_size", "over_limit", "too_short", "too_long", "own_png",
        "error_with_data", "good_then_crash", "silent", "hang", "good",
    ]  # fmt: skip
    try:
        ready = f"import os,time\nwhile not os.path.exists({SOCKET!r}): time.sleep(.1)"
        docker("exec", name, "python", "-I", "-c", ready)
        out = docker(
            "exec", "-i", name, "python", "-I", "-", "fake_render",
            json.dumps({"kinds": kinds, "socket": SOCKET}),
            stdin=(HERE / "attacks.py").read_text(),
        )  # fmt: skip
        r = json.loads(out)
    finally:
        docker("rm", "-f", name, check=False)
    good, size = r.pop("good")
    assert (good["status"], good["substituted_fonts"], good["bytes"]) == ("ok", 3, size)
    assert good["unreadable_images"] == 4
    assert r.pop("hang") == [{"status": "timeout"}, 0]
    assert r.pop("while_full") == [{"status": "busy"}, 0]
    assert r.pop("after") == [good, size]
    assert r == {kind: [{"status": "failed"}, 0] for kind in kinds[:-2]}


# ---------------------------------------------------------------- rendering -----------


def test_renders_the_requested_page_in_colour() -> None:
    pdf = rx.colour_pages(b"1 0 0", b"0 0 1")
    (red,), (blue,), (none,) = render(pdf), render(pdf, page=2), render(pdf, page=3)
    assert (red.width, red.height) == (277, 277)
    assert set(zip(*[iter(red.rgb)] * 3, strict=True)) == {(255, 0, 0)}
    assert set(zip(*[iter(blue.rgb)] * 3, strict=True)) == {(0, 0, 255)}
    assert (none.error, none.retryable) == ("page_missing", False)


def test_same_page_gives_the_same_bytes() -> None:
    a, b = render(rx.standard_font_pdf(), rx.standard_font_pdf())
    assert a.png == b.png and (a.width, a.height) == (1700, 2200)


@pytest.mark.parametrize(
    ("box", "size"),
    [
        (b"0 0 14400 14400", (2449, 2449)),
        (b"0 0 200000 200000", (2449, 2449)),
        (b"0 0 14400 10", (2500, 1)),
    ],
)
def test_oversized_pages_are_scaled_down(box: bytes, size: tuple[int, int]) -> None:
    (page,) = render(rx.page_pdf(b"1 0 0 rg 0 0 99999 99999 re f", box=box))
    assert (page.width, page.height) == size


def test_missing_standard_fonts() -> None:
    names = [b"Helvetica", b"Times-Roman", b"Courier", b"Arial"]
    for name, page in zip(names, render(*map(rx.standard_font_pdf, names)), strict=True):
        assert page.error is None and page.ink > 3000, name
        assert page.fonts == 0, name


def test_missing_hindi_fonts_are_drawn_and_reported() -> None:
    pages = render(
        rx.missing_font_pdf(name=b"Mangal", flags=4),
        rx.missing_font_pdf(name=b"Mangal", flags=32),
        rx.missing_font_pdf(name=b"Calibri", flags=32),
        rx.missing_font_pdf(name=b"ArialUnicodeMS", flags=32),
        rx.missing_font_pdf(text="Leave 12", name=b"Calibri", flags=32),
    )
    assert [(p.error, p.fonts) for p in pages] == [(None, 1)] * 5
    assert all(p.ink > 3000 for p in pages), [p.ink for p in pages]
    # Letters the fallback font lacks stay blank, but the count still reports the problem.
    (chinese,) = render(rx.missing_font_pdf(text="文件", name=b"SimSun"))
    assert (chinese.error, chinese.fonts) == (None, 1)


@pytest.mark.parametrize("stored", [True, False])
def test_filled_form_fields_are_visible(stored: bool) -> None:
    (page,) = render(rx.form_pdf(stored_appearance=stored))
    assert page.ink > 1000


def test_scans_are_rendered_and_unreadable_images_are_reported() -> None:
    a3_600_dpi = rx.scan_pdf(7016, 9921)
    for page in render(a3_600_dpi, rx.scan_pdf(2480, 3508, nested=True)):
        assert (page.error, page.images) == (None, 0)
        assert page.ink == page.width * page.height
    jpeg = b"/Width 64 /Height 64 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"
    broken = render(rx.image_pdf(b"\xff\xd8x", jpeg), rx.image_pdf(b"x", jpeg, nested=True))
    assert [(p.error, p.images, p.ink) for p in broken] == [(None, 1, 0)] * 2


def test_unusable_documents() -> None:
    pages = render(
        fx.encrypted_pdf(),
        fx.encrypted_pdf_empty_password(),
        fx.truncated_pdf(),
        fx.garbage_after_header(),
    )
    assert [(p.error, p.retryable) for p in pages] == [
        ("pdf_encrypted", False),
        ("pdf_encrypted", False),
        ("pdf_malformed", False),
        ("pdf_malformed", False),
    ]


def test_largest_accepted_file() -> None:
    pdf = rx.standard_font_pdf()
    limit = 50 * 1024 * 1024
    (page,) = render(pdf, padding=limit - len(pdf))
    assert page.error is None and page.ink > 3000
    (page,) = render(pdf, padding=limit - len(pdf) + 1)
    assert (page.error, page.retryable) == ("renderer_unavailable", True)


def test_resource_bombs_fail_alone() -> None:
    """Two bombs fill both slots; a normal page waits, then renders."""
    start = time.monotonic()
    form, image, normal = render(rx.form_bomb(), rx.image_bomb(), rx.standard_font_pdf())
    assert form.error in ("render_failed", "render_timeout")
    assert image.error or image.images == 1  # never a silent blank page
    assert normal.error is None and normal.ink > 3000
    assert time.monotonic() - start < 80
    state = _inspect("pdf-render")
    assert state["RestartCount"] == 0 and state["State"]["OOMKilled"] is False


def test_fails_closed_when_the_service_is_down() -> None:
    docker("compose", "stop", "-t", "2", "pdf-render")
    try:
        (page,) = render(rx.standard_font_pdf())
        assert (page.error, page.retryable) == ("renderer_unavailable", True)
    finally:
        docker("compose", "up", "-d", "--no-deps", "--no-build", "--wait", "pdf-render")
    (page,) = render(rx.standard_font_pdf())
    assert page.error is None
