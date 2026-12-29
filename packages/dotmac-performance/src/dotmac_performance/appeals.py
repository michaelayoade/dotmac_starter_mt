"""An appeal against one completed appraisal.

A private case like a grievance (`dotmac_people.private_case_known_to`): written
as a draft, sent from its own page. Whoever decided the result (the reviewer,
the head by line, who sent the review and who completed it) is kept at filing
and shut out for good. Nothing of it stands on the appraisal, which it never
changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from typing import Any, Final, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import access_holds, role_rights
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.datasets import STAFF, Use, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    helped,
    kept,
    lets_go,
    moment,
    reference,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype_resource import OwnDetail
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.record_actions import Step, names_of
from dotmac_kernel.records import Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.suggestions import Suggested, Suggestion
from dotmac_kernel.table_words import say
from dotmac_kernel.write_rules import never_deleted
from dotmac_people import (
    leaders_of,
    private_case_handlers,
    private_case_known_to,
    private_case_names,
    private_case_note,
    private_case_supers,
    staff_of,
    staff_record,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_performance.appraisals import Appraisal
from dotmac_performance.lists import SCHEMA, employee
from dotmac_performance.notices import APPEAL_UNREAD, APPEAL_UPDATE, APPEAL_WAITING
from dotmac_performance.settings import APPEAL_DAYS

HANDLE: Final = "performance.appraisal_appeal.handle"
_SENT: Final = ("raised", "being_handled")
_STILL_OPEN: Final = ("draft", "raised", "being_handled", "decided")
#: Rows beside readers and the shut-out: who passed it on, and since when a
#: draft was last found with nobody to handle it.
_PASSED: Final = "passed"
_HELD: Final = "held"
_EVERYBODY: Final = "everybody"


class AppealStatus(StrEnum):
    DRAFT = "draft"
    RAISED = "raised"
    BEING_HANDLED = "being_handled"
    DECIDED = "decided"
    CLOSED = "closed"
    TAKEN_BACK = "taken_back"
    REMOVED = "removed"


class Upheld(StrEnum):
    YES = "yes"
    PARTLY = "partly"
    NO = "no"


def _step(
    code: str,
    label: str,
    right: str,
    froms: tuple[str, ...],
    to: str,
    **more: Any,
) -> Any:
    return action(
        code,
        label,
        right=f"performance.appraisal_appeal.{right}",
        from_states=froms,
        to=to,
        **more,
    )


def _send_choices(ctx: Any, record_id: UUID) -> Any:
    return send_choices(ctx, record_id)


def _give_choices(ctx: Any, record_id: UUID) -> Any:
    return give_choices(ctx, record_id)


def _same_choices(ctx: Any, record_id: UUID) -> Any:
    return same_choices(ctx, record_id)


class AppraisalAppeal(Record):
    __tablename__ = "appraisal_appeals"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = declare_kind(
        "appraisal_appeal",
        "Appraisal appeal",
        made_by=("dotmac_performance.appeals:_made",),
        read="performance.appraisal_appeal.read",
        change="performance.appraisal_appeal.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="about",
        lifecycle=steps(
            "status",
            start="draft",
            may_start=("raised",),
            actions=(
                _step(
                    "send",
                    "Send",
                    "answer",
                    ("draft",),
                    "raised",
                    ask={
                        "to": Suggested(
                            "Who will be able to read it",
                            _send_choices,
                            seen_only=True,
                        )
                    },
                    undone_by="can't be undone, because it has been read; it can "
                    "be taken back",
                ),
                _step(
                    "remove",
                    "Remove this draft",
                    "answer",
                    ("draft",),
                    "removed",
                    undone_by="restore",
                ),
                _step(
                    "restore",
                    "Bring the draft back",
                    "answer",
                    ("removed",),
                    "draft",
                    undone_by="remove",
                ),
                lets_go(
                    _step(
                        "take_back",
                        "Take back",
                        "answer",
                        _SENT,
                        "taken_back",
                        undone_by="can't be undone",
                    )
                ),
                _step(
                    "take",
                    "Start handling",
                    "handle",
                    ("raised",),
                    "being_handled",
                    undone_by="It stays being handled.",
                ),
                _step(
                    "give",
                    "Give to another handler",
                    "handle",
                    (*_SENT, "decided", "closed"),
                    "",
                    ask={"handler": Suggested("Handler", _give_choices)},
                    undone_by="can't be undone, because they may have read it",
                ),
                lets_go(
                    _step(
                        "same_as",
                        "Close as the same as another",
                        "handle",
                        _SENT,
                        "closed",
                        ask={"first": Suggested("The same as", _same_choices)},
                        undone_by="reopen",
                    )
                ),
                _step(
                    "note",
                    "Add a note",
                    "handle",
                    (*_SENT, "decided"),
                    "",
                    ask={"note": text("Note", 2000)},
                    undone_by="A note stays on the case.",
                ),
                _step(
                    "decide",
                    "Decide",
                    "handle",
                    ("being_handled",),
                    "decided",
                    ask={
                        "finding": choice("Upheld", Upheld),
                        "outcome": text("Decision", 2000),
                    },
                    undone_by="can't be undone, because the person is shown it",
                ),
                lets_go(
                    _step(
                        "close",
                        "Close",
                        "handle",
                        ("decided",),
                        "closed",
                        undone_by="reopen",
                    )
                ),
                _step(
                    "reopen",
                    "Reopen",
                    "handle",
                    ("closed",),
                    "being_handled",
                    reason=True,
                    undone_by="Decide and close it again.",
                ),
            ),
        ),
        unrecorded=("grounds", "notes", "decision", "upheld", "entered_why"),
        never_out="Private: seen on the appeal's own pages only",
        ends=kept("An appeal is kept."),
        shown=(
            shown_to(
                "staff",
                account="employee_id",
                fields=(
                    "about",
                    "grounds",
                    "status",
                    "appraisal_id",
                    "upheld",
                    "decision",
                    "sent_at",
                    "decided_at",
                ),
                creates=("appraisal_id", "grounds"),
                changes=("grounds",),
                actions=("send", "remove", "restore", "take_back"),
                way_in=("take_back",),
                attaches=("draft", "raised"),
                named="My appeals",
            ),
        ),
    )

    employee_id: Mapped[UUID] = employee("Raised by", Use.LIST | Use.PAGE | Use.CREATE)
    # no link: nothing of an appeal stands on the appraisal or in its relations
    appraisal_id: Mapped[str | None] = helped(
        text("Appraisal", 36, uses=Use.PAGE | Use.CREATE),
        "Left empty by a handler: their latest completed appraisal.",
    )
    #: The appraisal round's name; never the person's words.
    about: Mapped[str] = text("Appraisal round", 160, uses=Use.LIST | Use.PAGE)
    grounds: Mapped[str] = text(
        "Why the result should change", 4000, uses=Use.PAGE | Use.CREATE | Use.CHANGE
    )
    status: Mapped[str] = choice(
        "Status", AppealStatus, uses=Use.LIST | Use.PAGE | Use.FILTER
    )
    upheld: Mapped[str | None] = choice("Upheld", Upheld, uses=Use.PAGE)
    decision: Mapped[str | None] = text("Decision", 2000, uses=Use.PAGE)
    notes: Mapped[str | None] = text("Handlers' notes", 20000, uses=Use.PAGE)
    sent_at: Mapped[datetime | None] = moment("Sent", uses=Use.LIST | Use.PAGE)
    decided_at: Mapped[datetime | None] = moment("Decided", uses=Use.PAGE)
    entered_why: Mapped[str | None] = text(
        "Why it was entered for them", 500, uses=Use.PAGE
    )


class AppealPerson(Base):
    """Who may read one appeal, and who decided its result and never may."""

    __tablename__ = "appeal_people"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_appeal_people_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "appeal_id",
            "employee_id",
            "role",
            name="uq_appeal_people_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "appeal_id"],
            [
                f"{SCHEMA}.appraisal_appeals.tenant_id",
                f"{SCHEMA}.appraisal_appeals.id",
            ],
            name="fk_appeal_people_appeal_id",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_appeal_people_tenant",
        ),
    )
    appeal_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    role: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    why: Mapped[str] = mapped_column(sa.String(8), nullable=False, default="")
    added_by_party_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


say(
    AppealPerson,
    read=("performance.appraisal_appeal.handle",),
    written_by=("dotmac_performance.appeals:_add",),
    sees="who the appeal's own rule shows it to",
)


# the database grants no DELETE on it either (pf_0005)
never_deleted("appeal_people", "who could read and who was kept out of an appeal")


def _refused(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def hidden_from(viewer: Viewer) -> Any:
    return private_case_known_to(
        viewer, AppraisalAppeal, AppealPerson, AppealPerson.appeal_id, HANDLE
    )


def _people(db: Session, case: Any, role: str) -> set[UUID]:
    return set(
        db.scalars(
            sa.select(AppealPerson.employee_id).where(
                AppealPerson.tenant_id == case.tenant_id,
                AppealPerson.appeal_id == case.id,
                AppealPerson.role == role,
            )
        )
    )


def _add(db: Session, case: Any, employee_id: UUID, role: str, by: UUID) -> None:
    if employee_id in _people(db, case, role):
        return
    db.add(
        AppealPerson(
            id=uuid4(),
            tenant_id=case.tenant_id,
            appeal_id=case.id,
            employee_id=employee_id,
            role=role,
            why="decided" if role == "shut" else "",
            added_by_party_id=by,
        )
    )
    db.flush()


def _decided(db: Session, tenant_id: UUID, appraisal: Any) -> set[UUID]:
    """The staff who decided the result: the reviewer, every leader by line
    (each could read and write the appraisal), and who sent and who completed
    the review."""
    found: set[UUID] = set()
    if appraisal.reviewer_id is not None:
        found.add(appraisal.reviewer_id)
    # who judged is asked on the last working day, once that day is over
    today = company_day(db, tenant_id, datetime.now(UTC))
    person = staff_record(db, appraisal.employee_id)
    last = None if person is None else person.date_of_leaving
    day = today if last is None else min(today, last)
    found.update(
        one.employee_id for one in leaders_of(db, tenant_id, appraisal.employee_id, day)
    )
    acts = [
        name
        for name in names_of("performance", Appraisal)
        if name.endswith(("send_review", "complete"))
    ]
    actors = db.scalars(
        sa.select(AuditEvent.actor_party_id).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.entity_id == str(appraisal.id),
            AuditEvent.action.in_(acts),
        )
    )
    for actor in actors:
        person = None if actor is None else staff_of(db, tenant_id, actor)
        if person is not None:
            found.add(person.id)
    return found - {appraisal.employee_id}


def _would_read(db: Session, case: Any) -> list[Any]:
    shut = _people(db, case, "shut")
    return [
        person
        for person in private_case_handlers(db, case.tenant_id, HANDLE)
        if person.id != case.employee_id and person.id not in shut
    ]


def _readers_now(db: Session, case: Any) -> list[Any]:
    readers = _people(db, case, "reader")
    return [p for p in _would_read(db, case) if p.id in readers]


_NEVER_HANDLES: Final = "Took part in the result, can read it, never handles it"


def _decided_named(db: Session, case: Any) -> tuple[list[Any], list[Any]]:
    """Who decided the result, by name: those kept out, and those with the
    Super administrator role, who read it and never handle it."""
    kept_out: list[Any] = []
    reading: list[Any] = []
    for employee_id in sorted(_people(db, case, "shut"), key=str):
        person = staff_record(db, employee_id)
        if person is None:
            continue
        above = role_rights.has_super_role(db, case.tenant_id, person.party_id)
        (reading if above else kept_out).append(person)
    return kept_out, reading


def _who_words(db: Session, case: Any, read: list[Any]) -> str:
    above = private_case_supers(db, case.tenant_id)
    kept_out, reading = _decided_named(db, case)
    words = (
        f"Handlers: {private_case_names(read, 'employee_name')}. These people have "
        "every right and can read this case: "
        f"{private_case_names(above, 'display_name')}. Decided the result and "
        f"kept out: {private_case_names(kept_out, 'employee_name')}."
    )
    if reading:
        words += f" {_NEVER_HANDLES}: {private_case_names(reading, 'employee_name')}."
    if not read and not _free_above(db, case):
        words += f" {_NOBODY_CAN}"
    return words


def _mark(words: str) -> str:
    return sha256(words.encode()).hexdigest()[:32]


def _free_above(db: Session, case: Any) -> list[Any]:
    """Super administrators who can act now (no leave or suspension) and
    neither raised it nor had a part in the result."""
    shut = _people(db, case, "shut") | {case.employee_id}
    free = []
    for party in private_case_supers(db, case.tenant_id):
        mine = staff_of(db, case.tenant_id, party.id)
        held = access_holds.current(db, case.tenant_id, party.id) is not None
        if not held and (mine is None or mine.id not in shut):
            free.append(party)
    return free


_NOBODY_CAN: Final = "Nobody is there who may handle it now."


def _held_mark(db: Session, case: Any) -> Any:
    return db.scalar(
        sa.select(AppealPerson).where(
            AppealPerson.tenant_id == case.tenant_id,
            AppealPerson.appeal_id == case.id,
            AppealPerson.role == _HELD,
        )
    )


def _in_time(db: Session, case: Any, appraisal: Any) -> bool:
    """Within the days of the appraisal, or of the last day on which a draft
    made in time had nobody to go to."""
    last = _last_day(db, case.tenant_id)
    if appraisal.done_on >= last:
        return True
    mark = _held_mark(db, case)
    return mark is not None and company_day(db, case.tenant_id, mark.added_at) >= last


def _keep_in_time(db: Session, case: Any, now: datetime) -> None:
    """Marks a draft still in time that nobody can handle today."""
    appraisal = db.get(Appraisal, UUID(case.appraisal_id))
    if appraisal is None or not _in_time(db, case, appraisal):
        return
    if _would_read(db, case) or _free_above(db, case):
        return
    mark = _held_mark(db, case)
    if mark is None:
        person = staff_record(db, case.employee_id)
        if person is not None:
            _add(db, case, person.id, _HELD, person.party_id)
            mark = _held_mark(db, case)
    if mark is not None:
        mark.added_at = now
        db.flush()


def _others(db: Session, case: Any, seen: Any = None) -> list[Any]:
    """The other appeals of the same appraisal."""
    return list(
        db.scalars(
            sa.select(AppraisalAppeal)
            .where(
                AppraisalAppeal.tenant_id == case.tenant_id,
                AppraisalAppeal.appraisal_id == case.appraisal_id,
                AppraisalAppeal.id != case.id,
                sa.true() if seen is None else seen,
            )
            .order_by(AppraisalAppeal.sent_at, AppraisalAppeal.id)
        )
    )


def _stands_before(first: Any, case: Any) -> bool:
    """``first`` was sent earlier and is being dealt with or was decided, so
    ``case`` may be closed as the same without losing the appeal."""
    standing = first.status in ("raised", "being_handled", "decided") or (
        first.status == "closed" and first.upheld is not None
    )
    return (
        standing
        and first.sent_at is not None
        and case.sent_at is not None
        and (first.sent_at, str(first.id)) < (case.sent_at, str(case.id))
    )


def _seen_others(ctx: ListContext, case: Any) -> list[Any]:
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
    return _others(ctx.db, case, hidden_from(viewer))


def same_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    case = _case(ctx, record_id)
    if case is None or not _may_handle(ctx.db, case, UUID(ctx.actor_id)):
        return []
    return [
        Suggestion(str(one.id), f"{one.about}, sent {one.sent_at:%d %B %Y %H:%M}")
        for one in _seen_others(ctx, case)
        if _stands_before(one, case)
    ]


def same_appraisal(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """On a case's page: the others of its appraisal this reader may also know."""
    case = _case(ctx, UUID(record_id))
    if case is None or not _may_handle(ctx.db, case, UUID(ctx.actor_id)):
        return []
    return [
        Entry(
            str(one.id),
            one.sent_at,
            "",
            f"Another appeal of the same appraisal: {one.status.replace('_', ' ')}",
        )
        for one in _seen_others(ctx, case)
        if one.sent_at is not None
    ][offset : offset + limit]


