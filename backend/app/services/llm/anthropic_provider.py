"""Claude through the official SDK: one non-streaming call with a JSON schema and no tools."""

from __future__ import annotations

import logging
from typing import Any, Literal

import anthropic
from anthropic.types.beta import BetaMessage, BetaOutputConfigParam
from pydantic import SecretStr, ValidationError

from app.services.llm.base import Draft, LLMError, LLMRequest, LLMResult, LLMSpec

logger = logging.getLogger("patramiq.llm")

BASE_URL = "https://api.anthropic.com"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
RETRIES = 1

# At debug level the SDK logs whole requests, and ANTHROPIC_LOG can turn that on.
logging.getLogger("anthropic").setLevel(logging.WARNING)


def _object(**properties: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


# Written out, not generated, because the API accepts only a part of JSON Schema.
SCHEMA = _object(
    status={"type": "string", "enum": ["answered", "not_found", "conflict"]},
    claims={
        "type": "array",
        "items": _object(
            text={"type": "string"},
            support={
                "type": "array",
                "items": _object(evidence_id={"type": "string"}, quote={"type": "string"}),
            },
        ),
    },
)

_STOPPED = {
    "refusal": "llm_refused",
    "max_tokens": "llm_truncated",
    "model_context_window_exceeded": "llm_truncated",
}


def _code(exc: anthropic.AnthropicError) -> str:
    if isinstance(exc, anthropic.APITimeoutError):
        return "llm_timeout"
    if isinstance(exc, anthropic.RateLimitError):
        return "llm_rate_limited"
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code in (400, 401, 402, 403, 404):
        return "llm_misconfigured"  # needs an operator: key, billing, model or request
    return "llm_unavailable"


def _tokens(message: BetaMessage) -> tuple[int, int]:
    """Everything that was sampled, including a declined attempt before a fallback."""
    usage = message.usage
    parts: list[Any] = list(usage.iterations or []) or [usage]
    read = sum(
        p.input_tokens + (p.cache_creation_input_tokens or 0) + (p.cache_read_input_tokens or 0)
        for p in parts
    )
    return read, sum(p.output_tokens for p in parts)


class AnthropicProvider:
    def __init__(
        self,
        api_key: SecretStr,
        model: str,
        *,
        effort: Literal["low", "medium", "high", "xhigh", "max"],
        max_tokens: int,
        timeout_s: float,
        fallback: bool,
        http_client: Any = None,
    ) -> None:
        self._spec = LLMSpec("anthropic", model)
        self._max_tokens = max_tokens
        self._output: BetaOutputConfigParam = {
            "effort": effort,
            "format": {"type": "json_schema", "schema": SCHEMA},
        }
        self._fallback = fallback
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key.get_secret_value(),
            base_url=BASE_URL,  # not from the environment: documents go nowhere else
            timeout=timeout_s,
            max_retries=RETRIES,
            open_telemetry=False,
            http_client=http_client,
        )

    @property
    def spec(self) -> LLMSpec:
        return self._spec

    async def generate(self, request: LLMRequest) -> LLMResult:
        try:
            message = await self._client.beta.messages.create(
                model=self._spec.model_id,
                max_tokens=self._max_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.content}],
                output_config=self._output,
                # A declined request is run again on a model that Anthropic chooses.
                betas=[FALLBACK_BETA] if self._fallback else anthropic.omit,
                fallbacks="default" if self._fallback else anthropic.omit,
            )
        except anthropic.AnthropicError as exc:
            status = getattr(exc, "status_code", None)
            code = _code(exc)
            logger.warning("llm_failed", extra={"reason": code, "status": status})
            # A rejected request used nothing. After a timeout nobody knows.
            used = 0 if isinstance(status, int) and status < 500 else None
            raise LLMError(code, used, used) from None

        read, written = _tokens(message)
        # The schema is only guaranteed for a normal end, so this comes before parsing.
        if message.stop_reason != "end_turn":
            code = _STOPPED.get(str(message.stop_reason), "llm_invalid_output")
            logger.warning("llm_failed", extra={"reason": code, "stop": message.stop_reason})
            raise LLMError(code, read, written)
        texts = [block.text for block in message.content if block.type == "text"]
        try:
            draft = Draft.model_validate_json(texts[-1] if texts else "")
        except ValidationError:
            logger.warning("llm_failed", extra={"reason": "llm_invalid_output"})
            raise LLMError("llm_invalid_output", read, written) from None
        return LLMResult(draft, read, written)

    async def check(self) -> None:
        try:
            await self._client.models.retrieve(self._spec.model_id)
        except anthropic.AnthropicError as exc:
            raise LLMError(_code(exc), 0, 0) from None

    async def close(self) -> None:
        await self._client.close()
