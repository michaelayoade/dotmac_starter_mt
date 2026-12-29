"""Staff numbers for a regulator's return. Numbers only, on their own road.

A person counts a period that is over, once, with their rights. The statement
shows the numbers; nothing leaves and no file holds them until a person has
judged the small groups and confirmed. Nothing is counted again by itself, so a
past period stays put: a correction is a new statement, confirmed, and each
changed number then says what it was. Another application reads the list
``headcount`` with a right of its own.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.display import company_zone
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.measures import MeasureRefused, read
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_compliance_reporting.models import (
    HeadcountCount,
    HeadcountShare,
    HeadcountStatement,
    OtherHeadcount,
)
from dotmac_compliance_reporting.other_figures import LAST_KNOWN, current

#: The measure People declares; this module never imports it.
MEASURE: Final = "people.headcount_at_end"
RESOURCE: Final = "headcount"
READ_SCOPE: Final = "compliance_reporting.headcount_share.read"
OWN_READ: Final = "compliance_reporting.headcount.read"
OTHER_READ: Final = "compliance_reporting.other_headcount.read"
SOURCES_POINT: Final = "compliance_reporting.other_headcount_sources"
LABEL: Final = "Staff at the end of the period"
_FIELDS: Final = ("part", "value", "earlier", "total", "first", "last", "left_out")


class HeadcountRefused(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(message, refusal="headcount_refused")


def asked() -> tuple[str, ...]:
    """What counting asks of the person beside this list's own rights: the
    private staff details, and the right to count by gender where Party gives
    it. Only those this app declares."""
    known = active_permissions().codes()
    wanted = ("people.private.read", "party.identity.count")
    return tuple(code for code in wanted if code in known)


def _said(row: Any) -> Mapping[str, Any]:
    said = {name: getattr(row, name) for name in _FIELDS}
    said["first"], said["last"] = row.first.isoformat(), row.last.isoformat()
    return said


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=HeadcountShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


def prepare(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Count the period's last day, as the person asking."""
    first, last = values["first"], values["last"]
    zone = company_zone(ctx.db, ctx.tenant_id)
    if first > last or last >= datetime.now(zone).date():
        raise HeadcountRefused("Choose a period that is over.")
    person = UUID(ctx.actor_id)
    try:
        reading = read(
            ctx.db,
            ctx.tenant_id,
            Viewer(person, ctx.can, STAFF),
            MEASURE,
            first=first,
            last=last,
            zone=zone,
            split="part",
        )
    except MeasureRefused as refused:
        raise HeadcountRefused(str(refused)) from refused
    counted = [(one.value, int(one.figure or 0)) for one in reading.parts]
    if not counted:
        raise HeadcountRefused("Nobody was employed on that day.")
    ctx.db.add(
        HeadcountStatement(
            id=record_id,
            tenant_id=ctx.tenant_id,
            title=f"{first.isoformat()} to {last.isoformat()}",
            first=first,
            last=last,
            confirmed=False,
            numbers="\n".join(f"{part}: {number}" for part, number in counted),
            counted_by=person,
        )
    )
    ctx.db.flush()
    for part, number in counted:
        ctx.db.add(
            HeadcountCount(
                tenant_id=ctx.tenant_id,
                statement_id=record_id,
                part=part,
                number=number,
            )
        )
    ctx.db.flush()


def _of_period(
    db: Any, tenant_id: UUID, first: date, last: date, *, held: bool = False
) -> list[Any]:
    """The statements of exactly that period, the newest first."""
    query = (
        select(HeadcountStatement)
        .where(
            HeadcountStatement.tenant_id == tenant_id,
            HeadcountStatement.first == first,
            HeadcountStatement.last == last,
        )
        .order_by(HeadcountStatement.counted_at.desc())
    )
    return list(db.scalars(query.with_for_update() if held else query))


