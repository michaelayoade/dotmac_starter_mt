"""A staff person's own picture.

Only a picture made anew here is stored or shown: the size is read from the
header first, it is turned as the camera meant it, cut square, made small and
written without anything the sent file carried (place, device, time). The sent
file is never kept. Replacing, removing and leaving take the picture out of
sight at once; the stored bytes follow the files' own cleanup rules."""

from __future__ import annotations

import io
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_files.cleanup import (
    StorageNotInstalled,
    installed_provider,
    upload_provider,
)
from dotmac_files.contracts import UnsafeFile, VerifiedFile
from dotmac_files.links import attach_file, release_file_link
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_files.physical import prepare_upload, read_verified
from dotmac_files.providers import StorageError
from dotmac_files.service import stage_file, verified_read_target
from dotmac_files.uses import SETTINGS_DOMAIN, FileUse, file_policy

GIVEN_ACTION = "files.staff_photo.given"
REMOVED_ACTION = "files.staff_photo.removed"
REMOVE_RIGHT = "files.staff_photo.remove"
#: The record a picture hangs on: the person, not a row of another module.
_RECORD = "kernel.person"
_SIDE = 256

PHOTO_USE = FileUse(
    code="files.staff_photo",
    label="Staff photos",
    extensions=(".jpg", ".jpeg", ".png"),
    max_bytes=5 * 1024 * 1024,
    max_bytes_ceiling=20 * 1024 * 1024,
    choosable=(".jpg", ".jpeg", ".png"),
    check_content=True,
    tenant_only=True,
)
STAFF_PHOTOS: SettingSpec[Any] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="staff_photos",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Staff photos",
    description="Staff may give a photo of themselves. Everybody on the staff sees it.",
)
MOST_PIXELS: SettingSpec[Any] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="staff_photo_max_pixels",
    value_type=SettingValueType("integer"),
    default=40_000_000,
    label="Staff photos: most pixels accepted",
    description="A small file can unfold into a very large picture.",
    min_value=100_000,
    max_value=100_000_000,
)
register_specs([STAFF_PHOTOS, MOST_PIXELS])


def offered(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, STAFF_PHOTOS, tenant_id=tenant_id))


def remake(content: bytes, *, most_pixels: int) -> bytes:
    """A new small square JPEG holding the picture and nothing else."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise UnsafeFile("photos can't be read here") from None
    too_large = "the picture is too large"
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG"]) as sent:
            # the header alone says the size: nothing is unfolded yet
            if sent.width * sent.height > most_pixels:
                raise UnsafeFile(too_large)
            turned = ImageOps.exif_transpose(sent).convert("RGBA")
            fitted = ImageOps.fit(turned, (_SIDE, _SIDE))
    except UnsafeFile:
        raise
    except Image.DecompressionBombError:
        raise UnsafeFile(too_large) from None
    except Exception:
        raise UnsafeFile("this is not a JPEG or PNG picture") from None
    clean = Image.new("RGB", (_SIDE, _SIDE), "white")
    clean.paste(fitted, mask=fitted.getchannel("A"))
    out = io.BytesIO()
    clean.save(out, format="JPEG", quality=85)
    return out.getvalue()


def _held(db: Session, tenant_id: UUID, party_ids: Sequence[UUID]) -> Any:
    return (
        select(
            TenantFileLink.record_id, TenantFileLink.file_id, TenantFileLink.linked_at
        )
        .join(TenantStoredFile, TenantStoredFile.id == TenantFileLink.file_id)
        .where(
            TenantFileLink.tenant_id == tenant_id,
            TenantFileLink.record_type == _RECORD,
            TenantFileLink.record_id.in_(party_ids),
            TenantFileLink.released_at.is_(None),
            TenantStoredFile.use_code == PHOTO_USE.code,
        )
    )


def versions(
    db: Session, tenant_id: UUID, party_ids: Sequence[UUID]
) -> dict[UUID, str]:
    if not party_ids or not offered(db, tenant_id):
        return {}
    return {
        row.record_id: str(int(row.linked_at.timestamp() * 1000))
        for row in db.execute(_held(db, tenant_id, party_ids))
    }


def _audit(
    db: Session, tenant_id: UUID, actor: UUID, party_id: UUID, action: str
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor,
        actor_type="user",
        action=action,
        entity_type="party",
        entity_id=str(party_id),
    )


def _release(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    held = db.execute(_held(db, tenant_id, [party_id])).all()
    for row in held:
        release_file_link(
            db,
            scope=TenantScope(tenant_id),
            file_id=row.file_id,
            record_type=_RECORD,
            record_id=party_id,
            now=datetime.now(UTC),
        )
    return bool(held)


def remove(db: Session, tenant_id: UUID, party_id: UUID, actor: UUID) -> None:
    """Also what ends it when employment ends; nothing held is nothing done."""
    if _release(db, tenant_id, party_id):
        _audit(db, tenant_id, actor, party_id, REMOVED_ACTION)


def give(db: Session, tenant_id: UUID, party_id: UUID, content: bytes) -> None:
    """The signed-in person's own: ``party_id`` is who gives it and whom it
    shows. A refusal leaves what they had."""
    if not offered(db, tenant_id):
        raise ConflictError("Staff photos are not used here.", code="file_refused")
    scope = TenantScope(tenant_id)
    policy = file_policy(db, scope=scope, use_code=PHOTO_USE.code)
    if len(content) > policy.max_bytes:
        raise ConflictError("The file is too large.", code="file_refused")
    try:
        picture = remake(
            content,
            most_pixels=int(resolve(db, MOST_PIXELS, tenant_id=tenant_id)),
        )
        prepared = prepare_upload(
            upload_provider(db, scope=scope),
            scope=scope,
            policy=policy,
            original_filename="photo.jpg",
            declared_media_type="image/jpeg",
            chunks=(picture,),
            uploaded_by=party_id,
        )
    except UnsafeFile as refused:
        raise ConflictError(str(refused), code="file_refused") from None
    except (StorageError, StorageNotInstalled):
        raise ConflictError("The file could not be stored.", code="storage") from None
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(party_id)))))
    _release(db, tenant_id, party_id)
    stored = stage_file(db, prepared=prepared)
    attach_file(
        db,
        scope=scope,
        file_id=stored.id,
        record_type=_RECORD,
        record_id=party_id,
        now=datetime.now(UTC),
        linked_by=party_id,
    )
    _audit(db, tenant_id, party_id, party_id, GIVEN_ACTION)


def read(db: Session, tenant_id: UUID, party_id: UUID) -> VerifiedFile | None:
    """The current picture, or ``None``: off and no photo are one answer."""
    if not offered(db, tenant_id):
        return None
    row = db.execute(_held(db, tenant_id, [party_id])).first()
    if row is None:
        return None
    scope = TenantScope(tenant_id)
    try:
        target = verified_read_target(db, scope=scope, file_ref=row.file_id)
        return read_verified(
            installed_provider(target.provider_code),
            scope=scope,
            target=target,
            limit=PHOTO_USE.max_bytes_ceiling,
            allowed_media_types=frozenset({"image/jpeg"}),
        )
    except (StorageError, StorageNotInstalled, UnsafeFile):
        return None


__all__ = [
    "GIVEN_ACTION",
    "MOST_PIXELS",
    "PHOTO_USE",
    "REMOVED_ACTION",
    "REMOVE_RIGHT",
    "STAFF_PHOTOS",
    "give",
    "offered",
    "read",
    "remake",
    "remove",
    "versions",
]
