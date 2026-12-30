"""Another application's requests to this store, as they arrive.

The flow only keeps what came (``take``). A job makes our own record from it,
once, in the same save as the integrator's pair: for material an ordinary
material request naming their job, handed in; to buy, a draft purchase request.
Nothing is approved, reserved, moved, budgeted or ordered here: this store's and
these buyers' ordinary steps follow. A request their reader has already heard
was issued or further is made as a draft only, for a person to compare; the same
request sent again with other lines changes nothing and says so.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.other_work import KINDS, OtherWorkState
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import select

from dotmac_inventory import requests as _requests
from dotmac_inventory import store_request_answer_share, store_request_port
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    MaterialRequestLine,
    RequestStatus,
    StoreRequestAnswerShare,
    StoreRequestTaken,
    Warehouse,
)

logger = logging.getLogger(__name__)

#: ``Partner`` with ``party_of(db, tenant_id, staff_id)``: whom our staff id
#: names. None given: nobody is asked by.
STAFF_POINT: Final = "inventory.staff"
#: ``Partner`` with ``make(db, tenant_id, record_id, ...)`` -> the number of a
#: draft purchase request, and ``note(db, tenant_id, record_id, words)``.
BUY_POINT: Final = "inventory.purchase_drafts"
#: The integrator's kinds of the pair.
PAIR: Final = {"material": "store_request_material", "buy": "store_request_buy"}
#: Heard as this far on: made on hold.
_FURTHER: Final = ("approved", "part_done", "done", "kept")
#: Heard as over: nothing is made.
_OVER: Final = ("refused", "withdrawn")

OTHER_LINES: Final = "Sent again with other lines: compare."
HELD: Final = store_request_answer_share.HELD
HEARD_NO: Final = "They heard it was ended already."
NO_BUYING: Final = "Buying is switched off here."


def _asked(lines: Any) -> list[tuple[Any, ...]]:
    """The lines as asked, without what was heard since."""
    return sorted(
        (
            str(x.get("id")),
            str(x.get("code") or ""),
            str(x.get("words") or ""),
            str(x.get("unit") or ""),
            str(x.get("quantity")),
            str(x.get("note") or ""),
        )
        for x in lines
    )


def _issued(lines: Any) -> bool:
    return any(Decimal(str(x.get("issued") or 0)) > 0 for x in lines)


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``."""
    said = record.payload
    if said.get("deleted"):
        return
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("a request names the application that sends it")
    sent = said["record"]
    row = db.scalar(
        select(StoreRequestTaken)
        .where(
            StoreRequestTaken.tenant_id == record.tenant_id,
            StoreRequestTaken.application == application,
            StoreRequestTaken.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    answered = sent.get("answered")
    if row is None:
        row = StoreRequestTaken(
            tenant_id=record.tenant_id,
            application=application,
            other_id=str(said["id"]),
            installation_id=record.installation_id,
            number=str(sent["number"])[:40],
            sent=dict(sent),
            held=answered in _FURTHER or _issued(sent["lines"]),
        )
        if answered in _OVER:
            row.refused_why = HEARD_NO
        db.add(row)
    else:
        if _asked(row.sent["lines"]) != _asked(sent["lines"]):
            row.note = OTHER_LINES
        if why := sent.get("withdraw"):
            row.sent = {**row.sent, "withdraw": why}
    row.answered = answered
    row.installation_id = record.installation_id
    db.flush()


# ---------------------------------------------------------------- what we know


class Refused(Exception):
    """Why nothing is made of it, in words for them."""


def _lines(db: Any, tenant_id: UUID, sent: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    """``(our item or None, name, quantity, unit)`` of each line; a code we
    don't have or no longer use, or another unit, is refused."""
    out: list[tuple[Any, ...]] = []
    for line in sent["lines"]:
        try:
            quantity = Decimal(str(line["quantity"]))
        except InvalidOperation:
            raise Refused("A quantity is not a number.") from None
        if not quantity.is_finite() or quantity <= 0:
            raise Refused("A line needs a quantity above zero.")
        unit = str(line.get("unit") or "")
        code = line.get("code")
        if not code:
            words = str(line.get("words") or "").strip()
            if sent["asks_for"] != "buy" or not words or not unit:
                raise Refused("Material is asked by an item of our list.")
            out.append((None, words, quantity, unit))
            continue
        item = db.scalar(
            select(Item).where(Item.tenant_id == tenant_id, Item.sku == str(code))
        )
        if item is None:
            raise Refused(f"We have no item {code}.")
        if not item.is_active:
            raise Refused(f"{code} is no longer in use here.")
        if unit != item.base_uom:
            raise Refused(f"{code} is counted in {item.base_uom} here, not {unit}.")
        out.append((item.id, item.name, quantity, unit))
    if not out:
        raise Refused("It has no lines.")
    return out


def _asker(db: Any, tenant_id: UUID, staff_id: Any) -> UUID | None:
    """Our own employee they named; not paired: nobody, never refused."""
    if not staff_id:
        return None
    try:
        road = partner(STAFF_POINT)
    except ContributionError:
        return None
    if road is None:
        return None
    found: UUID | None = road.party_of(db, tenant_id, str(staff_id))
    return found


def _job_words(sent: Mapping[str, Any]) -> str:
    word = KINDS.get(str(sent.get("job_kind") or ""))
    if word is None:
        return ""
    return f"{word} {sent.get('job_number') or ''}".strip()


def _explained(row: Any, project: UUID | None) -> str:
    sent = row.sent
    said = [str(sent.get("what_for") or "").strip()]
    origin = f"From {row.application}, request {row.number}"
    if job := _job_words(sent):
        origin += f", {job} there"
    said.append(origin + ".")
    if sent.get("project") and project is None:
        said.append(f"For a project of {row.application} that is not paired here.")
    said += [str(x["note"]) for x in sent["lines"] if x.get("note")]
    if row.held:
        said.append(HELD)
    return "\n".join(x for x in said if x)


def record_id_of(row: Any) -> UUID:
    """Worked out from the sender's id, so a second run finds the first."""
    return uuid5(
        NAMESPACE_URL,
        f"dotmac:store_request:{row.tenant_id}:{row.application}:{row.other_id}",
    )


def _needed(sent: Mapping[str, Any]) -> date | None:
    said = sent.get("needed_by")
    return date.fromisoformat(said) if said else None


# ---------------------------------------------------------------- the records


def _material(
    ctx: ListContext, row: Any, lines: list[Any], asker: UUID | None, project: Any
) -> str:
    db, sent = ctx.db, row.sent
    code = str(sent.get("store_code") or "")
    store = db.scalar(
        select(Warehouse).where(
            Warehouse.tenant_id == row.tenant_id,
            Warehouse.code == code,
            Warehouse.is_active.is_(True),
        )
    )
    if store is None:
        raise Refused(f"We have no store {code}." if code else "No store was named.")
    record_id = record_id_of(row)
    made = db.get(MaterialRequest, record_id)
    if made is None:
        job = _job_words(sent)
        theirs: dict[str, Any] = {}
        if job:
            theirs = {
                "other_work_name": job[:200],
                "other_work_state": OtherWorkState.CONFIRMED,
                "other_work_connection": row.installation_id,
                "other_work_kind": str(sent["job_kind"]),
                "other_work_id": str(sent["job_id"])[:64],
                "other_work_number": sent.get("job_number"),
            }
        made = MaterialRequest(
            id=record_id,
            tenant_id=row.tenant_id,
            status=RequestStatus.DRAFT,
            warehouse=store.id,
            needed_by=_needed(sent),
            asked_by_ref=None if asker is None else str(asker),
            explanation=_explained(row, project),
            project_id=project,
            **theirs,
        )
        db.add(made)
        db.add_all(
            MaterialRequestLine(
                id=line_id,
                tenant_id=row.tenant_id,
                request=record_id,
                line=number,
                item=item_id,
                quantity=quantity,
            )
            for number, (line_id, item_id, _, quantity, _) in enumerate(lines, start=1)
        )
        db.flush()
    return str(made.number)


def _buy(
    ctx: ListContext, row: Any, lines: list[Any], asker: UUID | None, project: Any
) -> str:
    try:
        buying = partner(BUY_POINT)
    except ContributionError:
        buying = None
    if buying is None:
        raise Waits(NO_BUYING)
    return str(
        buying.make(
            ctx.db,
            row.tenant_id,
            record_id_of(row),
            lines=tuple(lines),
            project_id=project,
            urgency=str(row.sent.get("priority") or "normal"),
            requester_ref="" if asker is None else str(asker),
            justification=_explained(row, project),
        )
    )


class Waits(Exception):
    """Why nothing is made of it yet."""


def make(db: Any, row: Any, ctx: ListContext) -> bool:
    """Our record of one received request, with its pair and, for material, its
    hand-in; all in this save. False where nothing was made."""
    if row.made_id is not None or row.refused_why or row.sent.get("withdraw"):
        return False
    road = store_request_port.taker()
    if road is None:
        return False
    sent = row.sent
    kind = "buy" if sent.get("asks_for") == "buy" else "material"
    tried = db.begin_nested()
    try:
        lines = _lines(db, row.tenant_id, sent)
        record_id = record_id_of(row)
        lines = [
            (store_request_answer_share.line_id_of(record_id, theirs["id"]), *ours)
            for theirs, ours in zip(sent["lines"], lines, strict=True)
        ]
        project = None
        if theirs := sent.get("project"):
            project = road.project(db, row.tenant_id, row.application, str(theirs))
        asker = _asker(db, row.tenant_id, sent.get("asker"))
        number = (_buy if kind == "buy" else _material)(ctx, row, lines, asker, project)
        road.link(
            db,
            row.tenant_id,
            row.installation_id,
            PAIR[kind],
            str(record_id),
            row.other_id,
        )
        tried.commit()
    except Refused as said:
        tried.rollback()
        row.refused_why = str(said)[:300]
        return False
    except (Waits, ConflictError) as said:
        tried.rollback()
        row.note = str(said)[:300]
        return False
    row.made_kind, row.made_id, row.made_number = kind, record_id, number[:80]
    if row.note != OTHER_LINES:
        row.note = HELD if row.held else None
    db.flush()
    if kind == "material" and not row.held:
        _hand_in(ctx, row)
    return True


def _hand_in(ctx: ListContext, row: Any) -> None:
    try:
        with ctx.db.begin_nested():
            carry_out(
                ctx,
                MaterialRequest,
                "submit",
                row.made_id,
                key=Key("job", f"store_request:{row.id}"),
            )
    except ConflictError as refused:
        row.note = f"Not handed in: {refused}"[:300]


def _write(made: Any, words: str) -> None:
    """On a material request, where nothing is signed: in "What for"."""
    if words not in (made.explanation or ""):
        made.explanation = f"{made.explanation or ''}\n{words}".strip()


def _take_hold_off(db: Any, row: Any) -> None:
    """A held copy a person submitted is to be given again: an ordinary request
    from here on. A cancelled one stays held, which says how it is answered."""
    if not row.held or row.made_id is None:
        return
    if store_request_answer_share.held_state(db, row) == "on":
        row.held = False
        if row.note == HELD:
            row.note = None


def _say_on_record(db: Any, row: Any) -> None:
    """What a person should compare stands on the record itself too."""
    if row.note != OTHER_LINES or row.made_id is None:
        return
    if row.made_kind == "material":
        made = db.get(MaterialRequest, row.made_id, with_for_update=True)
        if made is not None:
            _write(made, OTHER_LINES)
        return
    _note(db, row, OTHER_LINES)


def _note(db: Any, row: Any, words: str) -> None:
    try:
        buying = partner(BUY_POINT)
    except ContributionError:
        return
    if buying is not None:
        buying.note(db, row.tenant_id, row.made_id, words)


ASKED_BACK: Final = "They ask to withdraw this"


def withdraw(db: Any, row: Any, ctx: ListContext) -> None:
    """A withdrawal they ask: a material request nothing was issued on is
    cancelled. A purchase request is the buyers' to cancel, and a held one a
    person's to compare; they are told."""
    why = row.sent.get("withdraw")
    if not why or row.made_id is None:
        return
    words = f"{ASKED_BACK}: {why}"
    if row.made_kind == "buy":
        _note(db, row, words)
        return
    made = db.get(MaterialRequest, row.made_id, with_for_update=True)
    if made is None or made.status in (RequestStatus.CANCELLED, RequestStatus.ISSUED):
        return
    if row.held:
        _write(made, words)
        return
    lines = list(
        db.scalars(
            select(MaterialRequestLine.id).where(
                MaterialRequestLine.tenant_id == row.tenant_id,
                MaterialRequestLine.request == made.id,
            )
        )
    )
    issued = _requests.issued_column(db, ctx, lines, None)
    if any(issued.values()):
        return  # it goes on: the answer says so
    carry_out(
        ctx,
        MaterialRequest,
        "cancel",
        made.id,
        key=Key("job", f"withdraw:{made.id}:{ctx.now.isoformat()}"),
        reason=words[:240],
    )


#: A done answer is looked at again for this long, whatever the records say: a
#: save that was still running when it was said is seen then.
_SETTLING: Final = timedelta(hours=1)


def _still_moving(db: Any, tenant_id: UUID, now: datetime) -> list[UUID]:
    """Every received request whose answer may still change. Left out are those
    answered refused or withdrawn, and those answered done where nothing has
    changed since."""
    share = StoreRequestAnswerShare
    said = {
        x.id: x for x in db.scalars(select(share).where(share.tenant_id == tenant_id))
    }
    found = []
    for row in db.scalars(
        select(StoreRequestTaken)
        .where(StoreRequestTaken.tenant_id == tenant_id)
        .order_by(StoreRequestTaken.created_at, StoreRequestTaken.id)
    ):
        answer = said.get(row.id)
        if answer is not None and answer.state in ("refused", "withdrawn"):
            continue
        if (
            answer is not None
            and answer.state == "done"
            and answer.updated_at < now - _SETTLING
            # sent again with other lines, and they haven't been told yet
            and not (
                row.note == OTHER_LINES
                and not (answer.reason or "").startswith(OTHER_LINES)
            )
            and not store_request_answer_share.changed_since(db, row, answer.updated_at)
        ):
            continue
        found.append(row.id)
    return found


def _answer(sessions: Any, tenant_id: UUID, found: list[UUID]) -> None:
    """What the asker reads of each, the refused ones too."""
    for received in found:
        try:
            with sessions.transaction() as db:
                row = db.get(StoreRequestTaken, received, with_for_update=True)
                if row is not None:
                    store_request_answer_share.answer_one(db, row)
        except Exception:
            logger.exception("inventory: an answer could not be said")


def job(sessions: Any, scope: Any, run_context: Any) -> Any:
    """One save per request: one request's fault is its own."""
    now = run_context.started_at
    with sessions.transaction() as db:
        found = _still_moving(db, scope.tenant_id, now)
    made = 0
    for received in found:
        try:
            with sessions.transaction() as db:
                row = db.get(StoreRequestTaken, received, with_for_update=True)
                if row is None:
                    continue
                ctx = ListContext(
                    db, scope.tenant_id, None, running_job() or "", now, audience=STAFF
                )
                made += make(db, row, ctx)
                _take_hold_off(db, row)
                _say_on_record(db, row)
                withdraw(db, row, ctx)
        except Exception:
            logger.exception("inventory: a received request could not be handled")
    _answer(sessions, scope.tenant_id, found)
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(detail=f"made {made}", counters={"made": made})


__all__ = [
    "BUY_POINT",
    "HELD",
    "OTHER_LINES",
    "PAIR",
    "STAFF_POINT",
    "job",
    "make",
    "record_id_of",
    "take",
]
