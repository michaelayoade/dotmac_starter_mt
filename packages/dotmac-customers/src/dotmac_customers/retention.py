"""Keeping a customer who may leave: one case, the contacts made, a promise to
pay noted, and how it ended.

The case holds no amounts. A promise to pay is only a note here: a payment
arrangement belongs to collections, is chosen only where that module is loaded,
and is never made or changed from a case.
"""

from __future__ import annotations

import enum
import importlib
import tomllib
from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from importlib import resources, util
from pathlib import Path
from typing import Any, Final, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    day,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    must,
    none,
    reference,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec, ListContext
from dotmac_kernel.party_held import ignored, moves, says
from dotmac_kernel.record_actions import Act, Locked, Step
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from dotmac_kernel.suggestions import Suggestion, suggested
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, select
from sqlalchemy.orm import Mapped, Session, object_session

from dotmac_customers.models import SCHEMA, CustomerAccount
from dotmac_customers.points import why_left

__all__ = [
    "ARRANGEMENTS_POINT",
    "LEAVING_READ",
    "LIST_RIGHTS",
    "READ",
    "REPORTS",
    "RESOURCES",
    "SETTINGS",
    "WORK",
    "RetentionCase",
    "RetentionContact",
    "RetentionOutcome",
    "RetentionReason",
    "add_examples",
    "ask",
    "open_case",
    "wire",
]

#: Who left and why: for whoever leads.
LEAVING_READ: Final = "customers.leaving.read"
#: ``Partner`` of an object with ``right`` (the owner module's right to see an
#: arrangement) and ``of(db, tenant_id, customer_id) -> [(arrangement, words)]``.
ARRANGEMENTS_POINT: Final = "customers.arrangements"
#: Cases, and the contacts read through them.
READ: Final = "customers.retention_case.read"
_READ_REASON: Final = "customers.retention_reason.read"
_READ_OUTCOME: Final = "customers.retention_outcome.read"
#: The two lists a case and a contact choose from.
LIST_RIGHTS: Final = (_READ_REASON, _READ_OUTCOME)
WORK: Final = "customers.retention.work"
#: Who edits the lists and the settings of keeping customers.
SETTINGS: Final = "customers.retention.settings"

#: The customer list's own right.
_CUSTOMERS_READ: Final = "customers.read"
_EDITED = Use.LIST | Use.PAGE | Use.CREATE | Use.CHANGE
_SHOWN = Use.LIST | Use.PAGE


