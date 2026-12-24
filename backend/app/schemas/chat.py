"""Question and answer. All text in a response is plain text: clients must not render it as HTML."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.rag.query import Language
from app.services.rag.service import Answer

MAX_NOT_SEARCHED = 100


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: uuid.UUID
    question: str  # length and content are checked in rag/query.py
    document_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=20)] | None = None
    language: Literal["auto", "en", "hi", "hinglish"] = "auto"

    @property
    def answer_language(self) -> Language | None:
        return None if self.language == "auto" else Language(self.language)


class SegmentOut(BaseModel):
    text: str
    citations: list[int]


class CitationOut(BaseModel):
    id: int
    document_id: uuid.UUID
    document_name: str
    page_start: int
    page_end: int
    chunk_id: uuid.UUID
    element_id: uuid.UUID | None
    section: list[str]
    quote: str
    page_warnings: list[str]


class AskOut(BaseModel):
    answer: str
    segments: list[SegmentOut]
    language: str
    abstained: bool
    reason: str | None
    conflict: bool
    incomplete: bool
    citations: list[CitationOut]
    documents_not_searched: list[uuid.UUID]  # at most 100

    @classmethod
    def of(cls, answer: Answer) -> AskOut:
        return cls(
            answer=answer.text,
            segments=[SegmentOut(text=s.text, citations=s.citations) for s in answer.segments],
            language=answer.language.value,
            abstained=answer.reason is not None,
            reason=answer.reason,
            conflict=answer.conflict,
            incomplete=answer.incomplete,
            citations=[
                CitationOut(
                    id=c.id,
                    document_id=c.document_id,
                    document_name=c.document_name,
                    page_start=c.place.page_start,
                    page_end=c.place.page_end,
                    chunk_id=c.chunk_id,
                    element_id=c.place.element_id,
                    section=c.section,
                    quote=c.quote,
                    page_warnings=list(c.place.warnings),
                )
                for c in answer.citations
            ],
            documents_not_searched=answer.not_searched[:MAX_NOT_SEARCHED],
        )
