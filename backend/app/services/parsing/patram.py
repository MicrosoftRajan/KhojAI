"""Reads page images with Patram 1.5, through the gateway. The gateway holds the prompt."""

from __future__ import annotations

from pathlib import Path

from app.services.parsing.base import ParserSpec, ParsingError, ProviderPage
from app.services.patram.client import PatramError, call

# Printed by the model alone on a page, as the gateway's prompt asks.
EMPTY, UNREADABLE = "[[EMPTY PAGE]]", "[[UNREADABLE PAGE]]"

# Anything else is the service itself, so other pages would fail as well.
_PAGE_ERRORS = {
    "timeout": ("provider_timeout", True),
    "invalid_reply": ("provider_invalid_reply", True),
    "rejected": ("provider_rejected", False),
}
_SERVICE_ERRORS = {
    "budget": "provider_budget",
    "rate_limited": "provider_busy",
    "busy": "provider_busy",
    "misconfigured": "provider_misconfigured",
}


class PatramParser:
    def __init__(self, socket_path: Path, *, timeout_s: float, max_tokens: int) -> None:
        self._socket = socket_path
        self._timeout_s = timeout_s
        self._max_tokens = max_tokens

    @property
    def spec(self) -> ParserSpec:
        return ParserSpec(provider="patram-api", model_revision="patram1.5-7B/html-1")

    async def parse_page(self, png: bytes, page_number: int) -> ProviderPage:
        if not png.startswith(b"\x89PNG"):
            raise ParsingError("invalid_image", retryable=False)
        try:
            done = await call(
                self._socket, "page", png, max_tokens=self._max_tokens, timeout_s=self._timeout_s
            )
        except PatramError as exc:
            if exc.code in _PAGE_ERRORS:
                code, retryable = _PAGE_ERRORS[exc.code]
                raise ParsingError(code, retryable=retryable) from None
            code = _SERVICE_ERRORS.get(exc.code, "provider_unavailable")
            raise ParsingError(code, retryable=True, unavailable=True) from None
        if not done.complete:
            # At temperature 0 another try is cut off at the same place, and costs the same.
            raise ParsingError("output_truncated", retryable=False)
        text = done.text.strip()
        return ProviderPage(
            "" if text in (EMPTY, UNREADABLE) else text,
            unreadable=text == UNREADABLE,
            input_tokens=done.input_tokens,
            output_tokens=done.output_tokens,
        )

    async def aclose(self) -> None:
        return None
