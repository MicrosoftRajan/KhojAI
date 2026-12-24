"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.db.models.ask import AskRequest
from app.db.models.auth import AuthEvent, AuthSession, RefreshToken
from app.db.models.document import Document, DocumentEvent, DocumentStatus
from app.db.models.indexing import (
    ChunkKind,
    DocumentChunk,
    DocumentChunkSource,
    EmbeddingJob,
    EmbeddingSpace,
    IndexOperation,
    SpaceStatus,
)
from app.db.models.processing import (
    DocumentElement,
    DocumentPage,
    ElementKind,
    JobStatus,
    PageStatus,
    PageWarning,
    ProcessingAttempt,
    ProcessingJob,
)
from app.db.models.user import User
from app.db.models.workspace import Workspace, WorkspaceMember, WorkspaceRole

__all__ = [
    "AskRequest",
    "AuthEvent",
    "AuthSession",
    "ChunkKind",
    "Document",
    "DocumentChunk",
    "DocumentChunkSource",
    "DocumentElement",
    "DocumentEvent",
    "DocumentPage",
    "DocumentStatus",
    "ElementKind",
    "EmbeddingJob",
    "EmbeddingSpace",
    "IndexOperation",
    "JobStatus",
    "PageStatus",
    "PageWarning",
    "ProcessingAttempt",
    "ProcessingJob",
    "RefreshToken",
    "SpaceStatus",
    "User",
    "Workspace",
    "WorkspaceMember",
    "WorkspaceRole",
]
