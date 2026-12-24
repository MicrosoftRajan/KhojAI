"""Answers a question from the documents of one workspace, or says that they do not answer it.

    member? -> limits -> retrieve -> choose evidence -> model -> verify -> still allowed? -> answer

Whatever cannot be verified is not shown. A failure is an error, never "not in your documents".
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.exceptions import (
    AppError,
    NotFoundError,
    RateLimitedError,
    ServiceUnavailableError,
)
from app.db.repositories import ask as repo
from app.db.repositories.search import ChunkOrigin, load_origins
from app.db.tenancy import tenant_transaction
from app.services.documents.service import DocumentService
from app.services.llm.base import LLMError, LLMProvider
from app.services.processing.service import Caller
from app.services.rag import context, prompt
from app.services.rag.query import Language, Question, QuestionError, prepare
from app.services.rag.retrieval import Retrieval, Retriever
from app.services.rag.verify import Place, Verified, locate, verify
from app.services.workspaces.service import WorkspaceService

logger = logging.getLogger("patramiq.rag")

# Reserved for the input. The evidence is limited in tokens of another model, which may count
# Hindi differently, so this is generous. The real number replaces it afterwards.
INPUT_RESERVE = 12_000


class AnswerUnavailableError(ServiceUnavailableError):
    code = "answer_unavailable"
    message = "The question could not be answered right now. Please try again."


class InvalidQuestionError(AppError):
    status_code = 422
    message = "The question is empty or too long."

    def __init__(self, code: str) -> None:
        super().__init__()
        self.code = code


@dataclass(frozen=True)
class Citation:
    id: int
    document_id: uuid.UUID
    document_name: str
    chunk_id: uuid.UUID
    section: list[str]
    quote: str
    place: Place


@dataclass(frozen=True)
class Segment:
    text: str
    citations: list[int]


@dataclass(frozen=True)
class Answer:
    text: str
    language: Language
    reason: str | None = None  # why there is no answer
    segments: list[Segment] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    conflict: bool = False
    incomplete: bool = False  # claims were removed because they could not be verified
    not_searched: list[uuid.UUID] = field(default_factory=list)


_NO_ANSWER = {
    Language.ENGLISH: "The uploaded documents do not contain sufficient information to answer "
    "this question.",
    Language.HINDI: "अपलोड किए गए दस्तावेज़ों में इस प्रश्न का उत्तर देने के लिए पर्याप्त जानकारी नहीं है।",
    Language.HINGLISH: "Upload kiye gaye documents mein is sawaal ka jawab dene ke liye paryaapt "
    "jaankari nahi hai.",
}
_NOT_INDEXED = {
    Language.ENGLISH: "There are no searchable documents yet.",
    Language.HINDI: "अभी कोई खोजने योग्य दस्तावेज़ नहीं है।",
    Language.HINGLISH: "Abhi koi searchable document nahi hai.",
}
_UNSUPPORTED = "Questions can be asked in English, Hindi or Hinglish."


@dataclass
class _Usage:
    outcome: str = "cancelled"
    input_tokens: int | None = 0
    output_tokens: int | None = 0


class AskService:
    def __init__(
        self,
        settings: Settings,
        workspaces: WorkspaceService,
        documents: DocumentService,
        retriever: Retriever,
        llm: LLMProvider | None,
    ) -> None:
        self._settings = settings
        self._workspaces = workspaces
        self._documents = documents
        self._retriever = retriever
        self._llm = llm

    async def ask(
        self,
        session: AsyncSession,
        caller: Caller,
        workspace_id: uuid.UUID,
        raw_question: str,
        document_ids: Sequence[uuid.UUID] | None = None,
        language: Language | None = None,
    ) -> Answer:
        try:
            await self._workspaces.resolve(session, caller.user_id, workspace_id)
        except NotFoundError:
            await self._denied(session, caller, workspace_id, "not_member")
            raise
        try:
            question = prepare(raw_question)
        except QuestionError as exc:
            raise InvalidQuestionError(exc.code) from None
        if self._llm is None:
            raise AnswerUnavailableError
        request_id = await self._reserve(session, caller, workspace_id, self._llm)

        usage, started = _Usage(), time.monotonic()
        try:
            async with asyncio.timeout(self._settings.ask_timeout_s):
                return await self._answer(
                    session,
                    caller,
                    workspace_id,
                    question,
                    document_ids,
                    language or question.language,
                    self._llm,
                    usage,
                )
        except TimeoutError:
            usage.outcome = "timeout"
            raise AnswerUnavailableError from None
        except QuestionError as exc:
            usage.outcome = exc.code
            raise InvalidQuestionError(exc.code) from None
        except AppError as exc:
            if usage.outcome == "cancelled":
                usage.outcome = exc.code
            if isinstance(exc, NotFoundError):
                await self._denied(session, caller, workspace_id, "document_or_member")
            raise
        except Exception:
            usage.outcome = "internal_error"
            raise
        finally:  # also when the client has gone
            await self._settle(session, caller, request_id, usage, started)

    async def _denied(
        self, session: AsyncSession, caller: Caller, workspace_id: uuid.UUID, reason: str
    ) -> None:
        await self._documents.record(
            session,
            "access_denied",
            user_id=caller.user_id,
            workspace_id=workspace_id,
            ip_hmac=caller.ip_hmac,
            reason=reason,
        )

    async def _reserve(
        self, session: AsyncSession, caller: Caller, workspace_id: uuid.UUID, llm: LLMProvider
    ) -> uuid.UUID:
        s = self._settings
        async with tenant_transaction(session, caller.user_id):
            result = await repo.reserve(
                session,
                workspace_id,
                provider=llm.spec.provider,
                model_id=llm.spec.model_id,
                prompt_version=prompt.PROMPT_VERSION,
                tokens=INPUT_RESERVE + s.llm_max_tokens,
                user_hour=s.ask_max_per_hour,
                user_active=s.ask_max_active,
                workspace_day=s.ask_max_tokens_per_day,
            )
        if result.request_id is not None:
            return result.request_id
        if result.refusal == "not_member":  # removed since the first check
            raise NotFoundError
        logger.info(
            "ask_throttled",
            extra={"workspace_id": str(workspace_id), "reason": result.refusal},
        )
        raise RateLimitedError(result.retry_after)

    async def _settle(
        self,
        session: AsyncSession,
        caller: Caller,
        request_id: uuid.UUID,
        usage: _Usage,
        started: float,
    ) -> None:
        ms = round((time.monotonic() - started) * 1000)
        logger.info("asked", extra={"ask_id": str(request_id), "outcome": usage.outcome, "ms": ms})
        try:
            async with tenant_transaction(session, caller.user_id):
                await repo.settle(
                    session, request_id, usage.outcome, usage.input_tokens, usage.output_tokens, ms
                )
        except SQLAlchemyError:  # the reservation then stays as the cost
            logger.error("ask_not_settled", extra={"ask_id": str(request_id)}, exc_info=True)

    async def _answer(
        self,
        session: AsyncSession,
        caller: Caller,
        workspace_id: uuid.UUID,
        question: Question,
        document_ids: Sequence[uuid.UUID] | None,
        language: Language | None,
        llm: LLMProvider,
        usage: _Usage,
    ) -> Answer:
        if language is None:
            usage.outcome = "unsupported_language"
            return Answer(_UNSUPPORTED, Language.ENGLISH, "unsupported_language")
        found = await self._retriever.retrieve(
            session, caller.user_id, workspace_id, question, document_ids
        )

        def abstain(reason: str) -> Answer:
            usage.outcome = reason
            texts = _NOT_INDEXED if reason == "not_indexed" else _NO_ANSWER
            return Answer(texts[language], language, reason, not_searched=found.not_searched)

        if not found.searched:
            return abstain("not_indexed")
        evidence = context.select(workspace_id, found.candidates)
        if not evidence:
            return abstain("no_results")
        if not context.relevant(found.candidates, self._settings.ask_min_similarity):
            return abstain("low_relevance")

        usage.input_tokens = usage.output_tokens = None  # unknown until the call returns
        try:
            result = await llm.generate(prompt.build_request(evidence, question.text, language))
        except LLMError as exc:
            usage.outcome = exc.code
            usage.input_tokens, usage.output_tokens = exc.input_tokens, exc.output_tokens
            raise AnswerUnavailableError from None
        usage.input_tokens, usage.output_tokens = result.input_tokens, result.output_tokens
        checked = verify(result.draft, evidence)
        if checked.rejected:
            logger.info("claims_rejected", extra={"reasons": sorted(checked.rejected)})

        # The model took seconds. Everything it saw must still be there for this user.
        await self._workspaces.resolve(session, caller.user_id, workspace_id)
        chunks = [e.passage.chunk_id for e in evidence]
        async with tenant_transaction(session, caller.user_id):
            origins = await load_origins(session, workspace_id, chunks)
        if len(origins) != len(chunks):
            usage.outcome = "evidence_changed"
            raise AnswerUnavailableError
        if not checked.claims:
            nothing = result.draft.status == "not_found" or not result.draft.claims
            return abstain("insufficient_evidence" if nothing else "unverified")

        usage.outcome = "conflict" if checked.conflict else "answered"
        return self._compose(checked, language, found, origins)

    @staticmethod
    def _compose(
        checked: Verified,
        language: Language,
        found: Retrieval,
        origins: dict[uuid.UUID, ChunkOrigin],
    ) -> Answer:
        citations: dict[tuple[uuid.UUID, str], Citation] = {}
        segments = []
        for claim in checked.claims:
            numbers = []
            for quote in claim.quotes:
                passage = quote.evidence.passage
                key = passage.chunk_id, quote.text
                if key not in citations:
                    origin = origins[passage.chunk_id]
                    citations[key] = Citation(
                        len(citations) + 1,
                        passage.document_id,
                        origin.document_name,
                        passage.chunk_id,
                        passage.section_path,
                        quote.text,
                        locate(quote, origin.sources),
                    )
                numbers.append(citations[key].id)
            segments.append(Segment(claim.text, numbers))
        return Answer(
            "\n".join(s.text for s in segments),
            language,
            segments=segments,
            citations=list(citations.values()),
            conflict=checked.conflict,
            incomplete=bool(checked.rejected),
            not_searched=found.not_searched,
        )