def _case(ctx: ListContext, record_id: UUID) -> Any:
    case = ctx.db.get(AppraisalAppeal, record_id)
    return case if case is not None and case.tenant_id == ctx.tenant_id else None


def _writes(db: Session, case: Any, actor: UUID) -> bool:
    mine = staff_of(db, case.tenant_id, actor)
    return mine is not None and mine.id == case.employee_id


def _may_handle(db: Session, case: Any, actor: UUID) -> bool:
    if role_rights.is_super_administrator(db, case.tenant_id, actor):
        return True
    if case.status in ("draft", "removed"):
        return False
    return any(p.party_id == actor for p in _readers_now(db, case))


def _had_a_part(db: Session, case: Any, actor: UUID) -> bool:
    mine = staff_of(db, case.tenant_id, actor)
    return mine is not None and mine.id in _people(db, case, "shut")


def _may_not_give(db: Session, case: Any, actor: UUID) -> bool:
    """Whoever had a part in the result hands it on only when nobody else can."""
    if not _had_a_part(db, case, actor):
        return False
    return bool(_readers_now(db, case) or _free_above(db, case))


def send_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    case = _case(ctx, record_id)
    if case is None or not _writes(ctx.db, case, UUID(ctx.actor_id)):
        return []
    words = _who_words(ctx.db, case, _would_read(ctx.db, case))
    return [Suggestion(_mark(words), words)]


