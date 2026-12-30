"""Pure physical-file engine shared by tenant and platform persistence planes.

This module validates and hashes byte streams, builds immutable keys from an
explicit kernel ``Scope``, and performs provider actions.  It imports neither
SQLAlchemy nor ``dotmac_files.models``: tenant and platform callers therefore
exercise exactly the same admission, streaming, deletion, and boundary checks.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import hmac
import io
import re
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePath
from typing import IO, Literal
from uuid import UUID, uuid4

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope

from dotmac_files.content import check_csv, check_json, check_structure, check_svg
from dotmac_files.contracts import (
    ExistingObject,
    FilePolicy,
    FileState,
    ForeignScopeFile,
    Found,
    IntegrityMismatch,
    InvalidFileRef,
    InvalidFileState,
    PreparedFile,
    ProviderMismatch,
    ReadLimitExceeded,
    ReadTypeNotAllowed,
    StoredObjectRef,
    TakeoverRefused,
    UnsafeFile,
    VerifiedFile,
)
from dotmac_files.providers import (
    ObjectInfo,
    ObjectMissing,
    ReadableObject,
    StorageBoundaryViolation,
    StorageError,
    StorageProvider,
    StorageUnavailable,
)

_PROVIDER_CODE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_SPOOL_MEMORY_LIMIT = 1_048_576
_UUID_TEXT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_CHECKSUM = re.compile(r"sha256:[0-9a-f]{64}")
_READ_CHUNK = 65_536
MAX_VERIFIED_READ_BYTES = 64 * 1024 * 1024
_MEDIA_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".doc": "application/msword",
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".zip": "application/zip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".rtf": "application/rtf",
    ".json": "application/json",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".html": "text/html",
    ".htm": "text/html",
}
#: Every extension whose content files can recognise.
RECOGNISED_EXTENSIONS = frozenset(_MEDIA_BY_EXTENSION)
#: Types a browser could run: a use takes one only by naming it.
OPT_IN_EXTENSIONS = frozenset({".svg"})
#: Recognised so that existing files can be recorded; never uploaded.
NEVER_UPLOADED_EXTENSIONS = frozenset({".html", ".htm"})
_MARKUP_TYPES = frozenset({"text/html", "image/svg+xml"})
_MARKUP_LEAD = re.compile(r"\s*(<\?xml[^>]*\?>\s*|<!--.*?-->\s*)*", re.DOTALL)
#: Text formats a signature cannot tell from plain text.
_TEXT_TYPES = frozenset({"text/plain", "text/csv"})
UNKNOWN_MEDIA_TYPE = "application/octet-stream"


def _safe_filename(filename: str) -> str:
    if not filename or "\x00" in filename or len(filename) > 255:
        raise UnsafeFile("filename is empty, over 255 characters, or contains NUL")
    if PurePath(filename).name != filename or "/" in filename or "\\" in filename:
        raise UnsafeFile("filename must not contain a path")
    return filename


def _text_sample(payload: bytes) -> str | None:
    """The first window as UTF-8; a character cut by the window is not an error."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        return decoder.decode(payload[:8192], final=len(payload) < 8192)
    except UnicodeDecodeError:
        return None


def _looks_like_csv(payload: bytes) -> bool:
    sample = _text_sample(payload)
    if sample is None:
        return False
    if "\n" not in sample:
        return False
    try:
        csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        return False
    return True


