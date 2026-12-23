"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.db.models.auth import AuthEvent, AuthSession, RefreshToken
from app.db.models.document import Document, DocumentEvent, DocumentStatus
from app.db.models.processing import (
    DocumentElement,
    DocumentPage,
    ElementKind,
    JobStatus,
    PageStatus,
    ProcessingAttempt,
    ProcessingJob,
)
from app.db.models.user import User
from app.db.models.workspace import Workspace, WorkspaceMember, WorkspaceRole

__all__ = [
    "AuthEvent",
    "AuthSession",
    "Document",
    "DocumentElement",
    "DocumentEvent",
    "DocumentPage",
    "DocumentStatus",
    "ElementKind",
    "JobStatus",
    "PageStatus",
    "ProcessingAttempt",
    "ProcessingJob",
    "RefreshToken",
    "User",
    "Workspace",
    "WorkspaceMember",
    "WorkspaceRole",
]
