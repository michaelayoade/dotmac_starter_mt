"""Keeping a router's or an OLT's configuration, comparing two, and the raw one.

The content stays sealed in the integrator, handed only to this module. What is
stored here to be read is the masked line. Nothing here puts one back.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from dotmac_network_control import acts, kinds, settings
from dotmac_network_control.config_text import (
    SHOWN_LENGTH,
    blanked,
    compared,
    fingerprint,
    lines_of,
    shown,
)
from dotmac_network_control.models import (
    ConfigComparison,
    ConfigComparisonLine,
    ConfigCopy,
    ConfigDownload,
    ConfigLine,
    Custody,
    DeviceAccess,
)

OWNER: Final = "network_control"
#: Held by nobody until somebody is given it by name.
DOWNLOAD: Final = "network_control.config_copy.download"
#: With its passwords and keys, to put a broken device back.
ORIGINAL: Final = "network_control.config_copy.original"
CAPABILITIES: Final = {
    kind.code: kind.config_capability for kind in kinds.KINDS if kind.config_capability
}
HIDDEN: Final = "hidden"

NOT_THIS: Final = acts.word(
    "refused.no_configuration", "This device has no configuration to keep"
)
GONE: Final = acts.word(
    "refused.configuration_gone", "The stored configuration is no longer kept"
)
OTHER_DEVICE: Final = acts.word(
    "refused.other_device", "Choose a configuration of the same device"
)
NOT_ALLOWED: Final = acts.word(
    "refused.download", "Downloading a configuration is not allowed"
)


class Store(Protocol):
    """The carrier's side of an export."""

    def bring(
        self,
        open_session: Callable[[], AbstractContextManager[Any]],
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        payload: Mapping[str, Any],
        *,
        owner: str,
        expires_at: datetime,
    ) -> Mapping[str, Any]: ...

    def brought(
        self, db: Any, tenant_id: UUID, reference: str, *, owner: str
    ) -> bytes: ...

    def keep_until(
        self,
        db: Any,
        tenant_id: UUID,
        reference: str,
        *,
        owner: str,
        expires_at: datetime,
    ) -> None: ...

    def discard(
        self, db: Any, tenant_id: UUID, reference: str, *, owner: str
    ) -> None: ...


def ask(ctx: ListContext, access_id: UUID) -> None:
    """Keep this device's configuration at the job's next run."""
    access = acts.access_of(ctx, access_id)
    if (
        access is None
        or access.device_type not in CAPABILITIES
        or access.custody != Custody.OK
    ):
        raise ActionRefused(NOT_THIS)
    access.config_asked = True
    ctx.db.flush()


def _due(db: Session, tenant_id: UUID, now: datetime, limit: int) -> list[UUID]:
    every = int(resolve(db, settings.KEEP_EVERY_HOURS, tenant_id=tenant_id))
    due = [DeviceAccess.config_asked.is_(True)]
    if every:
        due.append(DeviceAccess.config_checked_at.is_(None))
        due.append(DeviceAccess.config_checked_at <= now - timedelta(hours=every))
    return list(
        db.scalars(
            select(DeviceAccess.id)
            .where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceAccess.device_type.in_(tuple(CAPABILITIES)),
                DeviceAccess.custody == Custody.OK,
                or_(*due),
            )
            .order_by(
                DeviceAccess.config_asked.desc(),
                DeviceAccess.config_checked_at.asc().nulls_first(),
            )
            .limit(limit)
        )
    )


