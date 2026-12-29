"""What became of another application's requests, as a list it reads.

Read from where this store and these buyers count it, and written only when it
changes. A request nothing was made of says nothing while it waits: silence is
never an answer. A key reads only the rows of the application it names.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import record_type, write_fields
from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_inventory.models import (
    MaterialRequest,
    MaterialRequestLine,
    RequestStatus,
    Serial,
    StockDocument,
    StockDocumentLine,
    StoreRequestAnswerShare,
)

#: The list, the flow that reads it, and the key scope.
RESOURCE: Final = "store_request_answers"
READ_SCOPE: Final = "inventory.store_request_answer.share"
_SAID: Final = ("request", "number", "state", "reason", "lines")
_FIELDS: Final = frozenset((*_SAID, "expected_on"))


def _said(row: Any) -> Mapping[str, Any]:
    return {
        **{name: getattr(row, name) for name in _SAID},
        "expected_on": None if row.expected_on is None else row.expected_on.isoformat(),
    }


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=StoreRequestAnswerShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
    rows_for=lambda db, principal: (
        StoreRequestAnswerShare.application == principal.application
    ),
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def plain(value: Decimal) -> str:
    """Never "1E+1"."""
    return format(value.normalize(), "f")


def line_id_of(record_id: UUID, sent_id: object) -> UUID:
    """Our line of their line. Never its place: a person here may put the lines
    of a draft in another order, or take one off and add another."""
    return uuid5(record_id, str(sent_id))


def why_of(db: Any, tenant_id: UUID, model: Any, record_id: UUID, action: str) -> str:
    """The reason a person gave when they did ``action``, from the history."""
    details = db.scalar(
        select(AuditEvent.details)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.entity_type == record_type(model.__table__),
            AuditEvent.entity_id == str(record_id),
            AuditEvent.action == action,
        )
        .order_by(AuditEvent.occurred_at.desc())
        .limit(1)
    )
    return str((details or {}).get("reason") or "")


def _serials(db: Any, tenant_id: UUID, line_ids: list[str]) -> dict[str, list[str]]:
    """By request line: the serial numbers that are out on it; a piece that
    came back is not."""
    out: dict[str, list[str]] = {}
    issued = db.execute(
        select(StockDocumentLine.id, StockDocumentLine.cause_line, Serial.serial_number)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .join(Serial, Serial.id == StockDocumentLine.serial)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_(line_ids),
            StockDocument.caused_by_kind == "material_request",
            StockDocument.movement.in_((DocumentKind.ISSUE, DocumentKind.TRANSFER)),
            StockDocument.status == DocumentStatus.BOOKED,
        )
    ).all()
    back = set(
        db.execute(
            select(StockDocumentLine.cause_line, Serial.serial_number)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .join(Serial, Serial.id == StockDocumentLine.serial)
            .where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.cause_line.in_([str(x[0]) for x in issued]),
                StockDocument.movement == DocumentKind.RECEIPT,
                StockDocument.status == DocumentStatus.BOOKED,
            )
        ).all()
    )
    for line_id, caused, number in issued:
        if (str(line_id), number) not in back:
            out.setdefault(str(caused), []).append(str(number))
    return out


def _line(sent: Mapping[str, Any], issued: Decimal, to_come: Decimal, serials: Any):
    return {
        "id": str(sent.get("id")),
        "asked": str(sent.get("quantity")),
        "issued": plain(issued),
        "to_come": plain(to_come),
        "serials": sorted(serials),
    }


def _material(db: Any, row: Any) -> dict[str, Any]:
    # the commands of this module import what imports this file
    from dotmac_inventory import requests

    made = db.get(MaterialRequest, row.made_id)
    if made is None:
        return {"state": "refused", "reason": "It was removed there.", "lines": []}
    lines = list(
        db.scalars(
            select(MaterialRequestLine)
            .where(
                MaterialRequestLine.tenant_id == row.tenant_id,
                MaterialRequestLine.request == made.id,
            )
            .order_by(MaterialRequestLine.line)
        )
    )
    ids = [x.id for x in lines]
    given = requests.issued_column(db, _Of(row.tenant_id), ids, None)
    returned = requests.returned_column(db, _Of(row.tenant_id), ids, None)
    serials = _serials(db, row.tenant_id, [str(x) for x in ids])
    out, any_given, came_back = [], False, Decimal(0)
    by_id = {x.id: x for x in lines}
    for sent in row.sent["lines"]:
        line = by_id.get(line_id_of(made.id, sent["id"]))
        if line is None:  # a person there took the line off
            out.append(_line(sent, Decimal(0), Decimal(0), ()))
            continue
        done, back = given[line.id], returned[line.id]
        any_given, came_back = any_given or done > 0, came_back + back
        out.append(
            _line(
                sent,
                done - back,
                max(line.quantity - done, Decimal(0)),
                serials.get(str(line.id), ()),
            )
        )
    status, reason = made.status, ""
    if status == RequestStatus.CANCELLED:
        why = why_of(
            db,
            row.tenant_id,
            MaterialRequest,
            made.id,
            "inventory.material_request.cancel",
        )
        state = "done" if any_given else "refused"
        reason = f"The rest was cancelled there. {why}" if any_given else why
        reason = reason.strip() or "It was cancelled there."
        for said in out:
            said["to_come"] = "0"
    elif status == RequestStatus.ISSUED:
        state = "done"
    elif status == RequestStatus.APPROVED:
        state = "part_done" if any_given else "approved"
    else:
        state = "taken"
    if came_back:
        reason = f"{reason} {plain(came_back)} came back to the store.".strip()
    return {"state": state, "reason": reason, "lines": out, "number": made.number}


class _Of:
    """What the module's own columns ask of a scope."""

    def __init__(self, tenant_id: UUID) -> None:
        self.tenant_id = tenant_id


