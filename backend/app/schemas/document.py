"""Document API schemas. Responses whitelist fields: never the storage key or any path."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import Document


class DocumentOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    uploaded_by: uuid.UUID
    display_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    page_count: int | None
    status: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, doc: Document) -> DocumentOut:
        return cls(
            id=doc.id,
            workspace_id=doc.workspace_id,
            uploaded_by=doc.uploaded_by,
            display_name=doc.display_name,
            mime_type=doc.mime_type,
            size_bytes=doc.size_bytes,
            sha256=doc.sha256.hex(),
            page_count=doc.page_count,
            status=doc.status,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    next_cursor: str | None
