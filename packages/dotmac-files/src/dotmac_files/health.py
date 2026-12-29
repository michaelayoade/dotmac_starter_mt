"""File storage on the health page: where new files go, whether the stored ones
are still there, and what the check of each storage found.

Read from what the check kept: the page never reads a storage itself."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthAction,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.private_records import file_known
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import case, func, select

from dotmac_files.cleanup import StorageNotInstalled, upload_provider
from dotmac_files.contracts import FileState
from dotmac_files.kept import (
    BAD_STATES,
    CHECK_ON,
    CHECK_ROUND_DAYS,
    CHECKED_STATES,
    NONE_THERE,
    UNANSWERED,
    storage_is_right,
)
from dotmac_files.links import linked_files
from dotmac_files.lists import FILE_KIND, LOOK_AFTER
from dotmac_files.models import TenantStorageCheck, TenantStoredFile
from dotmac_files.restored import absent_copies, named_copies

_TROUBLE = {
    UNANSWERED: "The storage doesn't answer: nothing was marked",
    NONE_THERE: (
        "The storage answers, but none of the files known to be there are in it:"
        " nothing was marked"
    ),
}
_CONFIRMED = "Confirmed as right: the next check marks what is not there"


def _stored(context: HealthContext, tenant_id: UUID) -> HealthLine:
    db = context.db
    stored = TenantStoredFile
    live = (
        stored.tenant_id == tenant_id,
        stored.state.in_(CHECKED_STATES),
        stored.deleted_at.is_(None),
        stored.lost_at.is_(None),
    )
    # The page is told no person: the figures count the files anybody may
    # know, and the others are only a number.
    anybody = Viewer(uuid4(), lambda _code: False, STAFF, db=db)
    known = file_known(tenant_id, anybody, stored.id, linked_files)
    # Said once per file first, then counted: the database groups by no
    # sub-query of its own.
    bad = (
        select(stored.state.label("state"), case((known, 1), else_=0).label("seen"))
        .where(*live, stored.state.in_(BAD_STATES))
        .subquery()
    )
    found = {
        (state, bool(open_)): number
        for state, open_, number in db.execute(
            select(bad.c.state, bad.c.seen, func.count()).group_by(
                bad.c.state, bad.c.seen
            )
        )
    }
    said = []
    if missing := found.get((FileState.MISSING, True), 0):
        said.append(f"files not found: {missing}")
    if damaged := found.get((FileState.DAMAGED, True), 0):
        said.append(f"damaged: {damaged}")
    if hidden := sum(n for (_, open_), n in found.items() if not open_):
        said.append(f"{hidden} more, of records not everybody sees")
    never, stored_first, oldest = db.execute(
        select(
            func.count().filter(stored.checked_at.is_(None)),
            func.min(stored.created_at).filter(stored.checked_at.is_(None)),
            func.min(stored.checked_at),
        ).where(*live)
    ).one()
    # A file never checked waits since it was stored, or since checking began
    # here, whichever is later: an upgrade finds old files and no fault.
    began = db.scalar(
        select(func.min(TenantStorageCheck.created_at)).where(
            TenantStorageCheck.tenant_id == tenant_id
        )
    )
    waits = [aware(oldest)] if oldest is not None else []
    if never and began is not None:
        waits.append(max(aware(stored_first), aware(began)))
    days = (datetime.now(UTC) - min(waits)).days if waits else 0
    late = days > resolve(db, CHECK_ROUND_DAYS, tenant_id=tenant_id)
    if never:
        said.append(f"{never} not checked yet")
    elif oldest is not None:
        said.append(f"all checked in the last {days + 1} days")
    if found or late:
        state = NOT_WORKING
    else:
        state = UNKNOWN if never else WORKING
    return HealthLine("Stored files", ", ".join(said) or "none", state)


def _lines(context: HealthContext) -> list[HealthLine]:
    assert context.tenant_id is not None  # an organisation section
    tenant_id = context.tenant_id
    try:
        code = upload_provider(context.db, scope=TenantScope(tenant_id)).code
    except StorageNotInstalled as exc:
        return [HealthLine("New files", str(exc), NOT_WORKING)]
    lines = [HealthLine("New files", code, WORKING)]
    if not resolve(context.db, CHECK_ON, tenant_id=tenant_id):
        lines.append(HealthLine("Stored files", "Checking is switched off", UNKNOWN))
        return lines
    lines.append(_stored(context, tenant_id))
    rows = context.db.scalars(
        select(TenantStorageCheck)
        .where(
            TenantStorageCheck.tenant_id == tenant_id,
            TenantStorageCheck.trouble != "",
        )
        .order_by(TenantStorageCheck.provider_code)
    )
    for row in rows:
        waits = row.trouble == NONE_THERE and row.confirmed_at is None
        confirmed = row.trouble == NONE_THERE and not waits
        lines.append(
            HealthLine(
                row.provider_code,
                _CONFIRMED if confirmed else _TROUBLE.get(row.trouble, row.trouble),
                NOT_WORKING,
                since=row.trouble_since,
                ref=row.provider_code if waits else "",
            )
        )
    # It holds files erased since it was made: it doesn't stay.
    lines.extend(
        HealthLine(
            f"Restored copy of {code}",
            f"Named since the copy of {since:%d %B %Y}: remove it once the files"
            " are back",
            NOT_WORKING,
        )
        for code, since in named_copies()
    )
    lines.extend(
        HealthLine(
            f"Restored copy of {code}",
            "A restored copy is named and isn't there",
            NOT_WORKING,
        )
        for code in absent_copies()
    )
    return lines


def _right_storage(context: HealthContext, ref: str, person_id: str) -> str:
    """The press. The health page asks only its own right, so this one is asked
    here, for the person it is given."""
    assert context.tenant_id is not None
    tenant = context.db.get(Tenant, context.tenant_id)
    party = context.db.get(Party, UUID(person_id))
    if (
        tenant is None
        or party is None
        or not authorize_party(context.db, tenant=tenant, party=party, code=LOOK_AFTER)
    ):
        raise LookupError(ref)
    if not storage_is_right(context.db, TenantScope(context.tenant_id), ref):
        raise LookupError(ref)
    return f"storage {ref}"


HEALTH_SECTION = HealthSection(
    "files.storage",
    LocalizedText("files.health.storage", "File storage"),
    _lines,
    order=70,
    alarm="workday",
    action=HealthAction(
        LocalizedText("files.health.storage_is_right", "The storage is right"),
        _right_storage,
    ),
    page=f"staff:{FILE_KIND.declared.spec.route}",
)

__all__ = ["HEALTH_SECTION"]