def confirm(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Ticked: the numbers count. Unticked: they are taken back."""
    row: Any = ctx.db.get(HeadcountStatement, record_id)
    wanted = bool(values.get("confirmed", row.confirmed))
    if wanted == row.confirmed:
        return
    rows = _of_period(ctx.db, ctx.tenant_id, row.first, row.last, held=True)
    if wanted and rows[0].id != row.id:
        raise HeadcountRefused("A newer count of this period exists: confirm that one.")
    counted: dict[str, int] | None = None
    if wanted:
        counted = dict(
            ctx.db.execute(
                select(HeadcountCount.part, HeadcountCount.number).where(
                    HeadcountCount.tenant_id == ctx.tenant_id,
                    HeadcountCount.statement_id == record_id,
                )
            ).all()
        )
        for other in rows:
            other.confirmed = False
    row.confirmed = wanted
    row.confirmed_by = UUID(ctx.actor_id) if wanted else None
    publish(ctx.db, ctx.tenant_id, row.first, row.last, counted)
    ctx.db.flush()


def share(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    confirm(ctx, UUID(str(record_id)), {"confirmed": True})


def take_back(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    confirm(ctx, UUID(str(record_id)), {"confirmed": False})


def _shared(
    db: Any, tenant_id: UUID, first: date, last: date, *, held: bool = False
) -> list[Any]:
    query = (
        select(HeadcountShare)
        .where(
            HeadcountShare.tenant_id == tenant_id,
            HeadcountShare.first == first,
            HeadcountShare.last == last,
        )
        .order_by(HeadcountShare.part)
    )
    return list(db.scalars(query.with_for_update() if held else query))


def publish(
    db: Any,
    tenant_id: UUID,
    first: date,
    last: date,
    counted: Mapping[str, int] | None,
) -> None:
    """What the period's list says now; ``None``: taken back. A group nobody is
    in any more says 0."""
    found = _shared(db, tenant_id, first, last, held=True)
    held = {row.part: row for row in found}
    if counted is None:
        for row in held.values():
            row.value = row.earlier = row.total = None
            row.left_out = "no longer shared"
        return
    total = sum(counted.values())
    for part in sorted({*counted, *held}):
        number = str(counted.get(part, 0))
        row = held.get(part)
        if row is None:
            # a group new in a correction was nought before
            before = "0" if held else None
            db.add(
                HeadcountShare(
                    id=uuid.uuid5(tenant_id, f"headcount:{first}:{last}:{part}"),
                    tenant_id=tenant_id,
                    part=part,
                    first=first,
                    last=last,
                    value=number,
                    earlier=before,
                    total=total,
                    left_out=None,
                    said_value=number,
                    said_earlier=before,
                )
            )
            continue
        if row.said_value != number:
            row.said_earlier, row.said_value = row.said_value, number
        row.value, row.earlier, row.total = number, row.said_earlier, total
        row.left_out = None


def own_lines(
    db: Any, tenant_id: UUID, first: date, last: date
) -> tuple[list[Any], str]:
    """The confirmed numbers of exactly that period, or why there are none."""
    rows = _of_period(db, tenant_id, first, last)
    if not rows:
        return [], "the staff of this period have not been counted"
    if not rows[0].confirmed:
        return [], "the newest count of the staff waits to be confirmed"
    return [r for r in _shared(db, tenant_id, first, last) if r.value is not None], ""


def take(db: Any, record: Any) -> None:
    said = record.payload
    if said.get("deleted"):
        raise ValueError("a row of the headcount list is never removed")
    sent = said["record"]
    values: dict[str, Any] = {
        "source": str(said["source_application"])[:80],
        "part": str(sent["part"])[:120],
        "value": None if sent["value"] is None else int(sent["value"]),
        "earlier": None if sent["earlier"] is None else int(sent["earlier"]),
        "total": None if sent["total"] is None else int(sent["total"]),
        "first": date.fromisoformat(sent["first"]),
        "last": date.fromisoformat(sent["last"]),
        "left_out": None if sent["left_out"] is None else str(sent["left_out"])[:300],
        "read_at": datetime.now(UTC),
        "last_known_on": None,
    }
    row = db.scalar(
        select(OtherHeadcount)
        .where(
            OtherHeadcount.tenant_id == record.tenant_id,
            OtherHeadcount.installation_id == record.installation_id,
            OtherHeadcount.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if row is None:
        db.add(
            OtherHeadcount(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                other_id=str(said["id"]),
                **values,
            )
        )
    else:
        write_fields(OtherHeadcount, row, values)
    db.flush()


def other_lines(
    db: Any,
    tenant_id: UUID,
    source: str,
    first: date,
    last: date,
    now: datetime,
) -> tuple[list[Any], str]:
    """That application's numbers of exactly that period, all groups or none."""
    rows = db.scalars(
        select(OtherHeadcount)
        .where(
            OtherHeadcount.tenant_id == tenant_id,
            OtherHeadcount.source == source,
            OtherHeadcount.first == first,
            OtherHeadcount.last == last,
        )
        .order_by(OtherHeadcount.part)
    ).all()
    if not rows:
        return [], "not received"
    on = current(db, tenant_id, now, SOURCES_POINT)
    said: dict[UUID, list[Any]] = {}
    for row in rows:
        if row.installation_id in on:
            said.setdefault(row.installation_id, []).append(row)
    if not said:
        return [], LAST_KNOWN
    answers = {
        tuple((r.part, r.value) for r in group if r.value != 0)
        for group in said.values()
    }
    if len(answers) > 1:
        return [], "two connections say different numbers"
    group = next(iter(said.values()))
    if any(r.value is None for r in group):
        return [], group[0].left_out or "no longer shared"
    if {r.total for r in group} != {sum(r.value for r in group)}:
        return [], "not all groups of the period have arrived"
    return group, ""


__all__ = [
    "DECLARATION",
    "MEASURE",
    "READ_SCOPE",
    "RESOURCE",
    "SOURCES_POINT",
    "confirm",
    "other_lines",
    "own_lines",
    "prepare",
    "publish",
    "router",
    "take",
]
