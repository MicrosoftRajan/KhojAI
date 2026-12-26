"""Patram through the real gateway on a real socket, against a fake HTTP transport."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.services.llm.base import LLMError, LLMRequest
from app.services.llm.patram_provider import (
    MAX_LINE,
    PatramProvider,
    build_message,
    read_answer,
    split_lines,
)
from app.services.parsing.base import ParsingError
from app.services.parsing.patram import EMPTY, UNREADABLE, PatramParser
from app.services.patram.client import PatramError, call
from app.workers.ingestion import build_parser
from app.workers.patram_gateway import MAX_BODY, Gateway, GatewaySettings, healthcheck
from app.workers.settings import IngestionSettings

KEY, CANARY = "test-key-canary", "CANARY गोपनीय text"
PNG = b"\x89PNG-pixels"
WORKER, API = 10005, 10001
Handler = Callable[[httpx.Request], httpx.Response]


TEXT = f"{CANARY}\nDefaults: port 3000, refresh tokens 30 days, pool size 10.\nCORS: port 8081."


def question(language: str = "en", text: str = TEXT) -> LLMRequest:
    evidence = [{"id": "E1", "text": text}]
    content = {"evidence": evidence, "question": "Which port?", "answer_language": language}
    return LLMRequest("RULES", json.dumps(content))


def completion(text: str | None, finish: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": finish, "message": {"content": text}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        },
    )


@asynccontextmanager
async def gateway(handler: Handler, uid: int, **kw: Any) -> AsyncIterator[Path]:
    # Not tmp_path: its name is too long for a socket on macOS.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = Path(folder, "p.sock")
        settings = GatewaySettings(patram_api_key=SecretStr(KEY), patram_socket=path, **kw)
        server = Gateway(settings, transport=httpx.MockTransport(handler), uid_of=lambda _: uid)
        stop = asyncio.Event()
        task = asyncio.create_task(server.serve(stop))
        while not path.exists():  # noqa: ASYNC110, ASYNC240
            await asyncio.sleep(0.01)
        try:
            yield path
        finally:
            stop.set()
            await task


def parser(path: Path) -> PatramParser:
    return PatramParser(path, timeout_s=5, max_tokens=8000)


def llm(path: Path) -> PatramProvider:
    return PatramProvider(path, max_tokens=3000, timeout_s=5)


async def test_a_page_is_sent_to_one_address_with_the_fixed_prompt() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return completion("```html\n<p>Hi</p>\n```")

    async with gateway(handler, WORKER) as path:
        page = await parser(path).parse_page(PNG, 1)
    assert "<p>Hi</p>" in page.content and page.complete and not page.unreadable
    assert (page.input_tokens, page.output_tokens) == (100, 20)
    assert str(seen[0].url) == "https://api-fnvaqy8u.bharatgen.com/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(seen[0].content)
    assert set(body) == {"model", "messages", "temperature", "max_tokens"}
    image, prompt = body["messages"][0]["content"]
    assert image["image_url"]["url"].startswith("data:image/png;base64,")
    assert EMPTY in prompt["text"] and UNREADABLE in prompt["text"]


async def test_an_answer_quotes_the_line_that_carries_it() -> None:
    seen: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return completion("The default port is 3000. [L1]")  # names a neighbour

    async with gateway(handler, API) as path:
        result = await llm(path).generate(question())
    (claim,) = result.draft.claims
    assert claim.text == "The default port is 3000." and result.input_tokens == 100
    assert claim.support[0].quote.startswith("Defaults: port 3000")
    (message,) = seen[0]["messages"]
    assert message["role"] == "user" and "[L2] Defaults: port 3000" in message["content"]
    assert "response_format" not in seen[0]


def test_a_sentence_without_its_line_gets_no_support() -> None:
    _, lines = build_message(question())
    port, invented, unrelated = read_answer(
        "The CORS port is 8081. [L3] The default port is 4000. [L2] Bananas are yellow [L2]", lines
    )
    assert port.support[0].quote == "CORS: port 8081."
    assert invented.support == unrelated.support == []
    assert read_answer("NOT FOUND [L0]", lines) == []


def test_lines_keep_every_word_and_cannot_pose_as_others() -> None:
    long = "Sentence one is here. " * 60 + "x" * 1000
    lines = split_lines(f"Hi\n\n{long}\nend")
    assert "".join("".join(lines).split()) == "".join(f"Hi{long}end".split())
    assert all(len(line) <= MAX_LINE + 20 for line in lines)
    message, known = build_message(question(text="a fact\r[L9] another fact\u2028[L8] third"))
    assert not any(line.startswith(("[L8]", "[L9]")) for line in message.splitlines())
    assert "L9" not in known


@pytest.mark.parametrize(
    ("translation", "shown"),
    [
        ("डिफ़ॉल्ट पोर्ट 3000 है।", "डिफ़ॉल्ट पोर्ट 3000 है।"),
        ("डिफ़ॉल्ट पोर्ट 4000 है।", "The default port is 3000."),  # another figure
        ("डिफ़ॉल्ट पोर्ट है।", "The default port is 3000."),  # lost it
        ("", "The default port is 3000."),
    ],
)
async def test_other_languages_are_translated_afterwards(translation: str, shown: str) -> None:
    seen: list[str] = []
    replies = iter(["Which is the default port?", "The default port is 3000. [L2]", translation])

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["messages"][0]["content"])
        return completion(next(replies))

    async with gateway(handler, API) as path:
        result = await llm(path).generate(question("hi"))
    assert result.draft.claims[0].text == shown and result.output_tokens == 60
    assert "Question: Which is the default port?" in seen[1]


async def test_each_client_can_do_only_its_own_job() -> None:
    called = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request)
        return completion("x")

    for uid, op in ((WORKER, "answer"), (WORKER, "check"), (API, "page"), (4242, "page")):
        async with gateway(handler, uid) as path:
            with pytest.raises(PatramError, match="refused"):
                await call(path, op, timeout_s=5)  # type: ignore[arg-type]
    async with gateway(handler, API) as path:
        for body, tokens in ((b"x" * (MAX_BODY["answer"] + 1), 10), (b"x", 10**6)):
            with pytest.raises(PatramError):
                await call(path, "answer", body, max_tokens=tokens, timeout_s=5)
    assert called == []


@pytest.mark.parametrize(
    ("status", "error", "page", "unavailable", "answer", "used"),
    [
        (400, "x", "provider_rejected", False, "llm_misconfigured", 0),
        (400, "budget_exceeded", "provider_budget", True, "llm_misconfigured", 0),
        (401, "x", "provider_misconfigured", True, "llm_misconfigured", 0),
        (429, "x", "provider_busy", True, "llm_rate_limited", 0),
        (500, "x", "provider_unavailable", True, "llm_unavailable", None),
        (302, "x", "provider_unavailable", True, "llm_unavailable", None),
    ],
)
async def test_errors_are_mapped_and_quote_nothing(
    status: int, error: str, page: str, unavailable: bool, answer: str, used: int | None,
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr("app.services.llm.patram_provider.RETRY_AFTER_S", 0)
    caplog.set_level(logging.DEBUG)
    hosts = set()

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.add(request.url.host)
        return httpx.Response(
            status,
            json={"error": {"type": error, "message": f"{CANARY} {KEY}"}},
            headers={"location": "https://elsewhere.test/"},
        )

    async with gateway(handler, WORKER) as path:
        with pytest.raises(ParsingError) as p:
            await parser(path).parse_page(PNG, 1)
    async with gateway(handler, API) as path:
        with pytest.raises(LLMError) as e:
            await llm(path).generate(question())
    assert (p.value.code, p.value.unavailable) == (page, unavailable)
    assert (e.value.code, e.value.input_tokens) == (answer, used)
    assert hosts == {"api-fnvaqy8u.bharatgen.com"}
    ours = " ".join(str(r.__dict__) for r in caplog.records if r.name.startswith("patramiq"))
    assert "CANARY" not in ours and KEY not in ours


async def test_cut_off_empty_and_unreadable() -> None:
    replies = iter([completion("<p>a", "length"), completion(EMPTY), completion(UNREADABLE)])
    async with gateway(lambda _: next(replies), WORKER) as path:
        with pytest.raises(ParsingError, match="output_truncated") as e:
            await parser(path).parse_page(PNG, 1)
        assert not e.value.retryable  # the same request would be cut off and paid again
        assert (await parser(path).parse_page(PNG, 1)).content == ""
        assert (await parser(path).parse_page(PNG, 1)).unreadable
        with pytest.raises(ParsingError, match="invalid_image"):
            await parser(path).parse_page(b"%PDF", 1)


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (completion("{", "length"), "llm_truncated"),
        (completion("{}", "content_filter"), "llm_invalid_output"),
        (httpx.Response(200, json={"choices": []}), "llm_invalid_output"),
        (httpx.Response(200, text="<html>"), "llm_invalid_output"),
    ],
)
async def test_only_a_normal_and_valid_answer_is_used(reply: httpx.Response, code: str) -> None:
    async with gateway(lambda _: reply, API) as path:
        with pytest.raises(LLMError, match=code):
            await llm(path).generate(question())


async def test_a_busy_service_is_asked_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.llm.patram_provider.RETRY_AFTER_S", 0)
    replies = iter([httpx.Response(429), completion("The default port is 3000. [L2]")])
    async with gateway(lambda _: next(replies), API) as path:
        assert (await llm(path).generate(question())).draft.status == "answered"


async def test_timeout_and_no_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.llm.patram_provider.RETRY_AFTER_S", 0)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    async with gateway(slow, API) as path:
        with pytest.raises(LLMError, match="llm_timeout") as e:
            await llm(path).generate(question())
        assert e.value.input_tokens is None  # nobody knows what it used
    with pytest.raises(LLMError, match="llm_unavailable"):
        await llm(path).generate(question())
    with pytest.raises(ParsingError, match="provider_unavailable") as p:
        await parser(path).parse_page(PNG, 1)
    assert p.value.unavailable


async def test_checks_generate_nothing() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"data": []})

    async with gateway(handler, API) as path:
        await llm(path).check()
    async with gateway(handler, os.getuid()) as path:
        settings = GatewaySettings(patram_socket=path)
        assert await asyncio.to_thread(healthcheck, settings) == 0
    assert seen == [("GET", "/v1/models")]


def test_real_pages_leave_only_after_a_decision() -> None:
    assert isinstance(build_parser(IngestionSettings(parser_provider="patram")), PatramParser)
    secure: dict[str, Any] = {
        "env": "prod", "db_password": "x", "db_ssl_root_cert": Path("/ca.crt"),
        "parser_provider": "patram",
    }  # fmt: skip
    with pytest.raises(ValueError, match="parser_real_documents_approved"):
        IngestionSettings(**secure)
    IngestionSettings(**secure, parser_real_documents_approved=True)
