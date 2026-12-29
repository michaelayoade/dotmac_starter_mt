"""The file of a compliance duty, made from a published layout and, where the
duty says so, sent to its one address. The duty's side is compliance's; here
only what makes and sends, with the rights of the person the duty names."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.datasets import Dataset, Viewer
from dotmac_kernel.delivery_models import (
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_requeue import outcome_is_unknown
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_reporting import access, emailing, exports, layouts
from dotmac_reporting.datasets import find_dataset
from dotmac_reporting.errors import ReportingRefused

#: A message still waiting after this long may have gone: nobody can say.
UNSETTLED: Final = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Made:
    content: bytes
    #: Empty: its checks found nothing.
    faults: str
    export_id: UUID
    #: ``csv``, ``xlsx``: what the file's name ends with.
    kind: str
    #: Its layout has a new version the person has not confirmed.
    unconfirmed: bool = False
    #: Every right whoever opens the file holds. None: nothing was made.
    rights: tuple[str, ...] = ()
    #: The data's fields the file carries.
    fields: tuple[str, ...] = ()
    #: The list whose rights can't be said.
    unknown: str = ""
    #: The file may hold an amount; False only where its data says it holds none.
    money: bool = True


def _viewer(db: Session, scope: TenantScope, person_id: UUID):  # type: ignore[no-untyped-def]
    viewer = access.signed_in_viewer(db, scope, person_id, STAFF)
    if viewer is None:
        raise ReportingRefused("the person the duty's file is made as is not there")
    return viewer


def _whole(db: Session, scope: TenantScope, viewer: Viewer):  # type: ignore[no-untyped-def]
    """The layouts whose data this person sees all of: a part never goes out as
    the whole."""
    for found in layouts.offered(db, scope=scope, viewer=viewer):
        data = find_dataset(found.data, viewer)
        if data is None or (data.sees_all and not viewer.holds(data.sees_all)):
            continue
        yield found


def _row_rights(data: Dataset) -> bool:
    """Whether each record of ``data`` carries a right of its own."""
    return getattr(data.reader, "row_right", None) is not None


def _rights_of(data: Dataset, columns: Sequence[str], viewer: Viewer) -> set[str]:
    """The rights a file of these columns was made under: to read and take out
    the data, to see all of it, each column's own, and a related record's.
    Empty where they can't be said."""
    held = {data.permission, data.export_permission, data.sees_all}
    held |= {c.permission for c in data.columns if c.name in columns}
    for link in data.related:
        named = {n.split(".", 1)[1] for n in columns if n.startswith(f"{link.name}.")}
        target = find_dataset(link.dataset, viewer) if named else None
        if target is not None and _row_rights(target):
            return set()
        if target is not None:
            held |= {target.permission, target.sees_all}
            held |= {c.permission for c in target.columns if c.name in named}
    return {right for right in held if right}


def _may_hold_money(data: Dataset, columns: Sequence[str]) -> bool:
    """A column the data did not declare itself (the organisation's own, or a
    related record's) may be an amount."""
    declared = find_dataset(data.code)
    return (
        declared is None
        or not declared.holds_no_money
        or not set(columns) <= {c.name for c in declared.columns}
    )


class _Maker:
    def choices(
        self, db: Session, tenant_id: UUID, person_id: UUID
    ) -> Sequence[tuple[str, str]]:
        scope = TenantScope(tenant_id)
        viewer = _viewer(db, scope, person_id)
        return [
            (f"{found.code} {found.data}", found.name)
            for found in _whole(db, scope, viewer)
        ]

    def address(self, text: str) -> str:
        try:
            return emailing.address_of(text)
        except ReportingRefused:
            return ""

    def make(
        self,
        db: Session,
        tenant_id: UUID,
        person_id: UUID,
        source: str,
        first: date,
        last: date,
        now: datetime,
    ) -> Made:
        scope = TenantScope(tenant_id)
        viewer = _viewer(db, scope, person_id)
        code, _, data = source.partition(" ")
        layout = next(
            (
                found
                for found in _whole(db, scope, viewer)
                if (found.code, found.data) == (code, data)
            ),
            None,
        )
        if layout is None or layout.version is None:
            raise ReportingRefused("its layout is not there for who set it")
        source_data = find_dataset(data, viewer)
        if source_data is None or _row_rights(source_data):
            # who may open it differs record by record: make nothing
            name = data if source_data is None else source_data.label
            return Made(b"", "", UUID(int=0), "", unknown=name)
        made = layouts.make_file(
            db,
            scope=scope,
            viewer=viewer,
            code=code,
            version=layout.version,
            dataset_code=data,
            snapshot=lambda: exports.snapshot(tenant_id),
            now=now,
            period_start=first,
            period_end=last,
        )
        kind = made.result.filename.rsplit(".", 1)[-1]
        kept = exports.keep_figures(
            db,
            scope=scope,
            viewer=viewer,
            dataset_code=data,
            columns=made.result.fields,
            filters={},
            period=(first, last),
            content=made.result.body,
            lines=made.result.row_count,
            now=now,
            file_format=exports.ExportFormat(kind),
            name=made.result.filename,
        )
        seen = layouts.last_seen(db, scope=scope, viewer=viewer, code=code)
        rights = _rights_of(source_data, made.result.fields, viewer)
        return Made(
            made.result.body,
            "; ".join(made.warnings[:3]),
            kept.id,
            kind,
            unconfirmed=layout.version > max(seen or 0, 1),
            rights=tuple(sorted(rights)),
            fields=tuple(made.result.fields),
            money=_may_hold_money(source_data, made.result.fields),
        )

    def send(
        self,
        db: Session,
        tenant_id: UUID,
        person_id: UUID,
        made: Made,
        address: str,
        now: datetime,
        words: str,
    ) -> UUID:
        scope = TenantScope(tenant_id)
        return emailing.send_file(
            db,
            scope=scope,
            viewer=_viewer(db, scope, person_id),
            export_id=made.export_id,
            address=address,
            now=now,
            words=words,
        ).dispatch_id

    def state(
        self, db: Session, tenant_id: UUID, dispatch_id: UUID, now: datetime
    ) -> str:
        """``sent``, ``failed``, ``waiting`` or ``unknown``: it may have gone,
        so it is never called not sent."""
        found = db.execute(
            select(
                CommunicationDispatch.status, CommunicationDispatch.created_at
            ).where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == dispatch_id,
            )
        ).first()
        if found is None:  # erased since: it may have gone
            return "unknown"
        status, made = found
        if status == DISPATCH_SENT:
            return "sent"
        if status == DISPATCH_DEAD and outcome_is_unknown(db, tenant_id, dispatch_id):
            return "unknown"
        if status in (DISPATCH_FAILED, DISPATCH_DEAD, DISPATCH_SUPPRESSED):
            return "failed"
        made = made if made.tzinfo else made.replace(tzinfo=UTC)
        return "unknown" if now - made > UNSETTLED else "waiting"


DUTY_FILE_CONTRIBUTIONS: Final = (
    Contribution(
        "compliance_reporting.file_makers", Partner("reporting.layouts", _Maker())
    ),
)

__all__ = ["DUTY_FILE_CONTRIBUTIONS", "Made"]