def give_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    case = _case(ctx, record_id)
    actor = UUID(ctx.actor_id)
    if case is None or not _may_handle(ctx.db, case, actor):
        return []
    if _may_not_give(ctx.db, case, actor):
        return []
    if _had_a_part(ctx.db, case, actor):
        # they choose nobody: it goes to all, or to none
        eligible = _would_read(ctx.db, case)
        if not eligible:
            return []
        names = private_case_names(eligible, "employee_name")
        return [Suggestion(_EVERYBODY, f"Everybody who may handle it now: {names}")]
    readers = _people(ctx.db, case, "reader")
    return [
        Suggestion(str(p.id), p.employee_name)
        for p in _would_read(ctx.db, case)
        if p.id not in readers
    ]


def _last_day(db: Session, tenant_id: UUID) -> date:
    days = int(resolve(db, APPEAL_DAYS, tenant_id=tenant_id))
    return company_day(db, tenant_id, datetime.now(UTC)) - timedelta(days=days)


def _taken(
    db: Session,
    tenant_id: UUID,
    appraisal_id: UUID,
    but: UUID,
    seen: Any = None,
) -> bool:
    """Whether an appeal of this appraisal stands open. ``seen`` narrows it to
    those the asker may know: a refusal never tells of another."""
    return (
        db.scalar(
            sa.select(AppraisalAppeal.id)
            .where(
                AppraisalAppeal.tenant_id == tenant_id,
                AppraisalAppeal.appraisal_id == str(appraisal_id),
                AppraisalAppeal.id != but,
                AppraisalAppeal.status.in_(_STILL_OPEN),
                sa.true() if seen is None else seen,
            )
            .limit(1)
        )
        is not None
    )


