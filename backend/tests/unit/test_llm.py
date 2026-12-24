"""The Anthropic provider against a fake HTTP transport: the real SDK, no network."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from app.services.llm.anthropic_provider import FALLBACK_BETA, AnthropicProvider
from app.services.llm.base import LLMError, LLMRequest
from app.services.llm.fake import FakeLLMProvider

KEY, CANARY = "test-key-canary", "CANARY गोपनीय text"
REQUEST = LLMRequest("rules", json.dumps({"evidence": [{"id": "E1", "text": CANARY}]}))
DRAFT = {"status": "answered", "claims": [{"text": CANARY, "support": []}]}


def message(text: str | None = None, stop: str = "end_turn", **usage: Any) -> dict[str, Any]:
    body = json.dumps(DRAFT) if text is None else text
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": body},
        ],
        "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20, **usage},
    }  # fmt: skip


def provider(handler: Callable[[httpx2.Request], httpx2.Response], **kw: Any) -> AnthropicProvider:
    client = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    options: dict[str, Any] = {
        "effort": "medium", "max_tokens": 8000, "timeout_s": 5, "fallback": True, **kw,
    }  # fmt: skip
    return AnthropicProvider(SecretStr(KEY), "claude-opus-5-6", http_client=client, **options)


async def test_the_request_is_exactly_what_was_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.test")
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=message())

    result = await provider(handler).generate(REQUEST)
    assert result.draft.claims[0].text == CANARY
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    body = json.loads(seen[0].content)
    assert seen[0].url.host == "api.anthropic.com" and any(
        KEY in v for v in seen[0].headers.values()
    )
    assert FALLBACK_BETA in seen[0].headers["anthropic-beta"]
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config", "fallbacks"}
    assert body["model"] == "claude-opus-5-6" and body["output_config"]["effort"] == "medium"
    assert body["messages"] == [{"role": "user", "content": REQUEST.content}]

    await provider(handler, fallback=False).generate(REQUEST)
    assert "fallbacks" not in json.loads(seen[1].content)
    assert FALLBACK_BETA not in seen[1].headers.get("anthropic-beta", "")


@pytest.mark.parametrize(
    ("stop", "text", "code"),
    [
        ("refusal", "", "llm_refused"),
        ("max_tokens", '{"status": "answ', "llm_truncated"),
        ("schema_enforcement_failed", None, "llm_invalid_output"),
        ("something_new", None, "llm_invalid_output"),  # even if the text looks right
        ("end_turn", "", "llm_invalid_output"),
        ("end_turn", f'{{"status": "{CANARY}"}}', "llm_invalid_output"),
        ("end_turn", '{"status": "answered", "claims": [], "x": 1}', "llm_invalid_output"),
    ],
)
async def test_only_a_normal_and_valid_end_is_used(
    stop: str, text: str | None, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    llm = provider(lambda _: httpx2.Response(200, json=message(text, stop)))
    with pytest.raises(LLMError) as e:
        await llm.generate(REQUEST)
    assert (e.value.code, e.value.input_tokens, e.value.output_tokens) == (code, 100, 20)
    assert "CANARY" not in caplog.text + repr(e.value) and e.value.__cause__ is None


@pytest.mark.parametrize(
    ("status", "code", "calls", "used"),
    [
        (400, "llm_misconfigured", 1, 0), (401, "llm_misconfigured", 1, 0),
        (404, "llm_misconfigured", 1, 0), (429, "llm_rate_limited", 2, 0),
        (500, "llm_unavailable", 2, None), (529, "llm_unavailable", 2, None),
    ],
)  # fmt: skip
async def test_errors_are_mapped_and_quote_nothing(
    status: int, code: str, calls: int, used: int | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        error = {"type": "error", "error": {"type": "x", "message": f"{CANARY} {KEY}"}}
        return httpx2.Response(status, json=error, headers={"retry-after": "0"})

    with pytest.raises(LLMError) as e:
        await provider(handler).generate(REQUEST)
    assert (e.value.code, e.value.input_tokens) == (code, used) and len(seen) == calls
    logged = " ".join(str(r.__dict__) for r in caplog.records)
    assert "llm_failed" in logged and "CANARY" not in logged and KEY not in logged
    assert "CANARY" not in str(e.value) and KEY not in repr(vars(e.value))


async def test_timeout() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError) as e:
        await provider(handler).generate(REQUEST)
    assert (e.value.code, e.value.input_tokens) == ("llm_timeout", None)


async def test_every_attempt_is_counted() -> None:
    part = {
        "input_tokens": 100, "output_tokens": 5, "cache_creation_input_tokens": 1,
        "cache_read_input_tokens": 2, "model": "claude-opus-5-6",
    }  # fmt: skip
    usage = {"iterations": [{"type": "message", **part}, {"type": "fallback_message", **part}]}
    llm = provider(lambda _: httpx2.Response(200, json=message(**usage)))
    result = await llm.generate(REQUEST)
    assert (result.input_tokens, result.output_tokens) == (206, 10)


async def test_check_generates_nothing() -> None:
    paths = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append((request.method, request.url.path))
        return httpx2.Response(401, json={"error": {"type": "authentication_error"}})

    with pytest.raises(LLMError, match="llm_misconfigured"):
        await provider(handler).check()
    assert paths == [("GET", "/v1/models/claude-opus-5-6")]


async def test_fake_provider_quotes_the_first_passage() -> None:
    content = json.dumps({"evidence": [{"id": "E1", "text": "Hi.\n\nLeave is 12 days. More."}]})
    result = await FakeLLMProvider().generate(LLMRequest("", content))
    assert result.draft.claims[0].support[0].quote == "Leave is 12 days."
