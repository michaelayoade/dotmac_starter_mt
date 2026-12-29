"""Sent requests as a list the asked application reads through the integrator.

A key reads only the rows of the application it names; one that names none
reads nothing. Never a price, supplier, customer, person's name or job title:
the job goes by its kind, number and id, the asker by the asked application's
own staff id. A job keeps the list and writes only what changed; a request that
was never sent is never on it.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_inventory import store_request_port
from dotmac_inventory.models import (
    StoreRequest,
    StoreRequestLine,
    StoreRequestShare,
    StoreRequestStatus,
)

#: The list, the flow that reads it, and the key scope.
RESOURCE: Final = "store_requests"
READ_SCOPE: Final = "inventory.store_request.share"
_NOT_GONE: Final = (StoreRequestStatus.DRAFT, StoreRequestStatus.WAITING)
_SAID: Final = (
    "number",
    "asks_for",
    "job_kind",
    "job_id",
    "job_number",
    "project",
    "store_code",
    "priority",
    "what_for",
    "asker",
    "lines",
    "answered",
    "withdraw",
)
_FIELDS: Final = frozenset((*_SAID, "needed_by"))
_KEPT: Final = (*_SAID, "needed_by", "application")


def _said(row: Any) -> Mapping[str, Any]:
    return {
        **{name: getattr(row, name) for name in _SAID},
        "needed_by": None if row.needed_by is None else row.needed_by.isoformat(),
    }


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=StoreRequestShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a row stays and changes what it says
    rows_for=lambda db, principal: (
        StoreRequestShare.application == principal.application
    ),
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def _job(db: Any, tenant_id: UUID, row: Any) -> tuple[str | None, ...]:
    """``(kind, id, number)`` of the job: the narrowest one named. The number is
    what its owner says names it, never its title."""
    for kind, field in (
        ("visit", "visit_id"),
        ("ticket", "ticket_id"),
        ("task", "task_id"),
    ):
        if (record_id := getattr(row, field)) is None:
            continue
        number = ""
        what = other_work.findable().get(kind)
        if what is not None and what.number:
            found = db.get(what.model, record_id)
            if found is not None and found.tenant_id == tenant_id:
                number = str(getattr(found, what.number) or "")
        return kind, str(record_id), number[:60] or None
    return None, None, None


def _asker(db: Any, tenant_id: UUID, row: Any) -> str | None:
    if not row.asked_by_ref:
        return None
    return store_request_port.staff_id(
        db, tenant_id, row.application, UUID(row.asked_by_ref)
    )


def said_of(db: Any, tenant_id: UUID, row: Any) -> dict[str, Any]:
    """What the list says of one request."""
    lines = db.scalars(
        select(StoreRequestLine)
        .where(
            StoreRequestLine.tenant_id == tenant_id,
            StoreRequestLine.request == row.id,
        )
        .order_by(StoreRequestLine.line)
    )
    kind, job_id, number = _job(db, tenant_id, row)
    return {
        "application": row.application,
        "number": row.number,
        "asks_for": row.asks_for.value,
        "job_kind": kind,
        "job_id": job_id,
        "job_number": number,
        "project": None if row.project_id is None else str(row.project_id),
        "store_code": row.store_code,
        "needed_by": row.needed_by,
        "priority": row.priority.value,
        "what_for": row.what_for,
        "withdraw": row.withdraw_reason,
        "asker": _asker(db, tenant_id, row),
        "lines": [
            {
                "id": str(line.id),
                "code": line.code,
                "words": None if line.code else line.words,
                "unit": line.unit,
                # never "1E+1"
                "quantity": format(line.quantity.normalize(), "f"),
                "note": line.note,
                "issued": None
                if line.issued is None
                else format(line.issued.normalize(), "f"),
                "serials": [x for x in (line.serials or "").split(", ") if x],
            }
            for line in lines
        ],
        # what was last heard: an asked application that was put back to an
        # earlier day must not give or buy the same thing again
        "answered": None if row.answer_state is None else str(row.answer_state),
    }


def refresh(db: Any, tenant_id: UUID) -> int:
    """Bring the list up to the sent requests; how many rows changed."""
    held = {
        row.id: row
        for row in db.scalars(
            select(StoreRequestShare).where(StoreRequestShare.tenant_id == tenant_id)
        )
    }
    changed = 0
    for row in db.scalars(
        select(StoreRequest)
        .where(
            StoreRequest.tenant_id == tenant_id,
            StoreRequest.status.not_in(_NOT_GONE),
            StoreRequest.sent_at.is_not(None),
            StoreRequest.application.is_not(None),
        )
        .order_by(StoreRequest.sent_at, StoreRequest.id)
    ):
        said = said_of(db, tenant_id, row)
        share = held.get(row.id)
        if share is None:
            db.add(StoreRequestShare(id=row.id, tenant_id=tenant_id, **said))
            changed += 1
            continue
        # an unchanged value is not written, so the version stays
        differs = {n: said[n] for n in _KEPT if getattr(share, n) != said[n]}
        write_fields(StoreRequestShare, share, differs)
        changed += int(bool(differs))
    db.flush()
    return changed


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"requests": refresh(db, scope.tenant_id)})


__all__ = [
    "DECLARATION",
    "READ_SCOPE",
    "RESOURCE",
    "job",
    "refresh",
    "router",
    "said_of",
]
