"""What a general PDF may load.

A document may use two sources and no other:

* ``data:`` URIs already inside it,
* a stored file, written ``stored-file:<uuid>`` and read through the
  :class:`FileAssets` the caller composes, for a stated organisation, module
  and purpose.

Nothing is fetched from an address, outside or local: a picture is a file in the
app. What an asset is comes from its bytes, never from a declared type.
"""

from __future__ import annotations

import base64
import binascii
import time
from dataclasses import dataclass
from typing import Final, Protocol
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import UUID

from dotmac_kernel.cache import TenantScope

from dotmac_document_rendering.content import (
    NoDecoder,
    TooManyPixels,
    Unusable,
    image_pixels,
    media_type_of,
)

STORED_FILE_SCHEME: Final[str] = "stored-file"
#: Written before a reference in a template: ``optional:stored-file:<uuid>``.
#: Without it an asset is required.
OPTIONAL_PREFIX: Final[str] = "optional:"


class PdfRefused(Exception):
    """The document was not made. ``code`` is stable; no URL query is quoted."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class AssetAccess:
    """Which organisation is reading, and for which declared file use."""

    scope: TenantScope
    use_code: str  # "module.purpose"


class FileAssets(Protocol):
    """Stored files, read through the files owner.

    The caller composes it over the files module's ``file_read_targets`` and
    ``read_files``, with its own session and providers::

        def read(self, access, file_id, *, max_bytes):
            targets = file_read_targets(db, scope=access.scope,
                use_code=access.use_code, file_ids=[file_id])
            return read_files(providers, scope=access.scope,
                use_code=access.use_code, targets=targets,
                max_total_bytes=max_bytes, max_file_bytes=max_bytes)[0].content
    """

    def read(self, access: AssetAccess, file_id: UUID, *, max_bytes: int) -> bytes:
        """Return the verified content, or raise.

        It must raise for a file of another organisation or another use, and
        before reading more than ``max_bytes``.
        """
        ...


def file_assets_violations(
    files: FileAssets,
    access: AssetAccess,
    *,
    readable: UUID,
    other_organisation: UUID,
    unknown: UUID,
) -> tuple[str, ...]:
    """What a reader does that the contract forbids; empty means it conforms.

    ``readable`` is a file of at least two bytes that ``access`` may read, and
    ``other_organisation`` one that exists in another organisation. No read asks
    for more than the PDF maker's own limit for one asset.
    """
    limit = AssetPolicy().max_asset_bytes

    def refuses(file_id: UUID, max_bytes: int) -> bool:
        try:
            files.read(access, file_id, max_bytes=max_bytes)
        except Exception:
            return True
        return False

    found: list[str] = []
    if refuses(readable, limit):
        found.append("a readable file is refused")
    if not refuses(readable, 1):
        found.append("max_bytes is not honoured")
    if not refuses(other_organisation, limit):
        found.append("another organisation's file is read")
    if not refuses(unknown, limit):
        found.append("an unknown file is read")
    return tuple(found)


@dataclass(frozen=True, slots=True)
class AssetPolicy:
    max_asset_bytes: int = 2 * 1024 * 1024
    max_combined_bytes: int = 8 * 1024 * 1024
    max_assets: int = 32
    max_image_pixels: int = 25_000_000
    max_combined_image_pixels: int = 50_000_000


@dataclass(frozen=True, slots=True)
class Asset:
    content: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class OmittedAsset:
    """An optional asset that was left out. No data bytes and no URL query."""

    reference: str
    reason: str


class _Skipped(Exception):
    """Makes the engine leave an optional asset out. Not a refusal."""


def _reference(url: str) -> str:
    """What may be written down about an asset: no data, password or query."""
    scheme = url.partition(":")[0].lower()[:20]
    if scheme in {"data", STORED_FILE_SCHEME}:
        return "data:" if scheme == "data" else url[:500]
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return f"{scheme}:"
    if scheme in ("http", "https"):
        if not parts.hostname:
            return f"{scheme}:"
        host = parts.hostname if port is None else f"{parts.hostname}:{port}"
    else:
        host = parts.netloc
    reference = f"{parts.scheme}://{host}{parts.path}"[:500]
    return f"{scheme}:" if "@" in reference else reference


class AssetLoader:
    """One render's loader. Every refusal is kept, so none can be swallowed."""

    def __init__(
        self,
        policy: AssetPolicy,
        *,
        files: FileAssets | None,
        deadline: float,
        access: AssetAccess | None = None,
    ) -> None:
        self.policy = policy
        self.refusals: list[PdfRefused] = []
        self.omitted: dict[str, OmittedAsset] = {}
        self._files = files
        self._access = access
        self._deadline = deadline
        self._cache: dict[str, Asset] = {}
        self._failed: dict[str, str] = {}
        self._read_so_far = 0
        self._pixels_so_far = 0

    def load(self, url: str) -> Asset:
        # A refused document loads nothing more.
        if self.refusals:
            raise self.refusals[0]
        if url in self._failed:
            raise _Skipped(self._failed[url])
        optional = url.lower().startswith(OPTIONAL_PREFIX)
        source = url[len(OPTIONAL_PREFIX) :] if optional else url
        try:
            return self._load(url, source)
        except PdfRefused as exc:
            refused = exc
        except Exception:
            # The engine swallows a failed load, so it is recorded here too.
            refused = PdfRefused("asset_invalid", "an asset could not be read")
        self._failed[url] = refused.code
        if optional and refused.code != "time_limit":
            self._omit(source, refused.code)
            raise _Skipped(refused.code)
        self.refusals.append(refused)
        raise refused

    def unusable(self, url: str) -> None:
        """The engine loaded this asset but could not use it."""
        if url in self._failed:
            return
        self._failed[url] = "asset_unusable"
        if url.lower().startswith(OPTIONAL_PREFIX):
            self._omit(url[len(OPTIONAL_PREFIX) :], "asset_unusable")
        else:
            self.refusals.append(
                PdfRefused("asset_unusable", "a required asset could not be used")
            )

    def _omit(self, source: str, reason: str) -> None:
        reference = _reference(source)
        self.omitted[reference] = OmittedAsset(reference, reason)

    def remaining(self) -> float:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise PdfRefused("time_limit", "making the document took too long")
        return left

    def _load(self, key: str, url: str) -> Asset:
        self.remaining()
        if key in self._cache:
            return self._cache[key]
        # Failed loads count too: each one was work and perhaps a request.
        if len(self._cache) + len(self._failed) >= self.policy.max_assets:
            raise PdfRefused("too_many_assets", "the document uses too many assets")
        scheme = url.partition(":")[0].lower()
        if scheme == "data":
            content = self._data(url)
        elif scheme == STORED_FILE_SCHEME:
            content = self._stored(url)
        else:
            raise PdfRefused(
                "source_not_allowed",
                "an asset is neither a stored file nor inside the document",
            )
        asset = self._admit(content)
        self._cache[key] = asset
        return asset

    def _admit(self, content: bytes) -> Asset:
        self._check_size(len(content))
        media_type = media_type_of(content)
        if media_type is None:
            raise PdfRefused(
                "asset_type_not_allowed",
                "an asset is not an image, font or stylesheet",
            )
        try:
            if media_type.startswith("image/"):
                left = self.policy.max_combined_image_pixels - self._pixels_so_far
                self._pixels_so_far += image_pixels(
                    content,
                    media_type,
                    max_pixels=min(self.policy.max_image_pixels, left),
                )
        except TooManyPixels:
            raise PdfRefused(
                "image_too_large", "an image has too many pixels"
            ) from None
        except Unusable:
            raise PdfRefused("asset_unusable", "an asset cannot be decoded") from None
        except NoDecoder:
            raise PdfRefused(
                "engine_unavailable", "no PDF engine is installed on this system"
            ) from None
        self._read_so_far += len(content)
        return Asset(content, media_type)

    def _check_size(self, size: int) -> None:
        if (
            size > self.policy.max_asset_bytes
            or size > self.policy.max_combined_bytes - self._read_so_far
        ):
            raise PdfRefused("asset_too_large", "an asset is larger than allowed")

    def _data(self, url: str) -> bytes:
        header, comma, payload = url.partition(":")[2].partition(",")
        if not comma:
            raise PdfRefused("asset_invalid", "a data asset is not well formed")
        # Base64 is 4 characters per 3 bytes: refuse before decoding.
        self._check_size(len(payload) // 4 - 2)
        content = unquote_to_bytes(payload)
        fields = [item.strip().lower() for item in header.split(";")]
        if "base64" in fields[1:]:
            try:
                content = base64.b64decode(b"".join(content.split()), validate=True)
            except (binascii.Error, ValueError):
                raise PdfRefused(
                    "asset_invalid", "a data asset is not well formed"
                ) from None
        return content

    def _stored(self, url: str) -> bytes:
        reference = url.partition(":")[2]
        try:
            file_id = UUID(reference)
        except ValueError:
            raise PdfRefused(
                "file_not_available", "a stored file reference is not valid"
            ) from None
        unavailable = PdfRefused("file_not_available", "a stored file is not available")
        if (
            self._files is None
            or self._access is None
            or str(file_id) != reference.lower()
        ):
            raise unavailable
        try:
            return self._files.read(
                self._access, file_id, max_bytes=self.policy.max_asset_bytes
            )
        except Exception:
            raise unavailable from None


__all__ = [
    "OPTIONAL_PREFIX",
    "STORED_FILE_SCHEME",
    "Asset",
    "AssetAccess",
    "AssetLoader",
    "AssetPolicy",
    "FileAssets",
    "OmittedAsset",
    "PdfRefused",
    "file_assets_violations",
]