def _buy(db: Any, row: Any) -> dict[str, Any] | None:
    try:
        buying = partner("inventory.purchase_drafts")
    except ContributionError:
        return None
    if buying is None:
        return None  # buying is off: the last answer stands
    found = buying.standing(db, row.tenant_id, row.made_id)
    if found is None:
        return {
            "state": "refused",
            "reason": "It was removed there.",
            "lines": [],
        }
    received, ordered = found["received"], found.get("ordered", False)
    unordered = found.get("unordered", set())
    out, short, all_in, any_in = [], [], True, False
    for sent in row.sent["lines"]:
        asked = Decimal(str(sent["quantity"]))
        line_id = line_id_of(row.made_id, sent["id"])
        got = received.get(line_id, Decimal(0))
        any_in, all_in = any_in or got > 0, all_in and got >= asked
        if got < asked:
            name = sent.get("code") or sent.get("words")
            short.append((name, f"{plain(got)} of {plain(asked)} came."))
        # once ordered, what may still come is what the orders still expect
        to_come = max(asked - got, Decimal(0))
        if ordered and line_id not in unordered:
            to_come = found.get("expected", {}).get(line_id, Decimal(0))
        out.append(_line(sent, got, to_come, ()))
    state, reason = found["state"], found["reason"]
    if state in ("approved", "taken"):
        # a line on no order yet is still to be ordered: not done
        nothing_more = ordered and not found.get("coming", True) and not unordered
        if nothing_more or (any_in and all_in):
            state = "done"
            if short:
                reason = " ".join(
                    said if len(short) == 1 else f"{name}: {said}"
                    for name, said in short
                )
        elif any_in:
            state = "part_done"
    return {
        "state": state,
        "ordered": ordered,
        "reason": reason,
        "expected_on": found["expected_on"],
        "lines": out,
        "number": found["number"],
    }


#: What stands on a copy made after its reader heard it was issued.
HELD: Final = (
    "They heard this was issued already: compare. "
    "Cancel it if it was given out; submit it to give it again."
)
#: A held copy a person cancelled: it was given out before.
GIVEN_OUT: Final = "Already given out."


def held_state(db: Any, row: Any) -> str:
    """Where a person is with a held copy: "draft" (not settled), "ended" (they
    cancelled or removed it: it was given out) or "on" (they submitted it: it is
    to be given again)."""
    if row.made_kind == "buy":
        try:
            buying = partner("inventory.purchase_drafts")
        except ContributionError:
            return "draft"
        if buying is None:
            return "draft"  # buying is off: nobody can have settled it here
        found = buying.standing(db, row.tenant_id, row.made_id)
        if found is None or found["state"] == "refused":
            return "ended"
        return "draft" if found["draft"] else "on"
    made = db.get(MaterialRequest, row.made_id)
    if made is None or made.status == RequestStatus.CANCELLED:
        return "ended"
    return "draft" if made.status == RequestStatus.DRAFT else "on"


def _given_out(row: Any) -> dict[str, Any] | None:
    """What the asker told as heard, said back; None where they had heard of
    nothing issued."""
    lines = row.sent["lines"]
    heard = [Decimal(str(x.get("issued") or 0)) for x in lines]
    if not any(heard):
        return None
    return {
        "state": "done",
        "reason": GIVEN_OUT,
        "lines": [
            _line(x, got, Decimal(0), x.get("serials") or ())
            for x, got in zip(lines, heard, strict=True)
        ],
    }


