"""Issue a document once, and give the same bytes back for ever.

Neither the files owner nor the numbering owner is imported: both are equal
modules, so the caller composes them. No function commits; the number, the file
row and the register row are saved or lost together by the caller's transaction.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from importlib import metadata
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_document_rendering.models import IssuedDocument
from dotmac_document_rendering.pdf import MadePdf

_HOLD_REASON: Final[str] = "issued document"
_NUMBER_ATTEMPTS: Final[int] = 5
_RECORD_TYPE: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")


class IssueError(Exception):
    """The register refused. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class IssuedFiles(Protocol):
    """What the register needs from the files module, scoped by tenant."""

    def save(
        self,
        db: Session,
        *,
        scope: TenantScope,
        filename: str,
        media_type: str,
        chunks: Iterable[bytes],
    ) -> UUID:
        """Store the object and stage its row; return the file id."""
        ...

    def place_hold(
        self,
        db: Session,
        *,
        scope: TenantScope,
        file_id: UUID,
        reason: str,
        placed_by: UUID,
        now: datetime,
    ) -> object:
        """Hold the file, as the files module's ``place_hold`` does.

        A hold, not a record link: releasing a link must not let an issued file
        be deleted. The register never releases one.
        """
        ...

    def read_target(self, db: Session, *, scope: TenantScope, file_ref: UUID) -> Any:
        """Database phase of a checked read."""
        ...

    def read_checked(self, *, scope: TenantScope, target: Any) -> Any:
        """Storage phase: an object whose ``content`` is the verified bytes."""
        ...


@dataclass(frozen=True, slots=True)
class IssueRequest:
    request_key: str  # the caller's idempotency key
    record_type: str  # "module.record"
    record_id: UUID
    template_code: str
    template_version: str
    issued_by: UUID
    issued_at: datetime
    filename: str
    #: The issued document this one corrects. The old one stays as it was.
    replaces: UUID | None = None
    #: The record's version the document was made from, and the approval it is
    #: issued under: the owner of the record says them, the register keeps them.
    source_version: str | None = None
    approval_ref: str | None = None
    #: Which published layout it is drawn with. Kept, never compared: a repeat
    #: returns what was issued, whatever is published by then.
    layout_ref: str | None = None


def _renderer() -> str | None:
    """What draws the PDF here; None where it is not installed (a stand-in)."""
    try:
        return f"weasyprint {metadata.version('weasyprint')}"[:64]
    except metadata.PackageNotFoundError:
        return None


def hold_reason(document_id: UUID) -> str:
    """Under which the register holds a document's file."""
    return f"{_HOLD_REASON} {document_id}"


def _fingerprint(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def _validate(request: IssueRequest) -> None:
    limits = (
        (request.request_key, 200),
        (request.template_code, 128),
        (request.template_version, 64),
        (request.filename, 255),
    )
    if (
        any(not value or len(value) > limit for value, limit in limits)
        or any(
            value is not None and not 0 < len(value) <= limit
            for value, limit in (
                (request.source_version, 64),
                (request.approval_ref, 200),
                (request.layout_ref, 200),
            )
        )
        or len(request.record_type) > 128
        or not _RECORD_TYPE.fullmatch(request.record_type)
        or request.issued_at.tzinfo is None
    ):
        raise IssueError("request_invalid", "the issue request is not well formed")


def issue_document(
    db: Session,
    *,
    scope: TenantScope,
    request: IssueRequest,
    render: Callable[[str | None], MadePdf],
    files: IssuedFiles,
    number: Callable[[], str] | None = None,
) -> IssuedDocument:
    """Render, number, store and record one document.

    ``number`` is given when the caller numbers this kind of document; it
    allocates in the same transaction. Rendering does not hold the series: the
    next number is read by allocating inside a savepoint that is rolled back,
    and the number is taken only after the document exists. If another document
    took it meanwhile, this one is rendered again. A repeated ``request_key``
    returns the document already issued, without a new number or rendering.
    """
    _validate(request)
    if db.get_bind().dialect.name == "postgresql":
        # One issue per request key at a time, so a repeat waits and then reads.
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{scope.tenant_id}:{request.request_key}"},
        )
    existing = db.scalars(
        select(IssuedDocument).where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.request_key == request.request_key,
        )
    ).one_or_none()
    if existing is not None:
        same = (
            "record_type",
            "record_id",
            "template_code",
            "template_version",
            "replaces",
            "source_version",
            "approval_ref",
        )
        # what was issued before its owner said a version or an approval holds
        # none: that is "not said", not another document
        unsaid = {"source_version", "approval_ref"}
        if any(
            getattr(existing, name) != getattr(request, name)
            and not (name in unsaid and not getattr(existing, name))
            for name in same
        ):
            raise IssueError(
                "request_reused", "this request key issued a different document"
            )
        return existing

    if request.replaces is not None:
        _check_correction(db, scope, request)

    candidate = None
    if number is not None:
        # What the next number is now, without taking it or keeping its lock.
        probe = db.begin_nested()
        candidate = number()
        probe.rollback()
    for _attempt in range(_NUMBER_ATTEMPTS):
        made = render(candidate)
        if _fingerprint(made.payload) != made.fingerprint:
            raise IssueError("fingerprint_mismatch", "the PDF does not match itself")
        # Everything that is saved, or nothing: a failure here leaves no gap.
        with db.begin_nested() as saving:
            allocated = number() if number is not None else None
            if allocated == candidate:
                return _save(db, scope, request, made, allocated, files)
            # Someone else took it while this document was being rendered.
            saving.rollback()
        candidate = allocated
    raise IssueError("number_busy", "the number series is busy; try again")


