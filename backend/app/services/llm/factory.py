"""Chooses the provider the API is configured for."""

from __future__ import annotations

import logging

from app.config import Settings
from app.services.llm.anthropic_provider import AnthropicProvider
from app.services.llm.base import LLMProvider
from app.services.llm.fake import FakeLLMProvider
from app.services.llm.patram_provider import PatramProvider

logger = logging.getLogger("patramiq.llm")


def build_llm(settings: Settings) -> LLMProvider | None:
    """None without a key: everything but answering works. Staging and production need one."""
    if settings.llm_provider == "fake":
        logger.warning("fake_llm_active: answers are meaningless")
        return FakeLLMProvider()
    if settings.llm_provider == "patram":
        return PatramProvider(
            settings.patram_socket,
            max_tokens=settings.llm_max_tokens,
            timeout_s=settings.llm_timeout_s,
        )
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value().strip():
        logger.warning("llm_not_configured: questions cannot be answered")
        return None
    return AnthropicProvider(
        key,
        settings.llm_model,
        effort=settings.llm_effort,
        max_tokens=settings.llm_max_tokens,
        timeout_s=settings.llm_timeout_s,
        fallback=settings.llm_refusal_fallback,
    )