def _asked_back(row: Any, said: dict[str, Any]) -> dict[str, Any]:
    """The answer to a withdrawal: withdrawn where nothing stands any more,
    kept with "already issued" or "already ordered", or not decided yet."""
    state = said["state"]
    issued = any(Decimal(x["issued"]) > 0 for x in said["lines"])
    ordered = bool(said.get("ordered"))
    if state == "done":
        return said
    if issued or ordered:
        why = "Already issued." if issued else "Already ordered."
        return {**said, "state": "kept", "reason": why}
    if state == "refused" and said["lines"]:
        return {**said, "state": "withdrawn", "reason": ""}
    return said


def standing_of(db: Any, row: Any) -> dict[str, Any] | None:
    """What a received request's answer says now; None: nothing to say yet.

    A held copy doesn't know what was done before this store was put back, so it
    says nothing until a person has settled it: what the asker heard stands."""
    settled = None
    if row.held:
        if row.made_id is None:
            return None
        state = held_state(db, row)
        if state == "draft":
            return None
        if state == "ended":
            settled = _given_out(row)
    back = row.sent.get("withdraw")
    if settled is not None:
        said = settled
        back = None  # it is over, whatever they asked since
    elif back and row.made_id is None and not row.refused_why:
        said: dict[str, Any] | None = {
            "state": "withdrawn",
            "reason": "",
            "lines": [_line(x, Decimal(0), Decimal(0), ()) for x in row.sent["lines"]],
        }
    elif row.refused_why:
        said = {
            "state": "refused",
            "reason": row.refused_why,
            "lines": [_line(x, Decimal(0), Decimal(0), ()) for x in row.sent["lines"]],
        }
    elif row.made_id is None:
        return None
    else:
        said = (_buy if row.made_kind == "buy" else _material)(db, row)
    if said is None:
        return None
    if back:
        said = _asked_back(row, said)
    # what a person there should compare is read by the asker too
    # a held copy that is answered has been compared: it asks for that no more
    note = "" if row.note == HELD else row.note
    words = [note or "", said.get("reason") or ""]
    return {
        "request": row.other_id,
        "number": said.get("number") or row.made_number,
        "state": said["state"],
        "reason": " ".join(x for x in words if x)[:300] or None,
        "expected_on": said.get("expected_on"),
        "lines": said["lines"],
    }


def changed_since(db: Any, row: Any, moment: datetime) -> bool:
    """Whether what a received request's answer is read from changed after
    ``moment``: our record, an issue or return on it, an order of it."""
    if row.made_kind == "buy":
        try:
            buying = partner("inventory.purchase_drafts")
        except ContributionError:
            return False  # buying is off: the last answer stands
        if buying is None:
            return False
        return bool(buying.changed_since(db, row.tenant_id, row.made_id, moment))
    made = db.get(MaterialRequest, row.made_id)
    if made is None or made.updated_at > moment:
        return True
    lines = [
        str(x)
        for x in db.scalars(
            select(MaterialRequestLine.id).where(
                MaterialRequestLine.tenant_id == row.tenant_id,
                MaterialRequestLine.request == made.id,
            )
        )
    ]
    # what went out on the lines, then what came back of that
    for _ in ("out", "back"):
        found = db.execute(
            select(StockDocumentLine.id, StockDocument.updated_at)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .where(
                StockDocumentLine.tenant_id == row.tenant_id,
                StockDocumentLine.cause_line.in_(lines),
            )
        ).all()
        if any(updated > moment for _, updated in found):
            return True
        lines = [str(line_id) for line_id, _ in found]
    return False


def answer_one(db: Any, row: Any) -> None:
    said = standing_of(db, row)
    if said is None:
        return
    share = db.get(StoreRequestAnswerShare, row.id)
    if share is None:
        db.add(
            StoreRequestAnswerShare(
                id=row.id,
                tenant_id=row.tenant_id,
                application=row.application,
                **said,
            )
        )
        return
    # an unchanged value is not written, so the version stays
    differs = {n: v for n, v in said.items() if getattr(share, n) != v}
    write_fields(StoreRequestAnswerShare, share, differs)


__all__ = [
    "DECLARATION",
    "GIVEN_OUT",
    "HELD",
    "READ_SCOPE",
    "RESOURCE",
    "answer_one",
    "changed_since",
    "held_state",
    "line_id_of",
    "plain",
    "router",
    "standing_of",
    "why_of",
]