def _check_correction(db: Session, scope: TenantScope, request: IssueRequest) -> None:
    """A correction points to a document of the same record that nothing has
    corrected yet, so the corrections of a document are one line."""
    old = get_issued_document(db, scope=scope, document_id=request.replaces)
    if (old.record_type, old.record_id) != (request.record_type, request.record_id):
        raise IssueError(
            "correction_elsewhere", "a correction belongs to the same record"
        )
    if replacement_of(db, scope=scope, document_id=old.id) is not None:
        raise IssueError("already_corrected", "this document has a correction")


def replacement_of(
    db: Session, *, scope: TenantScope, document_id: UUID
) -> IssuedDocument | None:
    """The document that corrects this one, if any."""
    return db.scalars(
        select(IssuedDocument).where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.replaces == document_id,
        )
    ).one_or_none()


def _save(
    db: Session,
    scope: TenantScope,
    request: IssueRequest,
    made: MadePdf,
    allocated: str | None,
    files: IssuedFiles,
) -> IssuedDocument:
    file_id = files.save(
        db,
        scope=scope,
        filename=request.filename,
        media_type="application/pdf",
        chunks=(made.payload,),
    )
    issued = IssuedDocument(
        tenant_id=scope.tenant_id,
        request_key=request.request_key,
        record_type=request.record_type,
        record_id=request.record_id,
        number=allocated,
        template_code=request.template_code,
        template_version=request.template_version,
        fingerprint=made.fingerprint,
        size_bytes=len(made.payload),
        pages=made.pages,
        file_id=file_id,
        omitted_assets=[asdict(item) for item in made.omitted],
        issued_by=request.issued_by,
        issued_at=request.issued_at,
        replaces=request.replaces,
        source_version=request.source_version,
        approval_ref=request.approval_ref,
        layout_ref=request.layout_ref,
        renderer=_renderer(),
    )
    db.add(issued)
    db.flush()
    files.place_hold(
        db,
        scope=scope,
        file_id=file_id,
        reason=hold_reason(issued.id),
        placed_by=request.issued_by,
        now=request.issued_at,
    )
    return issued


def get_issued_document(
    db: Session, *, scope: TenantScope, document_id: UUID
) -> IssuedDocument:
    found = db.scalars(
        select(IssuedDocument).where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.id == document_id,
        )
    ).one_or_none()
    if found is None:
        raise IssueError("not_found", "no such issued document")
    return found


def list_issued_documents(
    db: Session,
    *,
    scope: TenantScope,
    record_type: str | None = None,
    record_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[IssuedDocument]:
    """Newest first, optionally for one kind of record or one record."""
    query = select(IssuedDocument).where(IssuedDocument.tenant_id == scope.tenant_id)
    if record_type is not None:
        query = query.where(IssuedDocument.record_type == record_type)
    if record_id is not None:
        query = query.where(IssuedDocument.record_id == record_id)
    query = query.order_by(IssuedDocument.issued_at.desc(), IssuedDocument.id)
    return list(db.scalars(query.limit(min(max(limit, 1), 500)).offset(offset)))


def documents_issued_for(
    db: Session, *, scope: TenantScope, record_type: str, record_id: UUID
) -> list[tuple[UUID, str, datetime]]:
    """``(id, template code, issued at)`` of every document of one record,
    newest first.

    Asks no right: the caller asks its own, and gives nothing of it to a page
    without."""
    rows = db.execute(
        select(
            IssuedDocument.id,
            IssuedDocument.template_code,
            IssuedDocument.issued_at,
        )
        .where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.record_type == record_type,
            IssuedDocument.record_id == record_id,
        )
        .order_by(IssuedDocument.issued_at.desc(), IssuedDocument.id)
    )
    return [(row.id, row.template_code, row.issued_at) for row in rows]


def newest_documents(
    db: Session,
    *,
    scope: TenantScope,
    record_type: str,
    record_ids: Sequence[UUID],
) -> dict[UUID, UUID]:
    """The newest document of each record that has one, by the order of
    ``list_issued_documents``."""
    rows = db.execute(
        select(IssuedDocument.record_id, IssuedDocument.id)
        .where(
            IssuedDocument.tenant_id == scope.tenant_id,
            IssuedDocument.record_type == record_type,
            IssuedDocument.record_id.in_(list(record_ids)),
        )
        # the newest comes last and stays
        .order_by(IssuedDocument.issued_at, IssuedDocument.id.desc())
    )
    return {record: document for record, document in rows}


def reprint_document(
    db: Session, *, scope: TenantScope, document_id: UUID, files: IssuedFiles
) -> bytes:
    """The bytes that were issued, proved by their fingerprint. Never re-renders."""
    issued = get_issued_document(db, scope=scope, document_id=document_id)
    target = files.read_target(db, scope=scope, file_ref=issued.file_id)
    content = bytes(files.read_checked(scope=scope, target=target).content)
    if _fingerprint(content) != issued.fingerprint:
        raise IssueError(
            "fingerprint_mismatch", "the stored file is not the one that was issued"
        )
    return content


#: The attachment kind of an issued document on a message.
ATTACHMENT_KIND: Final = "issued_document"


def issued_attachment(files: IssuedFiles) -> Callable[[Any], bytes]:
    """The resolver an app registers for ``ATTACHMENT_KIND``: a message carries
    the bytes that were issued, never a new rendering."""

    def resolve(context: Any) -> bytes:
        return reprint_document(
            context.db,
            scope=TenantScope(context.tenant_id),
            document_id=UUID(context.ref.ref),
            files=files,
        )

    return resolve


__all__ = [
    "ATTACHMENT_KIND",
    "issued_attachment",
    "replacement_of",
    "IssueError",
    "IssueRequest",
    "IssuedFiles",
    "get_issued_document",
    "issue_document",
    "list_issued_documents",
    "reprint_document",
]