def run(
    open_session: Callable[[], AbstractContextManager[Any]],
    store: Store,
    tenant_id: UUID,
    now: datetime,
    limit: int = 3,
) -> dict[str, int]:
    """Bring each due device's configuration; keep it when it changed. No
    transaction is open while a device is asked."""
    counts = {"kept": 0, "unchanged": 0, "failed": 0}
    with open_session() as db:
        due = _due(db, tenant_id, now, limit)
    for access_id in due:
        with open_session() as db:
            access = db.get(DeviceAccess, access_id)
            if access is None:
                continue
            days = int(resolve(db, settings.KEEP_DAYS, tenant_id=tenant_id))
            connection, address = access.connection, access.address
            capability = CAPABILITIES[access.device_type]
        ends = now + timedelta(days=days)
        try:
            answer = store.bring(
                open_session,
                tenant_id,
                connection,
                capability,
                {"device_address": address} if address else {},
                owner=OWNER,
                expires_at=ends,
            )
        except LookupError as failed:
            with open_session() as db:
                _checked(db, access_id, now, str(failed)[:120])
            counts["failed"] += 1
            continue
        with open_session() as db:
            what = _keep(db, store, tenant_id, access_id, answer, now, ends)
            _checked(db, access_id, now, None)
        counts[what] += 1
    with open_session() as db:
        prune(db, store, tenant_id, now)
    return counts


def _checked(db: Session, access_id: UUID, now: datetime, failed: str | None) -> None:
    access = db.get(DeviceAccess, access_id)
    if access is not None:
        access.config_checked_at = now
        access.config_failed = failed
        access.config_asked = False


def _newest(db: Session, tenant_id: UUID, access_id: UUID) -> ConfigCopy | None:
    return db.scalar(
        select(ConfigCopy)
        .where(ConfigCopy.tenant_id == tenant_id, ConfigCopy.access_id == access_id)
        .order_by(ConfigCopy.taken_at.desc(), ConfigCopy.id)
        .limit(1)
    )


def _text(db: Any, store: Store, tenant_id: UUID, reference: str) -> str:
    content = store.brought(db, tenant_id, reference, owner=OWNER)
    return content.decode("utf-8", errors="replace")


def _keep(
    db: Session,
    store: Store,
    tenant_id: UUID,
    access_id: UUID,
    answer: Mapping[str, Any],
    now: datetime,
    ends: datetime,
) -> str:
    access = db.get(DeviceAccess, access_id)
    reference = str(answer["reference"])
    assert access is not None
    text = _text(db, store, tenant_id, reference)
    mark = fingerprint(text)
    newest = _newest(db, tenant_id, access_id)
    if newest is not None and newest.fingerprint == mark:
        try:
            store.keep_until(
                db, tenant_id, newest.kept_ref, owner=OWNER, expires_at=ends
            )
        except LookupError:  # the older content is gone: this one replaces it
            newest.kept_ref = reference
        else:
            store.discard(db, tenant_id, reference, owner=OWNER)
        newest.seen_at = now
        return "unchanged"
    lines = lines_of(text)
    copy = ConfigCopy(
        id=uuid4(),
        tenant_id=tenant_id,
        access_id=access_id,
        kept_ref=reference,
        sha256=str(answer.get("sha256", "")),
        fingerprint=mark,
        size=int(answer.get("bytes", 0)),
        line_count=len(lines),
        taken_at=now,
        seen_at=now,
    )
    db.add(copy)
    db.flush()
    db.add_all(
        ConfigLine(
            tenant_id=tenant_id,
            copy_id=copy.id,
            number=number,
            line=HIDDEN if safe is None else safe,
        )
        for number, safe in enumerate(shown(access.device_type, lines), 1)
    )
    db.flush()
    return "kept"


def _drop_comparisons(db: Session, *where: Any) -> None:
    ids = list(db.scalars(select(ConfigComparison.id).where(*where)))
    if ids:
        db.execute(
            delete(ConfigComparisonLine).where(
                ConfigComparisonLine.comparison_id.in_(ids)
            )
        )
        db.execute(delete(ConfigComparison).where(ConfigComparison.id.in_(ids)))


