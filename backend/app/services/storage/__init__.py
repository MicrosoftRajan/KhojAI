"""Replaceable document storage. API routes never touch storage directly."""

from app.services.storage.base import (
    StagingFile,
    StorageBackend,
    StorageError,
    new_storage_key,
    validate_storage_key,
)

__all__ = [
    "StagingFile",
    "StorageBackend",
    "StorageError",
    "new_storage_key",
    "validate_storage_key",
]
