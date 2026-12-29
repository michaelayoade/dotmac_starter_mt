"""The one strict road for a file sent by somebody outside the organisation.

The owner of the record declares ``outsider_use(...)``, contributes its ``use``
to ``files.uses`` and calls ``receive``. It proves the record is the sender's
(``theirs``, asked again under the lock), takes the type from the bytes and
never from the name, keeps no name of the sender's, and holds a limit per record
and per hour. Such a file is stored closed: staff see it through the record,
``read_own`` gives it back to its sender, and nobody else is given a road.
Serve it with ``download_headers``: it is downloaded, never shown as a page.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_files.contracts import UnsafeFile, VerifiedFile
from dotmac_files.links import attach_file
from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_files.physical import (
    _MEDIA_BY_EXTENSION,
    _detect_media_type,
    prepare_upload,
    read_verified,
)
from dotmac_files.providers import StorageProvider
from dotmac_files.service import (
    active_links,
    get_file,
    require_uploader,
    stage_file,
    verified_read_target,
)
from dotmac_files.uses import SETTINGS_DOMAIN, FileUse, file_policy, media_types

#: ``(lock) -> None``: raises unless the record is the sender's; with ``lock``
#: it holds the record until the save ends.
Theirs = Callable[[bool], None]


class OutsiderLimit(UnsafeFile):
    """The record, or this hour, takes no more files of this sender."""


@dataclass(frozen=True)
class OutsiderUse:
    use: FileUse
    per_record: SettingSpec[Any]
    per_hour: SettingSpec[Any]


def outsider_use(
    code: str,
    label: str,
    *,
    extensions: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".pdf"),
    max_bytes: int = 5 * 1024 * 1024,
    per_record: int = 20,
    per_hour: int = 30,
    choosable: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf"),
    csv_refuse_formulas: bool = True,
    keeping_time: bool = False,
) -> OutsiderUse:
    use = FileUse(
        code=code,
        label=label,
        extensions=extensions,
        max_bytes=max_bytes,
        max_bytes_ceiling=20 * 1024 * 1024,
        choosable=choosable,
        csv_refuse_formulas=csv_refuse_formulas,
        check_content=True,
        tenant_only=True,
        keeping_time=keeping_time,
    )

    def limit(name: str, value: int, what: str) -> SettingSpec[Any]:
        return SettingSpec(
            domain=SETTINGS_DOMAIN,
            key=f"{code}.{name}",
            value_type=SettingValueType("integer"),
            default=value,
            label=f"{label}: {what}",
            description="Sent by somebody outside the organisation.",
            min_value=1,
            max_value=200,
        )

    found = OutsiderUse(
        use,
        limit("per_record", per_record, "most files on one record"),
        limit("per_hour", per_hour, "most files from one sender in an hour"),
    )
    register_specs([found.per_record, found.per_hour])
    return found


def _limits(
    db: Session,
    *,
    scope: TenantScope,
    kind: OutsiderUse,
    record_type: str,
    record_id: UUID,
    sender_id: UUID,
    now: datetime,
) -> None:
    def most(spec: SettingSpec[Any]) -> int:
        return int(resolve(db, spec, tenant_id=scope.tenant_id))

    sent = (
        select(func.count())
        .select_from(TenantStoredFile)
        .where(
            TenantStoredFile.tenant_id == scope.tenant_id,
            TenantStoredFile.use_code == kind.use.code,
        )
    )
    on_record = sent.join(
        TenantFileLink, TenantFileLink.file_id == TenantStoredFile.id
    ).where(
        TenantFileLink.tenant_id == scope.tenant_id,
        TenantFileLink.record_type == record_type,
        TenantFileLink.record_id == record_id,
        TenantFileLink.released_at.is_(None),
    )
    if (db.scalar(on_record) or 0) >= most(kind.per_record):
        raise OutsiderLimit("no more files can be added here")
    lately = sent.where(
        TenantStoredFile.uploaded_by == sender_id,
        TenantStoredFile.created_at > now - timedelta(hours=1),
    )
    if (db.scalar(lately) or 0) >= most(kind.per_hour):
        raise OutsiderLimit("too many files in an hour; try later")


def receive(
    db: Session,
    *,
    provider: StorageProvider,
    scope: TenantScope,
    kind: OutsiderUse,
    record_type: str,
    record_id: UUID,
    sender_id: UUID,
    chunks: Iterable[bytes],
    theirs: Theirs,
    now: datetime,
    name: str = "",
) -> UUID:
    """Store one file and hang it on the record. Returns the file id. The
    caller commits; a refusal leaves no row. ``name`` (without its ending) is
    the program's own, never what a sender called it."""
    theirs(False)
    where: dict[str, Any] = {
        "scope": scope,
        "kind": kind,
        "record_type": record_type,
        "record_id": record_id,
        "sender_id": sender_id,
        "now": now,
    }
    _limits(db, **where)
    policy = file_policy(db, scope=scope, use_code=kind.use.code)
    held = bytearray()
    for chunk in chunks:
        held += chunk
        if len(held) > policy.max_bytes:
            raise UnsafeFile(f"file exceeds the {policy.max_bytes}-byte limit")
    media = _detect_media_type(io.BytesIO(bytes(held)))
    extension = next(
        (
            suffix
            for suffix, found in _MEDIA_BY_EXTENSION.items()
            if found == media and suffix in policy.allowed_extensions
        ),
        None,
    )
    if extension is None:
        raise UnsafeFile("this kind of file is not accepted")
    prepared = prepare_upload(
        provider,
        scope=scope,
        policy=policy,
        original_filename=f"{name or 'file'}{extension}",
        declared_media_type=media,
        chunks=(bytes(held),),
        uploaded_by=sender_id,
    )
    theirs(True)
    # one sender's saves in turn, so the hour's count holds
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(sender_id)))))
    _limits(db, **where)
    stored = stage_file(db, prepared=prepared)
    attach_file(
        db,
        scope=scope,
        file_id=stored.id,
        record_type=record_type,
        record_id=record_id,
        now=now,
        linked_by=sender_id,
    )
    return stored.id


def read_own(
    db: Session,
    *,
    provider: StorageProvider,
    scope: TenantScope,
    kind: OutsiderUse,
    record_type: str,
    record_id: UUID,
    file_id: UUID,
    sender_id: UUID,
    theirs: Theirs,
) -> VerifiedFile:
    """The sender's own file back, while the record is still theirs."""
    theirs(False)
    require_uploader(db, scope=scope, file_id=file_id, person_id=sender_id)
    if get_file(db, scope=scope, file_id=file_id).use_code != kind.use.code or not any(
        link.record_type == record_type and link.record_id == record_id
        for link in active_links(db, scope=scope, file_id=file_id)
    ):
        raise UnsafeFile("there is no such file here")
    target = verified_read_target(db, scope=scope, file_ref=file_id)
    return read_verified(
        provider,
        scope=scope,
        target=target,
        limit=kind.use.max_bytes_ceiling,
        allowed_media_types=media_types(kind.use.permitted),
    )


def download_headers(media_type: str) -> dict[str, str]:
    """A download, never a page: our own name, no guessing of the type."""
    extension = next(
        (s for s, found in _MEDIA_BY_EXTENSION.items() if found == media_type), ""
    )
    return {
        "Content-Disposition": f'attachment; filename="file{extension}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Cache-Control": "no-store",
    }


__all__ = [
    "OutsiderLimit",
    "OutsiderUse",
    "Theirs",
    "download_headers",
    "outsider_use",
    "read_own",
    "receive",
]