def prune(db: Session, store: Store, tenant_id: UUID, now: datetime) -> int:
    """Remove copies beyond the number or the age set. A device's newest copy
    always stays."""
    if removal_held(db, tenant_id):  # a legal hold
        return 0
    count = int(resolve(db, settings.KEEP_COUNT, tenant_id=tenant_id))
    days = int(resolve(db, settings.KEEP_DAYS, tenant_id=tenant_id))
    gone = 0
    seen: dict[UUID, int] = {}
    for copy in db.scalars(
        select(ConfigCopy)
        .where(ConfigCopy.tenant_id == tenant_id)
        .order_by(ConfigCopy.access_id, ConfigCopy.taken_at.desc(), ConfigCopy.id)
    ).all():
        place = seen[copy.access_id] = seen.get(copy.access_id, 0) + 1
        taken = copy.taken_at
        if taken.tzinfo is None:
            taken = taken.replace(tzinfo=UTC)
        if place == 1 or (place <= count and taken > now - timedelta(days=days)):
            continue
        _drop_comparisons(
            db,
            or_(
                ConfigComparison.newer_id == copy.id,
                ConfigComparison.older_id == copy.id,
            ),
        )
        db.execute(delete(ConfigLine).where(ConfigLine.copy_id == copy.id))
        store.discard(db, tenant_id, copy.kept_ref, owner=OWNER)
        db.delete(copy)
        gone += 1
    db.flush()
    return gone


def _copy(ctx: ListContext, copy_id: UUID) -> ConfigCopy:
    copy = ctx.db.get(ConfigCopy, copy_id)
    if copy is None or copy.tenant_id != ctx.tenant_id:
        raise ActionRefused(GONE)
    return copy


def compare(
    ctx: ListContext, store: Store | None, copy_id: UUID, other_id: UUID
) -> UUID:
    """The two compared, the earlier one first, as lines to be read."""
    one, two = _copy(ctx, copy_id), _copy(ctx, other_id)
    if one.access_id != two.access_id or one.id == two.id:
        raise ActionRefused(OTHER_DEVICE)
    older, newer = sorted((one, two), key=lambda c: (c.taken_at, str(c.id)))
    access = acts.access_of(ctx, one.access_id)
    if access is None or store is None:
        raise ActionRefused(GONE)
    try:
        texts = [
            _text(ctx.db, store, ctx.tenant_id, c.kept_ref) for c in (older, newer)
        ]
    except LookupError:
        raise ActionRefused(GONE)
    lines = compared(access.device_type, *texts)
    _drop_comparisons(
        ctx.db,
        ConfigComparison.older_id == older.id,
        ConfigComparison.newer_id == newer.id,
    )
    made = ConfigComparison(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        newer_id=newer.id,
        older_id=older.id,
        differences=sum(mark != "same" for mark, _ in lines),
        made_at=ctx.now,
    )
    ctx.db.add(made)
    ctx.db.flush()
    ctx.db.add_all(
        ConfigComparisonLine(
            tenant_id=ctx.tenant_id,
            comparison_id=made.id,
            number=number,
            mark=mark,
            line=line[:SHOWN_LENGTH],
        )
        for number, (mark, line) in enumerate(lines, 1)
    )
    ctx.db.flush()
    return made.id


def raw(
    ctx: ListContext,
    store: Store,
    copy_id: UUID,
    reason: str,
    *,
    original: bool = False,
) -> bytes:
    """The configuration to take away, passwords and keys blanked unless it is
    the original. Each has its own right, needs a reason and leaves a record."""
    reason = reason.strip()
    if not ctx.can(ORIGINAL if original else DOWNLOAD) or not reason:
        raise ActionRefused(NOT_ALLOWED)
    copy = _copy(ctx, copy_id)
    try:
        content = store.brought(ctx.db, ctx.tenant_id, copy.kept_ref, owner=OWNER)
    except LookupError:
        raise ActionRefused(GONE)
    ctx.db.add(
        ConfigDownload(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            access_id=copy.access_id,
            sha256=copy.sha256,
            copy_taken_at=copy.taken_at,
            downloaded_by=str(ctx.actor_id),
            downloaded_at=ctx.now,
            reason=(f"original: {reason}" if original else reason)[:500],
        )
    )
    ctx.db.flush()
    if original:
        return content
    access = ctx.db.get(DeviceAccess, copy.access_id)
    kind = access.device_type if access is not None else ""
    return blanked(kind, content.decode("utf-8", "replace")).encode()


__all__ = [
    "CAPABILITIES",
    "DOWNLOAD",
    "ORIGINAL",
    "Store",
    "ask",
    "compare",
    "prune",
    "raw",
    "run",
]
