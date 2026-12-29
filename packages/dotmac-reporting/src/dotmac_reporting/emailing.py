"""A person e-mails a report. To a colleague goes a link that asks for sign-in,
so what they see is worked out as them. To anybody else goes the file itself,
which takes the data's export right and is sent only after it was shown: who,
when and to whom is recorded. No list of addresses is kept, and nothing is sent
that a person did not press for. One thing only goes without a press, off at
the start: a compliance duty sending its own file (``duty_files``).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_files import DeclaredFileStore, StorageProvider
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.lists import purpose_key
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, outside_address
from dotmac_kernel.person_now import person_now
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_reporting import access, exports, figures
from dotmac_reporting.datasets import Viewer, find_dataset
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused
from dotmac_reporting.models import SavedView

ATTACHMENT_KIND: Final = "reporting_export"
LINK_SENT: Final = "reporting.report.emailed"
FILE_SENT: Final = "reporting.export.emailed"
_ADDRESS: Final = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+$")


def address_of(typed: str) -> str:
    """One address, or the reason it is none."""
    said = typed.strip()
    if len(said) > 254 or not _ADDRESS.fullmatch(said):
        raise ReportingRefused("give one e-mail address")
    return said


def colleague(db: Session, scope: TenantScope, address: str) -> UUID | None:
    """The member of staff who works here now and has this address."""
    found = db.scalars(
        select(Party.id).where(
            Party.tenant_id == scope.tenant_id,
            func.lower(Party.email) == address.lower(),
        )
    ).all()
    return next(
        (
            person
            for person in found
            if person_now(db, scope.tenant_id, person, STAFF) is not None
        ),
        None,
    )


def _sender(db: Session, scope: TenantScope, person_id: UUID) -> str:
    person = db.get(Party, person_id)
    return "" if person is None else str(person.display_name)


@dataclass(frozen=True, slots=True)
class Queued:
    dispatch_id: UUID
    #: When this very file was already sent there; ``None``: queued now.
    earlier: datetime | None


def _earlier(queued: Any, now: datetime) -> datetime:
    return getattr(queued.dispatch, "created_at", None) or now


def shown_seal(
    scope: TenantScope, person_id: UUID, export_id: str, address: str
) -> str:
    """That this person was shown this very file before sending it there."""
    said = f"{scope.tenant_id}|{person_id}|{export_id}|{address.lower()}"
    key = purpose_key("reporting.email_shown")
    return hmac.new(key, said.encode(), hashlib.sha256).hexdigest()


def send_link(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    to: UUID,
    address: str,
    ref: str,
    dataset_code: str,
    title: str,
    path: str,
    now: datetime,
) -> datetime | None:
    """``path``: the report's own address. Refused when the colleague could not
    open it: a link that shows nothing tells nobody anything."""
    access.require_account(db, scope, viewer)
    theirs = access.signed_in_viewer(db, scope, to, STAFF)
    dataset = None if theirs is None else find_dataset(dataset_code, theirs)
    may = (
        theirs is not None
        and theirs.holds(figures.READ)
        and dataset is not None
        and theirs.holds(dataset.permission)
    )
    if may and ref.startswith("view:"):
        row = db.get(SavedView, UUID(ref.removeprefix("view:")))
        may = (
            row is not None
            and row.tenant_id == scope.tenant_id
            and figures.visible_to(row, to, figures.roles_of(db, scope.tenant_id, to))
        )
    if not may:
        raise ReportingRefused("this colleague may not open this report")
    link = outside_address(db, scope.tenant_id, path)
    if "://" not in link:
        raise ReportingRefused(ADDRESS_NOT_SET.default)
    queued = create_dispatch(
        db,
        scope.tenant_id,
        idempotency_key=f"report-link:{viewer.person_id}:{to}:{now:%Y%m%d%H%M}:{ref}"[
            :200
        ],
        on_conflict="return_existing",
        channel="email",
        category="report",
        address=address,
        template_provenance="reporting:emailed",
        subject=title[:200],
        text=(
            f"{_sender(db, scope, viewer.person_id)} sent you the report "
            f"{title}. Sign in to see it: {link}"
        ),
    )
    if not queued.created:
        return _earlier(queued, now)
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=str(viewer.person_id),
        action=LINK_SENT,
        entity_type="reporting.report",
        entity_id=ref[:120],
        details={"to_person": str(to), "to": address},
    )
    return None


def send_file(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    export_id: UUID,
    address: str,
    now: datetime,
    words: str = "",
) -> Queued:
    """The file the person was shown, to one address outside; ``words`` say who
    sends it where no person pressed."""
    row, _ = exports.openable(
        db, scope=scope, viewer=viewer, export_id=export_id, now=now
    )
    name = row.file_name or f"report.{row.file_format}"
    queued = create_dispatch(
        db,
        scope.tenant_id,
        idempotency_key=f"report-file:{row.id}:{address.lower()}"[:200],
        on_conflict="return_existing",
        channel="email",
        category="report",
        address=address,
        template_provenance="reporting:emailed",
        subject=name,
        text=words
        or f"{_sender(db, scope, viewer.person_id)} sent you the attached file.",
        attachments=(
            AttachmentRef(
                ATTACHMENT_KIND,
                str(row.id),
                name,
                exports.media_of(row.file_format),
            ),
        ),
    )
    if not queued.created:
        return Queued(queued.dispatch_id, _earlier(queued, now))
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=str(viewer.person_id),
        action=FILE_SENT,
        entity_type="reporting.export",
        entity_id=str(row.id),
        details={"dataset": row.dataset_code, "to": address},
    )
    return Queued(queued.dispatch_id, None)


def export_attachment(files: StorageProvider) -> Callable[[Any], bytes]:
    """The resolver for :data:`ATTACHMENT_KIND`. It asks again, at delivery,
    that the sender may still have the file."""
    store = DeclaredFileStore(files, exports.EXPORT_USE)

    def resolve(context: Any) -> bytes:
        scope = TenantScope(context.tenant_id)
        export_id = UUID(context.ref.ref)
        row = context.db.get(exports.ExportRecord, export_id)
        if row is None or row.tenant_id != context.tenant_id:
            raise LookupError("the file is gone")
        viewer = access.signed_in_viewer(context.db, scope, row.requested_by, STAFF)
        if viewer is None:
            raise LookupError("whoever sent it can no longer have it")
        try:
            row, _ = exports.openable(
                context.db,
                scope=scope,
                viewer=viewer,
                export_id=export_id,
                now=datetime.now(UTC),
            )
        except (ReportingRefused, ReportingNotFound):
            raise LookupError("whoever sent it can no longer have it") from None
        target = store.read_target(context.db, scope=scope, file_ref=row.file_ref)
        return store.read_checked(scope=scope, target=target).content

    return resolve


__all__ = [
    "ATTACHMENT_KIND",
    "address_of",
    "colleague",
    "export_attachment",
    "send_file",
    "send_link",
]
