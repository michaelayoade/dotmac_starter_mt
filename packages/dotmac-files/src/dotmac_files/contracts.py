"""Pure contracts for file validation and physical lifecycle."""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from dotmac_kernel.cache import Scope


class FileError(Exception):
    """Base for refusals made by the files module."""


class UnsafeFile(FileError):
    """The supplied name, size, extension, or content is not permitted."""


class StoredFileNotFound(FileError):
    """No file with this id exists in the requested tenant scope."""


class InvalidFileState(FileError):
    """The requested physical operation is not valid from the current state."""


class ProviderMismatch(FileError):
    """A row was offered to a provider other than the one that stores it."""


class PreparedFileConflict(FileError):
    """A prepared identity was reused with different immutable metadata."""


class StaleObjectRef(FileError):
    """A provider observation no longer describes the stored row."""


class InvalidFileRef(FileError):
    """A file reference was not a canonical UUID (path-like input is refused)."""


class ForeignScopeFile(FileError):
    """The target does not belong to the explicitly requested scope."""


class ReadLimitExceeded(FileError):
    """The object is larger than the caller's read limit."""


class IntegrityMismatch(FileError):
    """The bytes disagree with the recorded size, checksum or detected type."""


class ReadTypeNotAllowed(FileError):
    """The detected media type is outside the caller's allowed set."""


class FileInUse(FileError):
    """A record still uses this file, so it may not be deleted."""


class FileAlreadyLinked(FileError):
    """Another record already uses this file."""


class InvalidRecordRef(FileError):
    """A link's record type is not ``module.record`` lowercase text."""


class UploaderUnknown(FileError):
    """The file has no recorded uploader, so nobody can be shown to own it."""


class NotTheUploader(FileError):
    """Another person uploaded this file."""


class FileHeld(FileError):
    """A hold keeps this file, so it may not be deleted."""


class UnknownFileUse(FileError):
    """No module declared this file use."""


class TakeoverRefused(FileError):
    """An existing object may not be taken over."""


class WrongFileUse(FileError):
    """The file was not stored for the purpose the caller names."""


class Found(enum.StrEnum):
    """What one full read of a stored file showed. A storage that doesn't answer
    is none of these: it is refused as ``StorageUnavailable``."""

    GOOD = "good"
    MISSING = "missing"
    DAMAGED = "damaged"


class FileState(enum.StrEnum):
    """Repairable physical state; never a domain attachment state."""

    AVAILABLE = "available"
    MISSING = "missing"
    #: There, and not what was recorded.
    DAMAGED = "damaged"
    DELETION_PENDING = "deletion_pending"
    PURGED = "purged"


@dataclass(frozen=True, slots=True)
class CsvRules:
    """What a CSV file must satisfy beyond being within the size limit."""

    encodings: tuple[str, ...] = ("utf-8",)
    refuse_formulas: bool = True
    max_rows: int = 100_000
    max_columns: int = 500


@dataclass(frozen=True, slots=True)
class FilePolicy:
    """A domain-supplied admission policy, not a central domain registry.

    ``check_content`` proves an image or PDF is complete (not only that it starts
    like one). ``csv`` turns on the CSV safety check. ``use_code`` is recorded on
    the stored file, so clean-up can tell which declared use a file belongs to.
    """

    max_bytes: int
    allowed_extensions: frozenset[str]
    allowed_media_types: frozenset[str]
    check_content: bool = False
    max_pixels: int = 50_000_000
    csv: CsvRules | None = None
    use_code: str | None = None

    def __post_init__(self) -> None:
        if self.max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if not self.allowed_extensions:
            raise ValueError("allowed_extensions must not be empty")
        if not self.allowed_media_types:
            raise ValueError("allowed_media_types must not be empty")
        if any(
            not item.startswith(".") or item != item.lower()
            for item in self.allowed_extensions
        ):
            raise ValueError("extensions must be lowercase and begin with '.'")
        if any(item != item.lower() for item in self.allowed_media_types):
            raise ValueError("media types must be lowercase")


@dataclass(frozen=True, slots=True)
class PreparedFile:
    """An uploaded object ready to stage in the caller's DB transaction."""

    id: UUID
    scope: Scope
    provider_code: str
    storage_key: str
    original_filename: str
    size_bytes: int
    declared_media_type: str
    detected_media_type: str
    checksum_sha256: str
    uploaded_by: UUID | None = None
    use_code: str | None = None
    #: The object already existed; files records it and never deletes its bytes.
    taken_over: bool = False


@dataclass(frozen=True, slots=True)
class StoredObjectRef:
    """Immutable handoff between a DB phase and an external provider phase."""

    id: UUID
    scope: Scope
    provider_code: str
    storage_key: str
    state: FileState
    original_filename: str
    size_bytes: int
    detected_media_type: str
    checksum_sha256: str
    taken_over: bool = False


@dataclass(frozen=True, slots=True)
class FileHold:
    """One reason a file may not be deleted, until it is released."""

    hold_id: UUID
    file_id: UUID
    reason: str
    placed_by: UUID
    placed_at: datetime
    released_by: UUID | None
    released_at: datetime | None


@dataclass(frozen=True, slots=True)
class ExistingObject:
    """The fingerprint of an object an application already stores."""

    provider_code: str
    storage_key: str
    size_bytes: int
    checksum_sha256: str
    detected_media_type: str


@dataclass(frozen=True, slots=True)
class RetainedOriginal:
    """A purged record whose taken-over object still exists in storage."""

    file_id: UUID
    provider_code: str
    storage_key: str


@dataclass(frozen=True, slots=True)
class PurgeResult:
    """One clean-up pass: ``retained`` originals were NOT deleted."""

    purged: int
    failed: int
    retained: tuple[RetainedOriginal, ...]


@dataclass(frozen=True, slots=True)
class LinkedFile:
    """One record's use of one file, with the facts files holds about it."""

    link_id: UUID
    file_id: UUID
    record_type: str
    record_id: UUID
    original_filename: str
    size_bytes: int
    media_type: str
    checksum_sha256: str
    linked_at: datetime
    released_at: datetime | None
    linked_by: UUID | None = None
    #: When a later version took its place; None for the current file.
    superseded_at: datetime | None = None
    #: Set by a release: the earlier versions let go with this file.
    earlier_file_ids: tuple[UUID, ...] = ()

    def with_earlier(self, file_ids: tuple[UUID, ...]) -> LinkedFile:
        return replace(self, earlier_file_ids=file_ids)


@dataclass(frozen=True, slots=True)
class VerifiedFile:
    """Bytes whose size, sha256 and detected type were checked against the row."""

    id: UUID
    scope: Scope
    media_type: str
    size_bytes: int
    checksum_sha256: str
    content: bytes


__all__ = [
    "CsvRules",
    "ExistingObject",
    "FileHeld",
    "FileHold",
    "TakeoverRefused",
    "UnknownFileUse",
    "WrongFileUse",
    "PurgeResult",
    "RetainedOriginal",
    "FileAlreadyLinked",
    "FileError",
    "FileInUse",
    "FilePolicy",
    "FileState",
    "ForeignScopeFile",
    "IntegrityMismatch",
    "InvalidFileRef",
    "InvalidFileState",
    "InvalidRecordRef",
    "LinkedFile",
    "NotTheUploader",
    "PreparedFile",
    "PreparedFileConflict",
    "ProviderMismatch",
    "ReadLimitExceeded",
    "ReadTypeNotAllowed",
    "StaleObjectRef",
    "StoredObjectRef",
    "StoredFileNotFound",
    "UnsafeFile",
    "UploaderUnknown",
    "VerifiedFile",
]