def _zip_member_names(content: IO[bytes]) -> set[str] | None:
    try:
        content.seek(0)
        with zipfile.ZipFile(content) as archive:
            return set(archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    finally:
        content.seek(0)


def _is_xlsx(content: IO[bytes]) -> bool:
    names = _zip_member_names(content)
    return (
        names is not None
        and "[Content_Types].xml" in names
        and "xl/workbook.xml" in names
    )


def _is_docx(content: IO[bytes]) -> bool:
    names = _zip_member_names(content)
    return (
        names is not None
        and "[Content_Types].xml" in names
        and "word/document.xml" in names
    )


_WORD_STREAM = "WordDocument".encode("utf-16-le")
_WORKBOOK_STREAMS = (
    "Workbook".encode("utf-16-le"),
    "Book".encode("utf-16-le"),
)


def _ole_media_type(content: IO[bytes]) -> str:
    """Classify an OLE compound file by its directory stream names.

    Legacy Word and Excel share the OLE container; the distinguishing
    evidence is the UTF-16LE stream name in the directory sectors
    (``WordDocument`` vs ``Workbook``/``Book``), which may sit beyond
    the signature sample, so the spool is scanned in chunks. Anything
    else keeps the historical Excel classification.
    """
    content.seek(0)
    tail = b""
    try:
        while chunk := content.read(65_536):
            window = tail + chunk
            if _WORD_STREAM in window or b"worddocument" in window.lower():
                return "application/msword"
            if any(name in window for name in _WORKBOOK_STREAMS) or (
                b"workbook" in window.lower()
            ):
                return "application/vnd.ms-excel"
            tail = window[-64:]
    finally:
        content.seek(0)
    return "application/vnd.ms-excel"


def _looks_like_plain_text(payload: bytes) -> bool:
    sample = _text_sample(payload)
    if sample is None:
        return False
    return all(char.isprintable() or char in "\t\r\n\f\v" for char in sample)


_HEIC_BRANDS = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"}
)
_HEIF_BRANDS = frozenset({b"mif1", b"mif2", b"msf1"})


def _bmff_image_media_type(sample: bytes) -> str | None:
    """Classify an ISO-BMFF ``ftyp`` major brand as HEIC or HEIF.

    Camera phones store photos as HEIF-family files whose only reliable
    signature is the file-type box: a 4-byte box size, the literal
    ``ftyp``, then the major brand. Other BMFF brands (MP4 ``isom``,
    AVIF ``avif``) deliberately do not match and stay unsupported.
    """
    if len(sample) < 12 or sample[4:8] != b"ftyp":
        return None
    brand = sample[8:12]
    if brand in _HEIC_BRANDS:
        return "image/heic"
    if brand in _HEIF_BRANDS:
        return "image/heif"
    return None