def own_appraisals(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """One's own appraisals that may still be appealed."""
    person = staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if person is None:
        return ()
    rows = ctx.db.scalars(
        sa.select(Appraisal)
        .where(
            Appraisal.tenant_id == ctx.tenant_id,
            Appraisal.employee_id == person.id,
            Appraisal.status == "completed",
            Appraisal.done_on >= _last_day(ctx.db, ctx.tenant_id),
        )
        .order_by(Appraisal.done_on.desc())
    )
    return tuple((str(a.id), f"{a.round_name}") for a in rows)


def _made(
    ctx: ListContext,
    record_id: UUID,
    values: Mapping[str, Any],
    employee_id: UUID,
    *,
    in_time: bool,
    refuse: UUID | None = None,
    seen: Any = None,
    status: Literal["draft", "raised"] = "draft",
    sent_at: datetime | None = None,
    entered_why: str | None = None,
) -> Any:
    # held, so that two at once don't both find none open
    chosen = str(values.get("appraisal_id") or "").strip()
    if not chosen and not in_time:
        chosen = str(
            ctx.db.scalar(
                sa.select(Appraisal.id)
                .where(
                    Appraisal.tenant_id == ctx.tenant_id,
                    Appraisal.employee_id == employee_id,
                    Appraisal.status == "completed",
                )
                .order_by(Appraisal.done_on.desc())
                .limit(1)
            )
            or ""
        )
    try:
        wanted = UUID(chosen)
    except ValueError:
        raise _refused("Choose one of the completed appraisals.") from None
    appraisal = ctx.db.get(Appraisal, wanted, with_for_update=True)
    if (
        appraisal is None
        or appraisal.tenant_id != ctx.tenant_id
        or appraisal.employee_id != employee_id
        or appraisal.status != "completed"
    ):
        raise _refused("Choose one of the completed appraisals.")
    decided = _decided(ctx.db, ctx.tenant_id, appraisal)
    # before anything is looked up: they learn nothing of what stands
    if refuse in decided:
        raise _refused("You decided this result; another handler enters it.")
    if in_time and appraisal.done_on < _last_day(ctx.db, ctx.tenant_id):
        raise _refused("The days to appeal it have passed.")
    if _taken(ctx.db, ctx.tenant_id, appraisal.id, record_id, seen):
        raise _refused("There is already an appeal for this appraisal.")
    grounds = str(values.get("grounds") or "").strip()
    if not grounds:
        raise _refused("Say why the result should change.")
    case = AppraisalAppeal(
        id=record_id,
        tenant_id=ctx.tenant_id,
        employee_id=employee_id,
        appraisal_id=str(appraisal.id),
        about=appraisal.round_name,
        grounds=grounds,
        status="raised" if status == "raised" else "draft",
        sent_at=sent_at,
        entered_why=entered_why,
    )
    ctx.db.add(case)
    ctx.db.flush()
    for person in decided:
        _add(ctx.db, case, person, "shut", UUID(ctx.actor_id))
    return case


def new_own(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    case = _made(ctx, record_id, values, UUID(str(values["employee_id"])), in_time=True)
    _keep_in_time(ctx.db, case, ctx.now)
    return record_id


def enter_for(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A handler enters an appeal, also a late one, for somebody suspended."""
    actor = UUID(ctx.actor_id)
    employee = staff_record(ctx.db, UUID(str(values["employee_id"])))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        raise _refused("The person is not there.")
    mine = staff_of(ctx.db, ctx.tenant_id, actor)
    handles = mine is not None and any(
        p.id == mine.id for p in private_case_handlers(ctx.db, ctx.tenant_id, HANDLE)
    )
    if not (
        handles or role_rights.is_super_administrator(ctx.db, ctx.tenant_id, actor)
    ):
        raise _refused("Only a handler enters an appeal for somebody.")
    if mine is not None and mine.id == employee.id:
        raise _refused("Write your own from My appeals.")
    if access_holds.current(ctx.db, ctx.tenant_id, employee.party_id) is None:
        raise _refused("A person who can sign in raises their own.")
    why = str(values.get("why_entered") or "").strip()
    if not why:
        raise _refused("Say why you enter it for them.")
    case = _made(
        ctx,
        record_id,
        values,
        employee.id,
        in_time=False,
        refuse=None if mine is None else mine.id,
        # an appeal this handler may not know is entered beside, not told of
        seen=hidden_from(Viewer(actor, lambda code: handles and code == HANDLE, STAFF)),
        status="raised",
        sent_at=ctx.now,
        entered_why=why,
    )
    if mine is not None:
        _add(ctx.db, case, mine.id, "reader", actor)
    _tell_person(ctx.db, case, "received", ctx.now)
    return record_id


def not_by_staff(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    raise _refused("Only the person who wrote it changes it.")


def _mine(db: Session, case: Any, actor: UUID) -> None:
    if not _writes(db, case, actor):
        raise _refused("Only the person who raised it does that.")


def _theirs_to_handle(db: Session, case: Any, actor: UUID) -> None:
    if not _may_handle(db, case, actor):
        raise _refused("The record is not there.")
    mine = staff_of(db, case.tenant_id, actor)
    if mine is not None and (
        mine.id == case.employee_id or mine.id in _people(db, case, "shut")
    ):
        # also a Super administrator: they may read it, not handle it
        raise _refused("Nobody handles an appeal of a result they had a part in.")


def send(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)
    appraisal = db.get(Appraisal, UUID(case.appraisal_id), with_for_update=True)
    if appraisal is None or appraisal.status != "completed":
        raise _refused("The appraisal is no longer completed.")
    if not _in_time(db, case, appraisal):
        raise _refused("The days to appeal it have passed.")
    if _taken(db, case.tenant_id, appraisal.id, case.id):
        raise _refused("There is already an appeal for this appraisal.")
    # who decided since the draft was written is shut out too
    for person in _decided(db, case.tenant_id, appraisal):
        _add(db, case, person, "shut", actor)
    read = _would_read(db, case)
    if not read and not _free_above(db, case):
        raise _refused(_NOBODY_CAN)
    if value.values.get("to") != _mark(_who_words(db, case, read)):
        raise _refused("Who can read it has changed. Look again and send.")
    for person in read:
        _add(db, case, person.id, "reader", actor)
    case.sent_at = datetime.now(UTC)
    _tell_handlers(db, case, read, case.sent_at)
    if not read:
        _tell_unread(db, case, case.sent_at)


def _nothing_but_mine(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)


def restore(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)
    if _taken(db, case.tenant_id, case.appraisal_id, case.id):
        raise _refused("There is already an appeal for this appraisal.")


def take(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    _tell_person(db, case, "handled", datetime.now(UTC))


def give(db: Session, case: Any, value: Any, actor: UUID) -> None:
    if not _may_handle(db, case, actor) or _writes(db, case, actor):
        raise _refused("The record is not there.")
    if _may_not_give(db, case, actor):
        raise _refused("Nobody handles an appeal of a result they had a part in.")
    chosen = str(value.values.get("handler") or "")
    mine = staff_of(db, case.tenant_id, actor)
    if mine is not None and mine.id in _people(db, case, "shut"):
        _pass_on(db, case, mine, chosen, actor)
        return
    person = next((p for p in _would_read(db, case) if str(p.id) == chosen), None)
    if person is None:
        raise _refused("They can't be given this one.")
    _add(db, case, person.id, "reader", actor)
    _tell_handlers(db, case, [person], datetime.now(UTC))


def _pass_on(db: Session, case: Any, mine: Any, chosen: str, actor: UUID) -> None:
    """To everybody who may handle it now, never one of their choosing; on the
    case, and the writer has news of it."""
    eligible = _would_read(db, case)
    if chosen != _EVERYBODY or not eligible:
        raise _refused("You had a part: it goes to everybody or to nobody.")
    for person in eligible:
        _add(db, case, person.id, "reader", actor)
    _add(db, case, mine.id, _PASSED, actor)
    now = datetime.now(UTC)
    _tell_handlers(db, case, eligible, now)
    _tell_person(db, case, "passed", now)


def note(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    words = str(value.values.get("note") or "").strip()
    if not words:
        raise _refused("Write the note.")
    private_case_note(db, case, actor, words)


def same_as(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    chosen = str(value.values.get("first") or "")
    first = next(
        (
            one
            for one in _others(db, case)
            if str(one.id) == chosen and _may_handle(db, one, actor)
        ),
        None,
    )
    if first is None or not _stands_before(first, case):
        raise _refused("That one can't be chosen.")
    sent = company_day(db, case.tenant_id, first.sent_at)
    words = f"Closed as the same as your appeal sent {sent:%d %B %Y}."
    case.decision = words
    private_case_note(db, case, actor, words)
    _tell_person(db, case, "same", datetime.now(UTC))


def decide(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    words = str(value.values.get("outcome") or "").strip()
    upheld = str(value.values.get("finding") or "")
    if not words or upheld not in set(Upheld):
        raise _refused("Say whether it is upheld, and write the decision.")
    case.upheld, case.decision = upheld, words
    case.decided_at = datetime.now(UTC)
    _tell_person(db, case, "decided", case.decided_at)


def close(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)


def reopen(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    if case.upheld is None:  # closed as the same: nothing was decided
        case.decision = None
    _tell_person(db, case, "reopened", datetime.now(UTC))


def _rule(run: Any) -> Any:
    def rule(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
        db = sa.orm.object_session(record)
        assert db is not None
        run(db, record, value, UUID(locked.actor_id))
        return ()

    return rule


STEPS: Final = {
    code: Step(rule=_rule(run))
    for code, run in (
        ("send", send),
        ("remove", _nothing_but_mine),
        ("restore", restore),
        ("take_back", _nothing_but_mine),
        ("take", take),
        ("give", give),
        ("same_as", same_as),
        ("note", note),
        ("decide", decide),
        ("close", close),
        ("reopen", reopen),
    )
}


def _tell(
    db: Session, case: Any, code: str, who: str, to: UUID, key: str, now: datetime
) -> None:
    raise_notice(
        db,
        case.tenant_id,
        code,
        key=f"{code}:{case.id}:{key}",
        values={"day": company_day(db, case.tenant_id, now).isoformat()},
        audiences={who: [to]},
        now=now,
    )


def _tell_person(db: Session, case: Any, step: str, now: datetime) -> None:
    person = staff_record(db, case.employee_id)
    if person is not None:
        key = f"{step}:{now.isoformat()}"
        _tell(db, case, APPEAL_UPDATE.code, "person", person.party_id, key, now)


def _tell_handlers(db: Session, case: Any, people: list[Any], now: datetime) -> None:
    for p in people:
        code = APPEAL_WAITING.code
        _tell(db, case, code, "handler", p.party_id, str(p.id), now)


def _tell_unread(db: Session, case: Any, now: datetime) -> None:
    for party in private_case_supers(db, case.tenant_id):
        code = APPEAL_UNREAD.code
        _tell(db, case, code, "administrator", party.id, str(party.id), now)


def tell_unread(db: Session, tenant_id: UUID, now: datetime) -> None:
    """The daily look: drafts nobody could take keep their days, and sent cases
    nobody reads are told of."""
    for draft in db.scalars(
        sa.select(AppraisalAppeal).where(
            AppraisalAppeal.tenant_id == tenant_id,
            AppraisalAppeal.status == "draft",
        )
    ):
        _keep_in_time(db, draft, now)
    for case in db.scalars(
        sa.select(AppraisalAppeal).where(
            AppraisalAppeal.tenant_id == tenant_id,
            AppraisalAppeal.status.in_(_SENT),
        )
    ):
        if not _readers_now(db, case):
            _tell_unread(db, case, now)


def own_record(ctx: ListContext, record_id: UUID) -> OwnDetail:
    case = _case(ctx, record_id)
    if case is None or not _writes(ctx.db, case, UUID(ctx.actor_id)):
        return OwnDetail()
    db = ctx.db
    unsent = case.status in ("draft", "removed")
    read = _would_read(db, case) if unsent else _readers_now(db, case)
    kept_out, reading = _decided_named(db, case)
    figures = [
        (
            "Handlers who will read it" if unsent else "Handlers who can read it",
            private_case_names(read, "employee_name"),
        ),
        (
            "Have every right and can read it",
            private_case_names(private_case_supers(db, ctx.tenant_id), "display_name"),
        ),
        (
            "Decided the result and never see this",
            private_case_names(kept_out, "employee_name"),
        ),
    ]
    if reading:
        figures.append((_NEVER_HANDLES, private_case_names(reading, "employee_name")))
    if unsent and not read and not _free_above(db, case):
        figures.append(("Can't be sent", _NOBODY_CAN))
    passed = [staff_record(db, i) for i in _people(db, case, _PASSED)]
    if passed:
        figures.append(
            (
                "Passed on by somebody who had a part, to everybody who may handle it",
                private_case_names([p for p in passed if p], "employee_name"),
            )
        )
    if unsent:
        figures.insert(
            0,
            (
                "Not sent",
                "Nobody who handles appeals sees this until you send it. A Super "
                "administrator can.",
            ),
        )
    return OwnDetail(figures=tuple(figures))


def people_of(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    case = _case(ctx, UUID(record_id))
    if case is None or not _may_handle(ctx.db, case, UUID(ctx.actor_id)):
        return []
    rows = ctx.db.scalars(
        sa.select(AppealPerson)
        .where(
            AppealPerson.tenant_id == ctx.tenant_id,
            AppealPerson.appeal_id == case.id,
            AppealPerson.role != _HELD,
        )
        .order_by(AppealPerson.added_at, AppealPerson.id)
        .limit(limit)
        .offset(offset)
    ).all()
    out = []
    for row in rows:
        person = staff_record(ctx.db, row.employee_id)
        words = {
            "reader": "Given to them",
            _PASSED: "Passed it on to everybody who may handle it: they had a part",
        }.get(row.role, "Decided the result")
        out.append(
            Entry(
                str(row.id),
                row.added_at,
                "",
                f"{person.employee_name if person else ''}: {words}",
            )
        )
    return out


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AppealPerson,
        "added_by_party_id",
        reference(
            "Added by",
            why="Who added the name.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = ["HANDLE", "AppealPerson", "AppraisalAppeal"]