class RetentionReason(Record):
    """Why a customer may leave: the administrator's own list."""

    __tablename__ = "customer_retention_reasons"
    __kind__ = kind(
        "retention_reason",
        "Risk reason",
        read=_READ_REASON,
        change=SETTINGS,
        lifecycle=none("switched on and off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        plural="Risk reasons",
        ends="active",
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uq_retention_reasons_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 120, uses=_EDITED | Use.SEARCH)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


class RetentionOutcome(Record):
    """What came of one contact: the administrator's own list."""

    __tablename__ = "customer_retention_outcomes"
    __kind__ = kind(
        "retention_outcome",
        "Contact outcome",
        read=_READ_OUTCOME,
        change=SETTINGS,
        lifecycle=none("switched on and off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uq_retention_outcomes_name"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 120, uses=_EDITED | Use.SEARCH)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


class CaseStatus(enum.StrEnum):
    OPEN = "open"
    KEPT = "kept"
    LOST = "lost"


def _arrangements(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    can: Callable[[str], bool] | None = None,
) -> list[tuple[str, str]]:
    """This customer's own arrangements, as whoever keeps them says. With
    ``can``, only those whose owner's right the person holds."""
    try:
        found: Any = active_contributions(ARRANGEMENTS_POINT)
    except ContributionError:
        return []
    return [
        (str(key), words)
        for one in found
        if (right := getattr(one.target, "right", "")) and (can is None or can(right))
        for key, words in one.target.of(db, tenant_id, customer_id)
    ]


def _arrangement_choices(ctx: Any, record_id: UUID) -> list[Suggestion]:
    case = ctx.db.get(RetentionCase, record_id)
    if case is None or case.tenant_id != ctx.tenant_id:
        return []
    return [
        Suggestion(value, label)
        for value, label in _arrangements(
            ctx.db, ctx.tenant_id, case.account_id, ctx.can
        )
    ]


def _closing(code: str, label: str, to: str, **more: Any) -> Any:
    return action(
        code, label, right=WORK, from_states=("open",), to=to, reason=True, **more
    )


class RetentionCase(Record):
    """One effort to keep one customer. At most one is open for a customer."""

    __tablename__ = "customer_retention_cases"
    __kind__ = kind(
        "retention_case",
        "Retention case",
        read=READ,
        change=WORK,
        lifecycle=steps(
            "status",
            start="open",
            running=("open",),
            actions=(
                action(
                    "plan_next",
                    "Set the next date",
                    right=WORK,
                    from_states=("open",),
                    sets=("next_on",),
                    undone_by=(
                        "can't be undone, because the next step is planned "
                        "again over it"
                    ),
                ),
                action(
                    "promise",
                    "Note a promise to pay",
                    right=WORK,
                    from_states=("open",),
                    sets=("promised_on", "promise_note"),
                    undone_by=(
                        "can't be undone, because what was promised to the "
                        "customer stays on the case"
                    ),
                ),
                action(
                    "link_arrangement",
                    "Link a payment arrangement",
                    right=WORK,
                    from_states=("open",),
                    ask={
                        "arrangement": suggested(
                            "Payment arrangement", of=_arrangement_choices
                        )
                    },
                    undone_by=(
                        "can't be undone, because the right arrangement is "
                        "linked the same way"
                    ),
                ),
                _closing(
                    "keep",
                    "Close as kept",
                    "kept",
                    undone_by="reopen",
                ),
                lets_go(
                    _closing(
                        "lose",
                        "Close as lost",
                        "lost",
                        undone_by="reopen",
                    )
                ),
                action(
                    "reopen",
                    "Reopen",
                    right=WORK,
                    from_states=("kept", "lost"),
                    to="open",
                    reason=True,
                    undone_by=(
                        "can't be undone, because the case is closed again as "
                        "kept or lost"
                    ),
                ),
            ),
        ),
        # a case, its list, search, export and figures: only for who may
        # see the customer
        sees=THROUGH_PARENT,
        parent="account_id",
        no_import="A case is opened by a person.",
        must=(must("promised_on", at="promise"),),
        ends=kept("A case is kept or lost; it stays."),
    )
    __table_args__ = (
        sa.Index(
            "uq_retention_cases_open",
            "tenant_id",
            "account_id",
            unique=True,
            postgresql_where=sa.text("status = 'open'"),
            sqlite_where=sa.text("status = 'open'"),
        ),
        {"schema": SCHEMA},
    )

    account_id: Mapped[UUID] = link(
        "customer", "Customer", uses=_SHOWN | Use.CREATE | Use.FILTER
    )
    #: The customer's name when the case was opened.
    name: Mapped[str] = text("Opened for", 200, uses=_SHOWN | Use.SEARCH)
    opened_on: Mapped[date] = day("Opened on", uses=_SHOWN | Use.SORT)
    #: In the person's own words, beside the reason from the list.
    concern: Mapped[str | None] = text(
        "Why they may leave", 200, uses=_EDITED | Use.SEARCH
    )
    reason_id: Mapped[UUID | None] = link(
        "retention_reason", "Risk reason", uses=_EDITED | Use.FILTER
    )
    owner_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Owner",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    next_on: Mapped[date | None] = day(
        "Next date", uses=_SHOWN | Use.CREATE | Use.FILTER | Use.SORT
    )
    promised_on: Mapped[date | None] = day("Promised for", uses=_SHOWN | Use.FILTER)
    promise_note: Mapped[str | None] = text("What was promised", 400, uses=Use.PAGE)
    arrangement_id: Mapped[UUID | None] = reference(
        "Payment arrangement",
        why="kept by collections, where it is loaded",
        of="collections.payment_arrangement",
        of_variant=True,
        uses=Use.PAGE,
    )
    status: Mapped[str] = choice(
        "Status", CaseStatus, default=CaseStatus.OPEN, uses=_SHOWN | Use.FILTER
    )
    closed_on: Mapped[date | None] = day("Closed on", uses=_SHOWN | Use.FILTER)
    closed_why: Mapped[str | None] = text("Why closed", 500, uses=_SHOWN)


class RetentionContact(Record):
    """A contact made with the customer, and what came of it."""

    __tablename__ = "customer_retention_contacts"
    __kind__ = kind(
        "retention_contact",
        "Contact made",
        read=READ,
        change=WORK,
        lifecycle=none("a note of what happened"),
        sees=THROUGH_PARENT,
        parent="case_id",
        title="contacted_on",
        plural="Contacts made",
        no_import="A contact is noted by who made it.",
        ends=kept("What was done about a customer who might leave."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    case_id: Mapped[UUID] = link(
        "retention_case", "Retention case", uses=_SHOWN | Use.CREATE | Use.FILTER
    )
    contacted_on: Mapped[date] = day("Contacted on", uses=_SHOWN | Use.CREATE)
    outcome_id: Mapped[UUID] = link(
        "retention_outcome", "Outcome", uses=_SHOWN | Use.CREATE | Use.FILTER
    )
    note: Mapped[str | None] = text("Note", 2000, uses=Use.PAGE | Use.CREATE)
    offered: Mapped[str | None] = text(
        "What was offered", 400, uses=_SHOWN | Use.CREATE
    )
    #: Set on the first contact noted on a case: what "contacted" counts.
    first_contact: Mapped[bool] = flag("First for the case", False, uses=Use.PAGE)
    by_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "By",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )


# ---------------------------------------------------------------- commands


def _words(key: str, default: str) -> T:
    return T(f"customers.retention.{key}", default)


_GONE: Final = _words("gone", "This record was not found")
_ALREADY: Final = _words("already", "This customer already has an open case")
_CLOSED: Final = _words("closed", "The case is closed")
_OWNED: Final = _words("owned", "Somebody else has this case")
_NOT_STAFF: Final = _words("not_staff", "Only a current member of staff")
_REFUSED: Final = (_GONE, _ALREADY, _CLOSED, _OWNED, _NOT_STAFF)


def _staff(ctx: ListContext) -> list[tuple[str, str]]:
    """Current staff who may work a case, by the kernel's one function for it.
    Until that is here nobody but the person asking is offered."""
    if util.find_spec("dotmac_kernel.role_rights") is None:
        return [(str(ctx.actor.id), "Me")]
    rights = importlib.import_module("dotmac_kernel.role_rights")
    found = ctx.db.execute(rights.current_staff(ctx.db, ctx.tenant_id, code=WORK))
    return sorted(((str(i), str(name)) for i, name in found), key=lambda x: x[1])


def _case(ctx: ListContext, record_id: UUID, *, running: bool) -> RetentionCase:
    row = ctx.db.scalar(
        select(RetentionCase)
        .where(RetentionCase.tenant_id == ctx.tenant_id, RetentionCase.id == record_id)
        .with_for_update()
    )
    if row is None or not ctx.can(_CUSTOMERS_READ):
        raise ActionRefused(_GONE)
    if running and row.status != CaseStatus.OPEN:
        raise ActionRefused(_CLOSED)
    return row


def open_case(
    ctx: ListContext,
    account_id: UUID,
    *,
    case_id: UUID | None = None,
    reason_id: UUID | None = None,
    concern: str = "",
    owner_id: UUID | None = None,
    next_on: date | None = None,
) -> UUID | None:
    """A new open case; ``None`` where the customer already has one. The account
    row is locked, so two people can't open two."""
    if not ctx.can(_CUSTOMERS_READ):
        raise ActionRefused(_GONE)
    if owner_id is not None and str(owner_id) not in dict(_staff(ctx)):
        raise ActionRefused(_NOT_STAFF)
    account = ctx.db.scalar(
        select(CustomerAccount)
        .where(
            CustomerAccount.tenant_id == ctx.tenant_id,
            CustomerAccount.id == account_id,
        )
        .with_for_update()
    )
    if account is None:
        raise ActionRefused(_GONE)
    held = ctx.db.scalar(
        select(RetentionCase.id).where(
            RetentionCase.tenant_id == ctx.tenant_id,
            RetentionCase.account_id == account_id,
            RetentionCase.status == CaseStatus.OPEN,
        )
    )
    if held is not None:
        return None
    row = RetentionCase(
        id=case_id or uuid4(),
        tenant_id=ctx.tenant_id,
        account_id=account_id,
        name=account.display_name,
        opened_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        reason_id=reason_id,
        concern=concern.strip() or None,
        owner_id=owner_id,
        next_on=next_on,
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def _id(value: object) -> UUID | None:
    return UUID(str(value)) if value else None


def _create_case(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    made = open_case(
        ctx,
        UUID(str(values["account_id"])),
        case_id=record_id,
        reason_id=_id(values.get("reason_id")),
        concern=str(values.get("concern") or ""),
        next_on=values.get("next_on") or None,
    )
    if made is None:
        raise ActionRefused(_ALREADY)
    return made


def _note(
    ctx: ListContext,
    case: RetentionCase,
    *,
    record_id: UUID,
    outcome_id: UUID,
    contacted_on: date | None,
    note: str,
    offered: str,
) -> UUID:
    # the case row is locked by the caller, so only one contact is the first
    held = ctx.db.scalar(
        select(RetentionContact.id)
        .where(
            RetentionContact.tenant_id == ctx.tenant_id,
            RetentionContact.case_id == case.id,
        )
        .limit(1)
    )
    row = RetentionContact(
        first_contact=held is None,
        id=record_id,
        tenant_id=ctx.tenant_id,
        case_id=case.id,
        contacted_on=contacted_on or company_day(ctx.db, ctx.tenant_id, ctx.now),
        outcome_id=outcome_id,
        note=note.strip() or None,
        offered=offered.strip() or None,
        by_id=ctx.actor.id,
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def _create_contact(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    case = _case(ctx, UUID(str(values["case_id"])), running=True)
    return _note(
        ctx,
        case,
        record_id=record_id,
        outcome_id=UUID(str(values["outcome_id"])),
        contacted_on=values.get("contacted_on") or None,
        note=str(values.get("note") or ""),
        offered=str(values.get("offered") or ""),
    )


def _note_contact(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    case = _case(ctx, record_id, running=True)
    _note(
        ctx,
        case,
        record_id=uuid4(),
        outcome_id=UUID(str(values["outcome"])),
        contacted_on=values.get("contacted") or None,
        note=str(values.get("remarks") or ""),
        offered=str(values.get("offer") or ""),
    )
    if values.get("follow_up"):
        case.next_on = values["follow_up"]
        ctx.db.flush()


def _take(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Only a case nobody else has; the change form moves one that is owned."""
    case = _case(ctx, record_id, running=True)
    if case.owner_id not in (None, ctx.actor.id):
        raise ActionRefused(_OWNED)
    case.owner_id = ctx.actor.id
    ctx.db.flush()


def ask(name: str, label: str, kind_: str = "text", **more: Any) -> ActionField:
    return ActionField(name, _words(f"ask.{name}", label), kind_, **more)


_TAKE: Final = record_action(
    "take",
    _words("take", "Take it"),
    WORK,
    _take,
    confirm=_words("take.confirm", "Take this case?"),
    refusals=_REFUSED,
)
_NOTE: Final = record_action(
    "note_contact",
    _words("note_contact", "Note a contact"),
    WORK,
    _note_contact,
    ask=(
        ask(
            "outcome",
            "Outcome",
            "record",
            record="customers.retention_outcome",
            required=True,
        ),
        ask("contacted", "Contacted on", "date", value_type="date"),
        ask("offer", "What was offered"),
        ask("remarks", "Note", "textarea"),
        ask("follow_up", "Next date", "date", value_type="date"),
    ),
    confirm=_words("note_contact.confirm", "Save this contact?"),
    refusals=_REFUSED,
)


# ---------------------------------------------------------------- steps


def _closed(locked: Locked, record: Any, value: Act, now: datetime) -> list[Any]:
    db = object_session(record)
    assert db is not None
    record.closed_on = company_day(db, record.tenant_id, now)
    record.closed_why = value.reason.strip()[:500]
    return []


def _reopened(locked: Locked, record: Any, value: Act, now: datetime) -> list[Any]:
    record.closed_on = None
    record.closed_why = None
    return []


def _linked(locked: Locked, record: Any, value: Act, now: datetime) -> list[Any]:
    db = object_session(record)
    assert db is not None
    # the person's right to it: every road takes only a value the choices
    # above offered them
    chosen = str(value.values.get("arrangement") or "")
    own = dict(_arrangements(db, record.tenant_id, record.account_id))
    if chosen not in own:
        raise ConflictError(
            "That is not an arrangement of this customer.", code="not_theirs"
        )
    record.arrangement_id = UUID(chosen)
    return []


def wire(module: Any) -> None:
    """What the definition cannot say: the day and reason a case closed on."""
    record_actions.actions_of(
        RetentionCase,
        module=module,
        steps={
            "link_arrangement": Step(rule=_linked),
            "keep": Step(rule=_closed),
            "lose": Step(rule=_closed),
            "reopen": Step(rule=_reopened),
        },
    )


def _by(column: str, record: str, label: str) -> FilterSpec:
    return FilterSpec(column, _words(f"filter.{column}", label), False, record=record)


#: What is true of the customer now, on the case's page: given by ``risk``.
_FACTS: list[Callable[..., list[Entry]]] = []


#: The rights of those facts: the case's page answers each of them.
_FACT_RIGHTS: list[Callable[[], set[str]]] = []


def bind_facts(
    section: Callable[..., list[Entry]], rights: Callable[[], set[str]]
) -> None:
    _FACTS[:] = [section]
    _FACT_RIGHTS[:] = [rights]


def _fact_rights() -> set[str]:
    return _FACT_RIGHTS[0]() if _FACT_RIGHTS else set()


def _facts(ctx: ListContext, record_id: str, *, limit: int, offset: int) -> list[Entry]:
    if not _FACTS:
        return []
    return _FACTS[0](ctx, record_id, limit=limit, offset=offset)


def _why_left(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    case = ctx.db.get(RetentionCase, UUID(str(record_id)))
    if case is None or case.tenant_id != ctx.tenant_id or not ctx.can(LEAVING_READ):
        return []
    rows = why_left(ctx.db, ctx.tenant_id, case.account_id, ctx.can)
    return [
        Entry(
            id=str(service),
            when=datetime.combine(day_, time(), company_zone(ctx.db, ctx.tenant_id))
            if day_
            else case.created_at,
            who="",
            text=reason,
        )
        for service, day_, reason in rows[offset : offset + limit]
    ]


def _assign(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    case = _case(ctx, record_id, running=True)
    person = str(values.get("person") or "")
    if person not in dict(_staff(ctx)):
        raise ActionRefused(_NOT_STAFF)
    case.owner_id = UUID(person)
    ctx.db.flush()


_ASSIGN: Final = record_action(
    "assign",
    _words("assign", "Give it to"),
    WORK,
    _assign,
    ask=(ask("person", "Who", "select", options=_staff, required=True),),
    bulk=True,
    confirm=_words("assign.confirm", "Give the chosen cases to this person?"),
    refusals=_REFUSED,
)


# ---------------------------------------------------------------- examples


def _never_had_a_row(db: Session, tenant_id: UUID, model: type) -> bool:
    # the table itself: a deleted row still counts as having had one
    table = cast(Any, model).__table__
    return not db.scalar(
        select(func.count()).select_from(table).where(table.c.tenant_id == tenant_id)
    )


def add_examples(db: Session, tenant_id: UUID, model: type) -> list[Any]:
    """The shipped examples for one list that never had a row: rows like any
    other, to rename or switch off. A list that was emptied stays empty."""
    if not _never_had_a_row(db, tenant_id, model):
        return []
    shipped = tomllib.loads(
        (
            Path(str(resources.files("dotmac_customers"))) / "retention_examples.toml"
        ).read_text()
    )
    key = "risk_reasons" if model is RetentionReason else "outcomes"
    made = [
        cast(Any, model)(tenant_id=tenant_id, name=name, active=True)
        for name in shipped[key]
    ]
    db.add_all(made)
    db.flush()
    return made


_HAS_ROWS: Final = _words("has_rows", "The list has had rows already")


def _examples_action(model: type) -> Any:
    def run(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
        made = add_examples(ctx.db, ctx.tenant_id, model)
        if not made:
            raise ActionRefused(_HAS_ROWS)
        return cast(UUID, made[0].id)

    return record_action(
        "add_examples",
        _words("add_examples", "Add the examples"),
        SETTINGS,
        run,
        on="list",
        when=lambda ctx: _never_had_a_row(ctx.db, ctx.tenant_id, model),
        confirm=_words("add_examples.confirm", "Add the example rows to this list?"),
        refusals=(_HAS_ROWS,),
    )


_CONTACTS: Final = resource(
    cast(Any, RetentionContact),
    asks_rights=rights_where_installed("customers.read"),
    create=_create_contact,
    changes=False,
    refusals=_REFUSED,
    filter_words=(_by("case_id", "retention_case", "Case"),),
)

RESOURCES: Final = (
    resource(
        cast(Any, RetentionReason),
        actions=(_examples_action(RetentionReason),),
        refusals=(_HAS_ROWS,),
    ),
    resource(
        cast(Any, RetentionOutcome),
        actions=(_examples_action(RetentionOutcome),),
        refusals=(_HAS_ROWS,),
    ),
    resource(
        cast(Any, RetentionCase),
        create=_create_case,
        refusals=_REFUSED,
        asks_rights=_fact_rights,
        actions=(_TAKE, _ASSIGN, _NOTE),
        sections=(
            EntriesSection(
                "risk_facts", _words("facts", "True now"), _facts, read=READ
            ),
            EntriesSection(
                "why_left",
                _words("why_left", "Why they left"),
                _why_left,
                read=LEAVING_READ,
            ),
        ),
        filter_words=(_by("account_id", "customer", "Customer"),),
    ),
    _CONTACTS,
)

REPORTS: Final = (
    ReportDefinition(
        "customers.retention_results",
        "Retention cases by result",
        ReportShape(
            "customers.retention_case",
            group_by=("status", "reason_id"),
            by_date="opened_on",
        ),
    ),
    ReportDefinition(
        "customers.by_status",
        "Customers by status and category",
        ReportShape("customers.account", group_by=("status", "category")),
    ),
    ReportDefinition(
        "customers.left",
        "Customers who left, by category and closing date",
        ReportShape("customers.account", group_by=("category",), by_date="closed_on"),
    ),
)


# what a merge and a retiring do with each column that may name a person
says(
    RetentionCase.owner_id,
    moves("retention case they own", "status = 'open'", in_merge="status = 'open'"),
)
says(RetentionContact.by_id, ignored("history, kept in the name it was made in"))
