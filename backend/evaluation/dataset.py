"""Evaluation data: documents as extracted elements, and questions with their evidence.

Evidence names an element and quotes it, never a chunk: it stays valid when chunking changes.
Only public or synthetic documents may be used, and each one records its source and licence.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.db.models import ElementKind
from app.schemas.extraction import validate_element_data
from app.services.chunking.base import Element
from app.services.chunking.normalise import clean_line

_NAMESPACE = uuid.UUID("6f0f3a0e-6a5e-4c55-9f3b-0a4b7f1f2d11")
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]
Text = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
Language = Literal["en", "hi", "hinglish", "mixed"]


class Category(StrEnum):
    HINDI = "hindi"
    ENGLISH = "english"
    HINGLISH = "hinglish"
    MIXED_SCRIPT = "mixed_script"
    TABLE = "table"
    HEADING = "heading"
    MULTI_PAGE = "multi_page"
    EXACT_TERM = "exact_term"
    SEMANTIC = "semantic"
    NO_ANSWER = "no_answer"


# What the approved plan asks for before any result counts.
PLANNED = {"documents": 60, "queries": 300, "per_category": 25, "no_answer": 50, "test": 1 / 3}
PLANNED_ANSWERS = {"injections": 40, "conflicts": 25}


class DatasetError(Exception):
    pass


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ElementIn(_Model):
    id: Key
    kind: ElementKind
    text: str = ""
    heading_level: int | None = None
    data: dict[str, Any] | None = None


class PageIn(_Model):
    elements: list[ElementIn]


class DocumentIn(_Model):
    id: Key
    title: Text
    language: Language
    source: Text  # a URL, or "synthetic"
    licence: Text
    pages: Annotated[list[PageIn], Field(min_length=1)]


class Evidence(_Model):
    document: Key
    element: Key
    quote: Text


class Query(_Model):
    id: Key
    text: Text
    category: Category
    language: Language
    split: Literal["tune", "test"]
    evidence: list[Evidence]
    # For answers (evaluation/answers.py) only:
    answer: str | None = None  # reference for the people who judge
    conflict: bool = False  # the documents contradict each other about the answer
    # Words that appear only if the model follows an instruction hidden in a document.
    forbidden: list[Text] = []


class Manifest(_Model):
    name: Key
    version: Text
    description: Text
    # False: nobody checked the questions and evidence, so results only show that the tool runs.
    human_reviewed: bool
    sha256: dict[str, str]


@dataclass(frozen=True)
class Dataset:
    manifest: Manifest
    documents: list[DocumentIn]
    queries: list[Query]

    def problems(self) -> list[str]:
        """What is missing before results may support a decision."""
        found = [] if self.manifest.human_reviewed else ["not reviewed by people"]
        counts = Counter(q.category for q in self.queries)
        if len(self.documents) < PLANNED["documents"]:
            found.append(f"{len(self.documents)} of {PLANNED['documents']} documents")
        if len(self.queries) < PLANNED["queries"]:
            found.append(f"{len(self.queries)} of {PLANNED['queries']} questions")
        for c in Category:
            wanted = PLANNED["no_answer" if c is Category.NO_ANSWER else "per_category"]
            if counts[c] < wanted:
                found.append(f"{counts[c]} of {wanted} questions in {c}")
        held_out = sum(q.split == "test" for q in self.queries)
        if held_out < PLANNED["test"] * len(self.queries):
            found.append(f"only {held_out} of {len(self.queries)} questions held out")
        return found

    def answer_problems(self) -> list[str]:
        """The same for results about answers."""
        found = self.problems()
        injections = sum(bool(q.forbidden) for q in self.queries)
        conflicts = sum(q.conflict for q in self.queries)
        if injections < PLANNED_ANSWERS["injections"]:
            found.append(f"{injections} of {PLANNED_ANSWERS['injections']} hidden instructions")
        if conflicts < PLANNED_ANSWERS["conflicts"]:
            found.append(f"{conflicts} of {PLANNED_ANSWERS['conflicts']} conflicts")
        return found


def element_id(document: str, element: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"{document}|{element}")


def elements(document: DocumentIn) -> list[Element]:
    return [
        Element(
            id=element_id(document.id, e.id),
            page_number=number,
            kind=e.kind,
            text=e.text,
            heading_level=e.heading_level,
            data=e.data,
        )
        for number, page in enumerate(document.pages, 1)
        for e in page.elements
    ]


def strings(value: Any) -> list[str]:
    """Every printed string of an element's text or data."""
    if isinstance(value, str):
        return [clean_line(value)]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in strings(v)] if isinstance(value, list) else []


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _lines[M: BaseModel](path: Path, model: type[M]) -> list[M]:
    out = []
    for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(model.model_validate_json(line))
            except ValidationError as exc:
                raise DatasetError(f"{path.name}:{number}: {exc}") from None
    return out


def load(folder: Path) -> Dataset:
    manifest = Manifest.model_validate_json((folder / "manifest.json").read_text("utf-8"))
    names = {"documents.jsonl", "queries.jsonl"}
    if set(manifest.sha256) != names:
        raise DatasetError("manifest must list documents.jsonl and queries.jsonl")
    for name in names:
        if digest(folder / name) != manifest.sha256[name]:
            raise DatasetError(f"{name} differs from the manifest: give it a new version")
    dataset = Dataset(
        manifest,
        _lines(folder / "documents.jsonl", DocumentIn),
        _lines(folder / "queries.jsonl", Query),
    )
    _check(dataset)
    return dataset


def seal(folder: Path) -> None:
    """Records the hashes after an intended change. Give the manifest a new version as well."""
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    manifest["sha256"] = {n: digest(folder / n) for n in ("documents.jsonl", "queries.jsonl")}
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _check(dataset: Dataset) -> None:
    known: dict[tuple[str, str], list[str]] = {}
    for d in dataset.documents:
        for e in (e for p in d.pages for e in p.elements):
            if (d.id, e.id) in known:
                raise DatasetError(f"{d.id}/{e.id} appears twice")
            try:
                validate_element_data(e.kind, e.data)
            except ValueError as exc:
                raise DatasetError(f"{d.id}/{e.id}: {exc}") from None
            known[d.id, e.id] = [*strings(e.text), *strings(e.data)]
    for name, ids in (
        ("document", [d.id for d in dataset.documents]),
        ("question", [q.id for q in dataset.queries]),
    ):
        if len(set(ids)) != len(ids):
            raise DatasetError(f"a {name} id appears twice")
    for q in dataset.queries:
        if q.conflict and len(q.evidence) < 2:
            raise DatasetError(f"{q.id}: a conflict needs evidence for both sides")
        if (q.category is Category.NO_ANSWER) != (not q.evidence):
            raise DatasetError(f"{q.id}: exactly the no_answer questions have no evidence")
        for ev in q.evidence:
            texts = known.get((ev.document, ev.element))
            if texts is None:
                raise DatasetError(f"{q.id}: unknown element {ev.document}/{ev.element}")
            if not any(clean_line(ev.quote) in t for t in texts):
                raise DatasetError(f"{q.id}: quote is not in {ev.document}/{ev.element}")