def _av_media_type(sample: bytes) -> str | None:
    """Audio and video by container signature."""
    if sample.startswith(b"ID3") or sample[:2] in (
        b"\xff\xfb",
        b"\xff\xf3",
        b"\xff\xf2",
    ):
        return "audio/mpeg"
    if len(sample) >= 12 and sample.startswith(b"RIFF") and sample[8:12] == b"WAVE":
        return "audio/wav"
    if sample.startswith(b"OggS"):
        return "audio/ogg"
    if sample.startswith(b"\x1aE\xdf\xa3") and b"webm" in sample[:64]:
        return "video/webm"
    if len(sample) >= 12 and sample[4:8] == b"ftyp":
        brand = sample[8:12]
        if brand == b"M4A ":
            return "audio/mp4"
        if brand == b"qt  ":
            return "video/quicktime"
        if brand in (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V "):
            return "video/mp4"
    return None


def _markup_media_type(sample: bytes) -> str | None:
    """HTML or SVG, by how the document starts."""
    text = _text_sample(sample)
    if text is None:
        return None
    lead = _MARKUP_LEAD.match(text)
    start = text[lead.end() if lead else 0 :][:64].lower()
    if start.startswith(("<svg ", "<svg>", "<svg\n", "<svg\r", "<svg\t")):
        return "image/svg+xml"
    if start.startswith("<!doctype svg"):
        return "image/svg+xml"
    if start.startswith(("<!doctype html", "<html")):
        return "text/html"
    return None


def _detect_media_type(content: IO[bytes]) -> str:
    content.seek(0)
    sample = content.read(8192)
    content.seek(0)
    if sample.startswith(b"%PDF-"):
        return "application/pdf"
    if sample.startswith(b"{\\rtf"):
        return "application/rtf"
    if sample.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    markup = _markup_media_type(sample)
    if markup is not None:
        return markup
    bmff_media_type = _bmff_image_media_type(sample) or _av_media_type(sample)
    if bmff_media_type is not None:
        return bmff_media_type
    if sample.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if sample.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if sample.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(sample) >= 12 and sample.startswith(b"RIFF") and sample[8:12] == b"WEBP":
        return "image/webp"
    if sample.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        return _ole_media_type(content)
    if sample.startswith(b"PK\x03\x04"):
        if _is_xlsx(content):
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if _is_docx(content):
            return (
                "application/vnd.openxmlformats-officedocument"
                ".wordprocessingml.document"
            )
        if _zip_member_names(content) is not None:
            return "application/zip"
    if _looks_like_csv(sample):
        return "text/csv"
    if _looks_like_plain_text(sample):
        return "text/plain"
    raise UnsafeFile("file content has no supported signature")


def _sniff(content: IO[bytes]) -> str | None:
    try:
        return _detect_media_type(content)
    except UnsafeFile:
        return None


def _content_is(
    content: IO[bytes], media_type: str, *, other_encoding: bool = False
) -> bool:
    """Whether the bytes are what ``media_type`` claims, by content alone."""
    detected = _sniff(content)
    if media_type == UNKNOWN_MEDIA_TYPE:
        return True
    if detected == media_type:
        return True
    # Markup is still text, and a text file stays one.
    if media_type == "text/plain" and detected in _MARKUP_TYPES:
        return True
    if media_type == "text/csv":
        content.seek(0)
        payload = content.read()
        content.seek(0)
        # Another encoding is admitted only where the CSV check proved it.
        return detected in _TEXT_TYPES or (
            other_encoding and detected is None and b"\0" not in payload
        )
    if media_type == "application/json" and detected in _TEXT_TYPES:
        try:
            check_json(content)
        except UnsafeFile:
            return False
        return True
    return False


def scope_prefix(scope: Scope) -> str:
    """Return the non-overlapping trusted object prefix for an explicit scope."""
    if isinstance(scope, TenantScope):
        return f"tenants/{scope.tenant_id}/files/"
    if isinstance(scope, PlatformScope):
        return "platform/files/"
    raise TypeError(f"unsupported file scope {type(scope).__name__}")


def validate_provider_code(code: str) -> None:
    if not _PROVIDER_CODE.fullmatch(code):
        raise ValueError("provider code must be a stable lowercase identifier")


def prepare_upload(
    provider: StorageProvider,
    *,
    scope: Scope,
    policy: FilePolicy,
    original_filename: str,
    declared_media_type: str,
    chunks: Iterable[bytes],
    uploaded_by: UUID | None = None,
) -> PreparedFile:
    """Validate a stream and write it once beneath its trusted scope prefix."""
    name = _safe_filename(original_filename)
    extension = PurePath(name).suffix.lower()
    declared = declared_media_type.lower().split(";", 1)[0].strip()
    if extension in NEVER_UPLOADED_EXTENSIONS or declared == "text/html":
        raise UnsafeFile("HTML files are not accepted")
    if extension not in policy.allowed_extensions:
        raise UnsafeFile(f"extension {extension!r} is not allowed")
    if declared not in policy.allowed_media_types:
        raise UnsafeFile(f"media type {declared!r} is not allowed")
    expected = _MEDIA_BY_EXTENSION.get(extension)
    if expected is None or expected != declared:
        raise UnsafeFile(
            f"extension {extension!r} does not match declared media type {declared!r}"
        )
    validate_provider_code(provider.code)

    digest = hashlib.sha256()
    total = 0
    with tempfile.SpooledTemporaryFile(
        max_size=_SPOOL_MEMORY_LIMIT, mode="w+b"
    ) as spool:
        for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise TypeError("upload chunks must be bytes")
            total += len(chunk)
            if total > policy.max_bytes:
                raise UnsafeFile(
                    f"file exceeds the configured {policy.max_bytes}-byte limit"
                )
            digest.update(chunk)
            spool.write(chunk)
        if total == 0:
            raise UnsafeFile("empty files are not accepted")
        if declared == "text/csv" and policy.csv is not None:
            check_csv(spool, policy.csv)
        if not _content_is(spool, declared, other_encoding=policy.csv is not None):
            raise UnsafeFile(
                f"detected media type {_sniff(spool)!r} does not match {declared!r}"
            )
        detected = declared
        # Always: an SVG that can run something is never stored.
        if detected == "image/svg+xml":
            check_svg(spool)
        if policy.check_content:
            check_structure(spool, detected, max_pixels=policy.max_pixels)

        file_id = uuid4()
        storage_key = f"{scope_prefix(scope)}{file_id}"
        checksum = f"sha256:{digest.hexdigest()}"
        spool.seek(0)
        provider.put(
            storage_key,
            spool,
            content_type=detected,
            size_bytes=total,
            checksum_sha256=checksum,
        )

    return PreparedFile(
        id=file_id,
        scope=scope,
        provider_code=provider.code,
        storage_key=storage_key,
        original_filename=name,
        size_bytes=total,
        declared_media_type=declared,
        detected_media_type=detected,
        checksum_sha256=checksum,
        uploaded_by=uploaded_by,
        use_code=policy.use_code,
    )


def fingerprint_existing(
    provider: StorageProvider, *, storage_key: str, max_bytes: int
) -> ExistingObject:
    """Read an object the application already stores and describe it.

    Read-only: nothing is written, copied or deleted. A key inside files' own
    namespaces is refused, so a taken-over row can never alias an upload.
    Content files cannot recognise is recorded as ``application/octet-stream``.
    """
    validate_provider_code(provider.code)
    _require_foreign_key(storage_key)
    digest = hashlib.sha256()
    total = 0
    with tempfile.SpooledTemporaryFile(
        max_size=_SPOOL_MEMORY_LIMIT, mode="w+b"
    ) as spool:
        stream = provider.open(storage_key)
        try:
            while chunk := stream.read(_READ_CHUNK):
                total += len(chunk)
                if total > max_bytes:
                    raise TakeoverRefused(
                        f"object exceeds the {max_bytes}-byte takeover limit"
                    )
                digest.update(chunk)
                spool.write(chunk)
        finally:
            stream.close()
        if total == 0:
            raise TakeoverRefused("an empty object is not taken over")
        detected = _sniff(spool) or UNKNOWN_MEDIA_TYPE
    return ExistingObject(
        provider_code=provider.code,
        storage_key=storage_key,
        size_bytes=total,
        checksum_sha256=f"sha256:{digest.hexdigest()}",
        detected_media_type=detected,
    )


def _require_foreign_key(storage_key: str) -> None:
    if not storage_key or len(storage_key) > 500 or "\0" in storage_key:
        raise TakeoverRefused("storage key is empty, too long or contains NUL")
    if storage_key.lstrip("/").startswith(("tenants/", "platform/")):
        raise TakeoverRefused("that key belongs to files' own storage namespace")


def open_object(
    provider: StorageProvider, *, target: StoredObjectRef
) -> ReadableObject:
    """Open a previously authorized target without holding a DB transaction."""
    _require_provider(target, provider)
    if target.state != FileState.AVAILABLE:
        raise InvalidFileState(f"file {target.id} is {target.state}, not available")
    return provider.open(target.storage_key)


def parse_file_ref(ref: str | UUID) -> UUID:
    """Accept only a UUID or its canonical hyphenated text; refuse all else.

    No path, URL, URN, braces, bare-hex or other alternate form is interpreted;
    the refusal never echoes the offending input.
    """
    if isinstance(ref, UUID):
        return ref
    if not isinstance(ref, str) or _UUID_TEXT.fullmatch(ref) is None:
        raise InvalidFileRef("file reference must be a canonical UUID")
    return UUID(ref)


def _require_own_content(scope: Scope, target: StoredObjectRef) -> None:
    """The row must name this scope's own object and carry a checksum."""
    own_key = target.storage_key == f"{scope_prefix(scope)}{target.id}"
    if target.taken_over:
        own_key = not target.storage_key.lstrip("/").startswith(
            ("tenants/", "platform/")
        )
    if target.scope != scope or not own_key:
        raise ForeignScopeFile("file does not belong to the requested scope")
    if _CHECKSUM.fullmatch(target.checksum_sha256) is None:
        raise IntegrityMismatch("recorded checksum is not a sha256 digest")


def open_checked(
    provider: StorageProvider, *, scope: Scope, target: StoredObjectRef
) -> ReadableObject:
    """The whole object, proven to be the row's, before any of it is handed out.

    Past a few megabytes it is held on disk, so a file of any size may pass. The
    caller closes what is returned.
    """
    _require_own_content(scope, target)
    digest, size = hashlib.sha256(), 0
    spool = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        stream = open_object(provider, target=target)
        try:
            # One byte too many is enough to refuse; an endless object stops here.
            while size <= target.size_bytes and (chunk := stream.read(_READ_CHUNK)):
                size += len(chunk)
                digest.update(chunk)
                spool.write(chunk)
        finally:
            stream.close()
        if (
            size != target.size_bytes
            or f"sha256:{digest.hexdigest()}" != target.checksum_sha256
        ):
            raise IntegrityMismatch("stored content is not what was recorded")
    except BaseException:
        spool.close()
        raise
    spool.seek(0)
    return spool


def read_verified(
    provider: StorageProvider,
    *,
    scope: Scope,
    target: StoredObjectRef,
    limit: int,
    allowed_media_types: frozenset[str],
) -> VerifiedFile:
    """Read one file's bytes, proving they are the row's file, within ``limit``.

    Same-scope only: the target's scope must equal ``scope`` and its key must be
    exactly the trusted ``<scope prefix><file id>``. At most ``limit + 1`` bytes
    are ever requested from the provider, so an oversize or unbounded object is
    refused without being buffered. The bytes must then equal the recorded size
    and sha256, and their content-detected media type must equal the recorded
    one and be in ``allowed_media_types``, which is required and may not be empty
    (there is no allow-all default). Persistence-free: the
    caller ends its database phase before calling this.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_VERIFIED_READ_BYTES:
        raise ValueError(
            f"limit must be an integer from 1 to {MAX_VERIFIED_READ_BYTES}"
        )
    if (
        not isinstance(allowed_media_types, frozenset)
        or not allowed_media_types
        or not all(isinstance(item, str) for item in allowed_media_types)
    ):
        raise ValueError("allowed_media_types must be a non-empty frozenset of text")
    if not isinstance(target, StoredObjectRef):
        raise TypeError("target must be a StoredObjectRef")
    _require_own_content(scope, target)
    if target.size_bytes > limit:
        raise ReadLimitExceeded(f"file exceeds the {limit}-byte read limit")

    stream = open_object(provider, target=target)
    try:
        parts: list[bytes] = []
        total = 0
        while total < limit + 1:
            requested = min(_READ_CHUNK, limit + 1 - total)
            chunk = stream.read(requested)
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise IntegrityMismatch("provider returned non-bytes content")
            if len(chunk) > requested:
                raise IntegrityMismatch("provider returned more bytes than requested")
            parts.append(chunk)
            total += len(chunk)
    finally:
        stream.close()
    if total > limit:
        raise ReadLimitExceeded(f"file exceeds the {limit}-byte read limit")
    payload = b"".join(parts)
    if len(payload) != target.size_bytes:
        raise IntegrityMismatch("content length differs from the recorded size")
    checksum = f"sha256:{hashlib.sha256(payload).hexdigest()}"
    if not hmac.compare_digest(checksum, target.checksum_sha256):
        raise IntegrityMismatch("content sha256 differs from the recorded checksum")
    detected = target.detected_media_type
    if not _content_is(io.BytesIO(payload), detected, other_encoding=True):
        if _sniff(io.BytesIO(payload)) is None:
            raise IntegrityMismatch("content has no supported signature")
        raise IntegrityMismatch("content type differs from the recorded type")
    if detected not in allowed_media_types:
        raise ReadTypeNotAllowed(f"media type {detected!r} is not allowed here")
    return VerifiedFile(
        id=target.id,
        scope=scope,
        media_type=detected,
        size_bytes=len(payload),
        checksum_sha256=checksum,
        content=payload,
    )


def _compare(provider: StorageProvider, target: StoredObjectRef) -> Found:
    digest, size = hashlib.sha256(), 0
    try:
        stream = provider.open(target.storage_key)
        try:
            # One byte too many is enough; an endless object stops here.
            while size <= target.size_bytes and (chunk := stream.read(_READ_CHUNK)):
                size += len(chunk)
                digest.update(chunk)
        finally:
            stream.close()
    except ObjectMissing:
        return Found.MISSING
    except StorageUnavailable:
        raise
    except (StorageError, OSError, LookupError) as exc:
        raise StorageUnavailable("the storage did not answer") from exc
    if (
        size != target.size_bytes
        or f"sha256:{digest.hexdigest()}" != target.checksum_sha256
    ):
        return Found.DAMAGED
    return Found.GOOD


def examine_object(
    provider: StorageProvider, *, scope: Scope, target: StoredObjectRef
) -> Found:
    """Read one whole stored file, compare size and sha256, keep nothing.

    Also for a file marked missing or damaged. A difference is read a second
    time before it counts. ``StorageUnavailable``: the storage did not answer,
    which says nothing about the file. Run it outside a database transaction
    where there is a choice.
    """
    _require_provider(target, provider)
    if target.state not in {FileState.AVAILABLE, FileState.MISSING, FileState.DAMAGED}:
        raise InvalidFileState(f"file {target.id} is {target.state}, not checkable")
    try:
        _require_own_content(scope, target)
    except (ForeignScopeFile, IntegrityMismatch):
        # the row can't be opened either, by the same rule
        return Found.DAMAGED
    found = _compare(provider, target)
    if found is Found.DAMAGED:
        found = _compare(provider, target)
    return found


def observe_object(provider: StorageProvider, *, target: StoredObjectRef) -> bool:
    """Observe provider presence without holding a database transaction."""
    _require_provider(target, provider)
    if target.state not in {FileState.AVAILABLE, FileState.MISSING, FileState.DAMAGED}:
        raise InvalidFileState(f"file {target.id} is {target.state}, not reconcilable")
    return provider.exists(target.storage_key)


def delete_object(provider: StorageProvider, *, target: StoredObjectRef) -> bool:
    """Idempotently delete a committed target with no database transaction.

    A taken-over object is never deleted: the application's original stays, and
    ``False`` says so. ``True`` means the object is gone.
    """
    _require_provider(target, provider)
    if target.state == FileState.PURGED:
        return not target.taken_over
    if target.state != FileState.DELETION_PENDING:
        raise InvalidFileState(
            f"file {target.id} must be deletion_pending before physical purge"
        )
    if target.taken_over:
        return False
    provider.delete(target.storage_key)
    return True


def list_objects(provider: StorageProvider, *, scope: Scope) -> tuple[ObjectInfo, ...]:
    """Collect a fail-closed provider observation outside a DB transaction."""
    validate_provider_code(provider.code)
    prefix = scope_prefix(scope)
    observations = tuple(provider.list(prefix))
    for observed in observations:
        if not observed.key.startswith(prefix):
            raise StorageBoundaryViolation(
                f"provider {provider.code!r} returned an object outside "
                "the requested scope prefix"
            )
    return observations


def delete_orphans(
    provider: StorageProvider, *, scope: Scope, keys: tuple[str, ...]
) -> None:
    """Delete a reviewed scope-key set outside a database transaction."""
    validate_provider_code(provider.code)
    prefix = scope_prefix(scope)
    for key in keys:
        if not key.startswith(prefix):
            raise StorageBoundaryViolation(
                "refusing to delete an object outside the requested scope prefix"
            )
    for key in keys:
        provider.delete(key)


@dataclass(frozen=True)
class OrphanRecheckResult:
    """One reviewed key's physical outcome; the caller records it durably."""

    outcome: Literal["referenced", "absent", "too_new", "deleted"]
    observed_last_modified: datetime | None = None


def recheck_and_delete_orphan(
    provider: StorageProvider,
    *,
    scope: Scope,
    key: str,
    expected_provider_code: str,
    older_than: datetime,
    is_referenced: Callable[[str], bool],
) -> OrphanRecheckResult:
    """Recheck one previously authorized orphan and delete it if still eligible.

    The product owns the reviewed plan, its durable pre-delete record, and
    outcome recording. ``is_referenced`` must finish its short database read
    and close that transaction before returning; no provider I/O occurs while
    that read is in progress. References must be checked across provider codes
    and lifecycle states in the product's authoritative file relation.

    This deliberately accepts one key, so a failed delete cannot hide which
    candidate failed. It does not retry or make the database/object-store race
    atomic; the product must stop on an exception and retain its repair record.
    """
    validate_provider_code(provider.code)
    validate_provider_code(expected_provider_code)
    if provider.code != expected_provider_code:
        raise ProviderMismatch("live provider does not match reviewed provider")
    if not key.startswith(scope_prefix(scope)):
        raise StorageBoundaryViolation(
            "refusing to delete an object outside the requested scope prefix"
        )
    if older_than.tzinfo is None or older_than.utcoffset() is None:
        raise ValueError("older_than must be timezone-aware")

    if is_referenced(key):
        return OrphanRecheckResult("referenced")

    # Prefix listing can include lookalikes; only an exact key is eligible.
    observed: ObjectInfo | None = None
    for info in provider.list(key):
        if not info.key.startswith(scope_prefix(scope)):
            raise StorageBoundaryViolation(
                "provider returned an object outside the requested scope prefix"
            )
        if info.key != key:
            continue
        if observed is not None:
            raise StorageBoundaryViolation("provider returned a duplicate object key")
        observed = info
    if observed is None:
        return OrphanRecheckResult("absent")
    if (
        observed.last_modified.tzinfo is None
        or observed.last_modified.utcoffset() is None
    ):
        raise ValueError("object last_modified must be timezone-aware")
    if not observed.last_modified < older_than:
        return OrphanRecheckResult("too_new", observed.last_modified)

    provider.delete(key)
    return OrphanRecheckResult("deleted", observed.last_modified)


def _require_provider(target: StoredObjectRef, provider: StorageProvider) -> None:
    validate_provider_code(provider.code)
    if target.provider_code != provider.code:
        raise ProviderMismatch(
            f"file is stored by {target.provider_code!r}, not {provider.code!r}"
        )


__all__ = [
    "MAX_VERIFIED_READ_BYTES",
    "RECOGNISED_EXTENSIONS",
    "UNKNOWN_MEDIA_TYPE",
    "OPT_IN_EXTENSIONS",
    "NEVER_UPLOADED_EXTENSIONS",
    "fingerprint_existing",
    "open_checked",
    "OrphanRecheckResult",
    "delete_object",
    "delete_orphans",
    "list_objects",
    "observe_object",
    "open_object",
    "parse_file_ref",
    "prepare_upload",
    "read_verified",
    "recheck_and_delete_orphan",
]
