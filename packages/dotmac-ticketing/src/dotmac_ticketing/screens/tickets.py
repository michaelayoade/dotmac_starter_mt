"""The Ticket page, list and forms, of the definition (`screens.definitions`).

What the table does not hold is answered a page at a time: who holds the ticket,
its due date (the response clock), its customer (the subject port) and its tags.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import hold_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import (
    among,
    computed,
    desc,
    field,
    one_of,
)
from dotmac_kernel.datasets import ColumnType, Use, Viewer
from dotmac_kernel.display import load_display
from dotmac_kernel.display import said as said_value
from dotmac_kernel.doctype_resource import OwnDetail, resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FigureSpec,
    FilterSpec,
    ListContext,
    TabSpec,
)
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.suggestions import SuggestedOptions, suggested
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import Select
from sqlalchemy.orm import Session

from dotmac_ticketing import AssignableQuery, people_names, ticketing_ports
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketCategory,
    TicketComplaintClass,
    TicketLinkRow,
    TicketReason,
    TicketSettingsRow,
)
from dotmac_ticketing.ports import due_dates, paused_dates
from dotmac_ticketing.screens import commands, records, setup
from dotmac_ticketing.screens.definitions import RUNNING
from dotmac_ticketing.screens.points import OUTAGE_LINK, OUTAGE_POINT
from dotmac_ticketing.screens.ports import screen_ports, working_hours
from dotmac_ticketing.service import tickets_by_id

READ = "ticketing.read"
WORK = "ticketing.work"
ADMINISTER = "ticketing.administer"
#: Filling what a regulator's return asks.
REGULATOR = "ticketing.regulator"
DELETE = "records.bin.delete"
CUSTOMERS = "customers.read"
#: The list, and the data it shows.
CODE = "ticketing.ticket"


def _assignees(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    held = {
        t.id: t.assigned_to_id
        for t in tickets_by_id(db, scope=scope, ids=ids).values()
        if t.assigned_to_id
    }
    names = people_names(db, scope, list(held.values()))
    return {ticket: names.get(person, "") for ticket, person in held.items()}


def _paused(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, datetime]:
    return paused_dates(db, scope, ids)


def _due(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, Any]:
    return due_dates(db, scope, ids)


def _age(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, int]:
    """Whole hours from opening to resolving, or to now."""
    now = datetime.now(UTC)
    return {
        t.id: int(
            ((_aware(t.resolved_at) or now) - _aware(t.created_at)).total_seconds()
        )
        // 3600
        for t in tickets_by_id(db, scope=scope, ids=ids).values()
    }


def _late(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, bool]:
    """Whether the due time had passed before it was resolved. Only tickets
    that have a due time are answered."""
    now = datetime.now(UTC)
    found = tickets_by_id(db, scope=scope, ids=ids)
    return {
        ticket: (_aware(found[ticket].resolved_at) or now) > _aware(due)
        for ticket, due in due_dates(db, scope, ids).items()
        if ticket in found
    }


def _answered_in(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, Decimal]:
    """Hours, by the deadlines' calendar, from opening to the first reply staff
    wrote where the requester can read it."""
    found = tickets_by_id(db, scope=scope, ids=ids)
    rows = db.execute(
        sa.select(
            TenantTicketComment.ticket_id,
            sa.func.min(TenantTicketComment.created_at),
        )
        .where(
            TenantTicketComment.tenant_id == scope.tenant_id,
            TenantTicketComment.ticket_id.in_(ids),
            TenantTicketComment.is_internal.is_(False),
            TenantTicketComment.author_kind == "staff",
        )
        .group_by(TenantTicketComment.ticket_id)
    )
    return {
        ticket: _hours(db, scope, found[ticket].created_at, at)
        for ticket, at in rows
        if ticket in found
    }


def _solved_in(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, Decimal]:
    return {
        t.id: _hours(db, scope, t.created_at, t.resolved_at)
        for t in tickets_by_id(db, scope=scope, ids=ids).values()
        if t.resolved_at is not None
    }


def _hours(
    db: Session, scope: TenantScope, since: datetime, until: datetime
) -> Decimal:
    return Decimal(str(round(working_hours(db, scope.tenant_id, since, until), 2)))


def _aware(value: datetime | None) -> Any:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _tag_words(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    found = tickets_by_id(db, scope=scope, ids=ids)
    return {t.id: ", ".join(t.tags or ()) for t in found.values()}


def _outage_here(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """What the modules that keep outages say of each ticket's customer now."""
    if viewer.audience != STAFF:
        return {}
    try:
        keepers: Any = active_contributions(OUTAGE_POINT)
    except ContributionError:
        return {}
    of = {
        t.id: t.customer_id
        for t in tickets_by_id(db, scope=scope, ids=ids).values()
        if t.customer_id
    }
    if not of or not keepers:
        return {}
    said: dict[UUID, list[str]] = {}
    for one in keepers:
        found = one.target.for_staff(
            db, scope.tenant_id, set(of.values()), viewer.holds
        )
        for customer, words in found.items():
            said.setdefault(customer, []).append(words)
    return {t: "; ".join(said[c]) for t, c in of.items() if c in said}


def _outage_figures(ctx: ListContext, accounts: Any) -> OwnDetail:
    """Above a customer's tickets, before they report: the faults already known
    on their services, in the words meant for them."""
    try:
        keepers: Any = active_contributions(OUTAGE_POINT)
    except ContributionError:
        return OwnDetail()
    ids = set(ctx.db.scalars(accounts))
    shown = load_display(ctx.db, ctx.tenant_id)
    return OwnDetail(
        figures=tuple(
            (f"Known outage since {said_value(since, shown)}", words)
            for one in keepers
            for since, words in one.target.for_customer(ctx.db, ctx.tenant_id, ids)
        )
    )


def _of_customer(scope: TenantScope, value: str) -> Select[Any]:
    return screen_ports().subjects.ticket_ids(scope, UUID(value))


def _of_outage(scope: TenantScope, value: str) -> Select[Any]:
    """The tickets that carry this outage."""
    return sa.select(TicketLinkRow.ticket_id).where(
        TicketLinkRow.tenant_id == scope.tenant_id,
        TicketLinkRow.kind == OUTAGE_LINK,
        TicketLinkRow.ref_id == UUID(value),
    )


def _holders(ctx: ListContext) -> list[tuple[str, str]]:
    found = ticketing_ports().people.assignable(
        ctx.db, TenantScope(ctx.tenant_id), AssignableQuery(limit=50)
    )
    return [("me", "Me"), *((str(p.party_id), p.display_name) for p in found)]


_WORDS = tuple(commands.REFUSED.values())
_PERSON = ActionField(
    "person",
    T("ticketing.ticket.assign.person", "Assign to"),
    "select",
    True,
    commands.people,
)
_BODY = ActionField(
    "body",
    T("ticketing.ticket.message", "Message"),
    "textarea",
    required=True,
    max_length=20000,
)
_TELL = ActionField(
    "tell",
    T("ticketing.ticket.tell", "Tell"),
    "select",
    False,
    commands.people,
)
#: A file added on the page, sent with this answer.
_WITH_FILE = ActionField(
    "with_file",
    T("ticketing.ticket.with_file", "With a file"),
    "select",
    False,
    SuggestedOptions(suggested("With a file", of=commands.waiting_files)),
)
_OTHER = ActionField(
    "other",
    T("ticketing.ticket.other", "Other ticket"),
    "record",
    record="ticket",
)
_RELATION = ActionField(
    "relation",
    T("ticketing.ticket.relation", "Link as"),
    "select",
    True,
    (
        ("related", T("ticketing.ticket.relation.related", "Related")),
        ("duplicate", T("ticketing.ticket.relation.duplicate", "Duplicate")),
    ),
)
_TAGS = ActionField(
    "tag_words",
    T("ticketing.ticket.tag_words", "Tags (separated by commas)"),
    "text",
    max_length=500,
)

_NOTHING_WAITS = T(
    "ticketing.refused.have_it", "No reminder is waiting to be stopped here."
)


def _have_it(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not hold_road.take(
        ctx.db, ctx.tenant_id, "ticket", str(record_id), ctx.actor.id, ctx.now
    ):
        raise ActionRefused(_NOTHING_WAITS)


def _reminder_waits(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, bool]:
    refs = [str(one) for one in ids]
    found = hold_road.waiting(db, scope.tenant_id, "ticket", refs)
    return {one: True for one in ids if str(one) in found}


def _waits(row: Mapping[str, Any]) -> bool:
    return str(row.get("reminder_waits")).lower() in ("true", "yes")


_ACTIONS = (
    action(
        "have_it",
        T("ticketing.ticket.have_it", "I have it"),
        WORK,
        _have_it,
        confirm=T(
            "ticketing.ticket.have_it.effect", "It is recorded that you have it."
        ),
        more=True,
        applies_to=_waits,
        refusals=(_NOTHING_WAITS,),
    ),
    action(
        "take",
        T("ticketing.ticket.take", "Take"),
        WORK,
        commands.take,
        confirm=T("ticketing.ticket.take.effect", "The ticket is assigned to you."),
        bulk=True,
        more=True,
        refusals=_WORDS,
    ),
    action(
        "to_team",
        T("ticketing.ticket.to_team", "Give to a team"),
        ADMINISTER,
        commands.give_to_team,
        ask=(
            ActionField(
                "team",
                T("ticketing.ticket.to_team.team", "Team"),
                "select",
                True,
                commands.teams,
            ),
        ),
        confirm=T("ticketing.ticket.to_team.effect", "The team has the ticket."),
        when=lambda ctx: bool(commands.teams(ctx)),
        refusals=_WORDS,
    ),
    action(
        "assign",
        T("ticketing.ticket.assign", "Assign"),
        ADMINISTER,
        commands.assign,
        ask=(_PERSON,),
        confirm=T("ticketing.ticket.assign.effect", "The ticket is handed over."),
        bulk=True,
        refusals=_WORDS,
    ),
    action(
        "comment",
        T("ticketing.ticket.comment", "Reply"),
        WORK,
        commands.comment(False),
        ask=(_BODY, _TELL, _WITH_FILE),
        refusals=_WORDS,
    ),
    action(
        "note",
        T("ticketing.ticket.note", "Internal note"),
        WORK,
        commands.comment(True),
        ask=(_BODY, _TELL, _WITH_FILE),
        refusals=_WORDS,
    ),
    action(
        "tags",
        T("ticketing.ticket.tags", "Tags"),
        WORK,
        commands.tags,
        ask=(_TAGS,),
        confirm=T("ticketing.ticket.tags.effect", "The tags are replaced."),
        bulk=True,
        more=True,
        refusals=_WORDS,
    ),
    action(
        "complaint_class",
        T("ticketing.ticket.complaint_class", "Set complaint class"),
        WORK,
        commands.set_complaint_class,
        ask=(
            ActionField(
                "complaint",
                T("ticketing.ticket.complaint_class.which", "Complaint class"),
                "record",
                True,
                record="ticketing.ticket_complaint_class",
            ),
        ),
        confirm=T("ticketing.ticket.complaint_class.effect", "The class is replaced."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "return_facts",
        T("ticketing.ticket.return_facts", "Regulator return"),
        REGULATOR,
        commands.set_return_facts,
        ask=(
            *(
                ActionField(
                    f"new_{name}",
                    T(f"ticketing.ticket.return_facts.{name}", label),
                    "select",
                    False,
                    commands.return_choices(setting),
                )
                for (name, setting), label in zip(
                    commands.RETURN_LISTS,
                    ("Level", "Language", "Reported device"),
                    strict=True,
                )
            ),
            *(
                ActionField(
                    f"new_{name}",
                    T(f"ticketing.ticket.return_facts.{name}", label),
                    kind,
                    False,
                    max_length=length,
                )
                for name, label, kind, length in (
                    ("regulator_reference", "Regulator's reference", "text", 120),
                    ("regulator_code", "Regulator's code", "text", 60),
                    ("return_remark", "Remark for the return", "textarea", 2000),
                )
            ),
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "relate",
        T("ticketing.ticket.relate", "Link a ticket"),
        WORK,
        commands.relate(False),
        ask=(_OTHER, _RELATION),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "unrelate",
        T("ticketing.ticket.unrelate", "Remove a ticket link"),
        WORK,
        commands.relate(True),
        ask=(_OTHER, _RELATION),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "link_customer",
        T("ticketing.ticket.link_customer", "Link a customer"),
        WORK,
        commands.link_customer,
        ask=(
            ActionField(
                "customer",
                T("ticketing.ticket.customer", "Customer"),
                "record",
                True,
                record="customer",
            ),
            ActionField(
                "why",
                T("ticketing.ticket.link_customer.why", "Reason"),
                "textarea",
                True,
                max_length=500,
            ),
        ),
        now=commands.suggested_customer,
        confirm=T(
            "ticketing.ticket.link_customer.effect",
            "That customer sees this ticket. An earlier customer no longer does, "
            "and what was said so far becomes internal.",
        ),
        refusals=_WORDS,
        more=True,
    ),
    action(
        "ask_confirmation",
        T("ticketing.ticket.ask_confirmation", "Ask to confirm"),
        WORK,
        commands.ask_confirmation,
        confirm=T(
            "ticketing.ticket.ask_confirmation.effect",
            "The requester gets a link to accept or refuse the fix.",
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "withdraw_confirmation",
        T("ticketing.ticket.withdraw_confirmation", "Stop asking to confirm"),
        WORK,
        commands.withdraw_confirmation,
        confirm=T(
            "ticketing.ticket.withdraw_confirmation.effect",
            "The link sent to the requester stops working.",
        ),
        more=True,
        refusals=_WORDS,
    ),
    *(
        action(
            code,
            label,
            WORK,
            commands.person(remove),
            ask=(
                ActionField(
                    "role",
                    T("ticketing.ticket.person.role", "Role"),
                    "select",
                    True,
                    commands.roles,
                ),
                ActionField(
                    "who",
                    T("ticketing.ticket.person.who", "Person"),
                    "select",
                    True,
                    commands.people,
                ),
            ),
            when=lambda ctx: bool(commands.roles(ctx)),
            more=True,
            refusals=_WORDS,
        )
        for code, label, remove in (
            ("add_person", T("ticketing.ticket.person.add", "Add a person"), False),
            (
                "remove_person",
                T("ticketing.ticket.person.remove", "Take a person off"),
                True,
            ),
        )
    ),
    *(
        action(
            code,
            label,
            WORK,
            commands.about(remove),
            ask=(
                ActionField(
                    "link_kind",
                    T("ticketing.ticket.about.kind", "Kind"),
                    "select",
                    True,
                    commands.link_kinds,
                ),
                ActionField(
                    "value",
                    T("ticketing.ticket.about.value", "Value"),
                    "text",
                    True,
                    max_length=200,
                ),
            ),
            when=lambda ctx: bool(commands.link_kinds(ctx)),
            more=True,
            refusals=_WORDS,
        )
        for code, label, remove in (
            (
                "add_about",
                T("ticketing.ticket.about.add", "Add what it is about"),
                False,
            ),
            (
                "remove_about",
                T("ticketing.ticket.about.remove", "Remove what it is about"),
                True,
            ),
        )
    ),
    action(
        "delete",
        T("ticketing.ticket.delete", "Delete"),
        DELETE,
        commands.delete,
        tone="negative",
        confirm=T(
            "ticketing.ticket.delete.effect",
            "Goes to the bin. Removal deletes it with its comments, history and files.",
        ),
        counted=T(
            "ticketing.ticket.delete.counted",
            "Goes to the bin. Removal deletes it with {comments} comments, "
            "{files} files and {history} history lines.",
        ),
        counts=commands.delete_counts,
        more=True,
        refusals=_WORDS,
    ),
)

_SECTIONS = (
    EntriesSection(
        "conversation",
        T("ticketing.ticket.conversation", "Conversation"),
        records.conversation_entries,
        read=READ,
        add=("comment", "note"),
        position=10,
    ),
    EntriesSection(
        "files",
        T("ticketing.ticket.files", "Files"),
        records.file_entries,
        read=READ,
        position=12,
    ),
    EntriesSection(
        "links",
        T("ticketing.ticket.links", "Linked tickets"),
        records.linked_entries,
        read=READ,
        position=14,
    ),
    EntriesSection(
        "alike",
        T("ticketing.ticket.alike", "Possibly the same"),
        records.alike_entries,
        read=READ,
        position=15,
    ),
    EntriesSection(
        "history",
        T("ticketing.ticket.history", "History"),
        records.history_entries,
        read=READ,
        position=20,
    ),
    EntriesSection(
        "chosen_by_rules",
        T("ticketing.ticket.chosen_by_rules", "Chosen by rules"),
        records.chosen_entries,
        read=READ,
        position=22,
        needs_module="workforce",
    ),
)

#: Comments as data, with no page: internal notes only with their own right.
_OWN_WORDS = (commands.NOT_YOURS, *_WORDS)

COMMENTS = resource(
    TenantTicketComment,
    changes=False,
    actions=(
        action(
            "edit_own",
            T("ticketing.comment.edit", "Change the text"),
            "ticketing.work",
            commands.edit_own_comment,
            ask=(
                ActionField(
                    "new_text",
                    T("ticketing.comment.edit.text", "Text"),
                    "textarea",
                    required=True,
                    max_length=20000,
                ),
            ),
            confirm=T(
                "ticketing.comment.edit.effect", "The old text stays in history."
            ),
            refusals=_OWN_WORDS,
        ),
        action(
            "remove_own",
            T("ticketing.comment.remove", "Take it back"),
            "ticketing.work",
            commands.remove_own_comment,
            confirm=T(
                "ticketing.comment.remove.effect",
                "It is no longer shown. The text stays in history.",
            ),
            refusals=_OWN_WORDS,
        ),
    ),
    sees_all="ticketing.read_internal",
    own=lambda viewer: TenantTicketComment.is_internal.is_(False),
)

CATEGORIES = resource(
    TicketCategory,
    create=setup.create_category,
    change=setup.change_category,
    refusals=(setup.REFUSED,),
    sections=(
        EntriesSection(
            "hours",
            T("ticketing.category.hours", "Deadline hours"),
            setup.hours_entries,
            read=READ,
            add="set_hours",
            position=10,
        ),
    ),
    actions=(
        action(
            "set_hours",
            T("ticketing.category.set_hours", "Set hours"),
            ADMINISTER,
            setup.set_hours,
            ask=(
                ActionField(
                    "from_day",
                    T("ticketing.category.set_hours.from", "From day"),
                    "date",
                    True,
                ),
                ActionField(
                    "priority",
                    T(
                        "ticketing.category.set_hours.priority",
                        "For one priority (leave empty for all)",
                    ),
                    "select",
                    False,
                    lambda ctx: [
                        (p, p.capitalize()) for p in ("low", "medium", "high", "urgent")
                    ],
                ),
                ActionField(
                    "response_hours",
                    T(
                        "ticketing.category.set_hours.response",
                        "First answer hours (0 for none; empty for a priority: "
                        "as the category)",
                    ),
                    "number",
                    value_type="integer",
                ),
                ActionField(
                    "resolution_hours",
                    T(
                        "ticketing.category.set_hours.resolution",
                        "Solution hours (0 for none; empty for a priority: "
                        "as the category)",
                    ),
                    "number",
                    value_type="integer",
                ),
            ),
            refusals=(setup.REFUSED,),
        ),
        action(
            "needs",
            T("ticketing.category.needs", "Require a link"),
            ADMINISTER,
            setup.require(clear=False),
            ask=(
                ActionField(
                    "link_kind",
                    T("ticketing.category.needs.kind", "Kind"),
                    "select",
                    True,
                    commands.link_kinds,
                ),
            ),
            when=lambda ctx: bool(commands.link_kinds(ctx)),
            refusals=(setup.REFUSED,),
        ),
        action(
            "needs_nothing",
            T("ticketing.category.needs_nothing", "Require no link"),
            ADMINISTER,
            setup.require(clear=True),
            confirm=T(
                "ticketing.category.needs_nothing.effect",
                "Tickets of this category no longer need a link.",
            ),
            when=lambda ctx: bool(commands.link_kinds(ctx)),
            refusals=(setup.REFUSED,),
        ),
    ),
)
# the company's own list: made, changed and loaded from a file like any record
COMPLAINT_CLASSES = resource(TicketComplaintClass)
SETTINGS = resource(
    TicketSettingsRow,
    create=setup.create_settings,
    change=setup.change_settings,
    refusals=(setup.REFUSED,),
)
REASONS = resource(
    TicketReason,
    create=setup.create_reason,
    change=setup.change_reason,
    refusals=(setup.REFUSED,),
    ask=(
        ActionField(
            "fits",
            T("ticketing.reason.fits", "Given when moving to"),
            "select",
            False,
            tuple(
                (status.value, T(f"ticketing.status.{status.value}", status.value))
                for status in Status
            ),
        ),
    ),
)


def _from_nobody_known(scope: TenantScope, value: str) -> Any:
    """Tickets made from a message that still have no customer."""
    if value != "unknown":
        raise ValueError(value)
    return sa.select(TenantTicket.id).where(
        TenantTicket.tenant_id == scope.tenant_id,
        TenantTicket.customer_id.is_(None),
        TenantTicket.id.in_(
            sa.select(TicketLinkRow.ticket_id).where(
                TicketLinkRow.tenant_id == scope.tenant_id,
                TicketLinkRow.kind == "conversation",
            )
        ),
    )


TICKETS = resource(
    TenantTicket,
    create=commands.create,
    change=commands.change,
    sent_by=commands.customer_opens,
    sends_when=commands.portal_reports,
    outside_figures={CUSTOMER: _outage_figures},
    own_when={"category_id": commands.category_asked},
    ask=(
        ActionField(
            "customer",
            T("ticketing.ticket.customer", "Customer"),
            "record",
            record="customer",
        ),
        _TAGS,
    ),
    refusals=_WORDS,
    actions=_ACTIONS,
    sections=_SECTIONS,
    subtitle="number",
    badges=("status", "priority"),
    search=records.find_tickets,
    order=(desc("created_at"),),
    extra_fields=(
        field(
            "unanswered_since",
            TenantTicket.unanswered_since,
            "Unanswered since",
            uses=Use.LIST | Use.PAGE,
            label_id="tickets.unanswered_since",
        ),
        field(
            "assigned_to_id",
            TenantTicket.assigned_to_id,
            "Assigned to",
            uses=Use.FILTER,
            label_id="tickets.assigned_to_id",
        ),
    ),
    computed=(
        computed("assignee", "Assigned to", _assignees),
        computed("due", "Due", _due, type=ColumnType.DATETIME),
        computed("tags", "Tags", _tag_words),
        computed("age_hours", "Age (hours)", _age, type=ColumnType.INTEGER),
        computed("late", "Past due", _late, type=ColumnType.BOOLEAN),
        computed("paused_since", "Paused since", _paused, type=ColumnType.DATETIME),
        computed("outage_here", "Outage here", _outage_here),
        computed(
            "reminder_waits",
            "Reminder waiting",
            _reminder_waits,
            type=ColumnType.BOOLEAN,
        ),
        computed(
            "first_answer_hours",
            "Hours to first answer",
            _answered_in,
            type=ColumnType.DECIMAL,
        ),
        computed("solved_hours", "Hours to solve", _solved_in, type=ColumnType.DECIMAL),
    ),
    saved_filters=(
        one_of("running", open=TenantTicket.status.in_(RUNNING)),
        one_of("holder", nobody=TenantTicket.assigned_to_id.is_(None)),
        among("customer", _of_customer, permission=CUSTOMERS),
        among("outage", _of_outage),
        # made from a message before anybody was known: "Link a customer" on each
        among("sender", _from_nobody_known),
    ),
    filter_words=(
        FilterSpec(
            "assigned_to_id",
            T("ticketing.ticket.filter.assigned", "Assigned to"),
            options=_holders,
        ),
        FilterSpec(
            "running",
            T("ticketing.ticket.filter.running", "Still running"),
            options=(("open", T("ticketing.ticket.filter.running.open", "Open")),),
        ),
        FilterSpec(
            "holder",
            T("ticketing.ticket.filter.holder", "Holder"),
            options=(
                ("nobody", T("ticketing.ticket.filter.holder.nobody", "Unassigned")),
            ),
        ),
        FilterSpec(
            "customer",
            T("ticketing.ticket.filter.customer", "Customer"),
            common=False,
            permission=CUSTOMERS,
            record="customer",
        ),
        FilterSpec(
            "outage",
            T("ticketing.ticket.filter.outage", "Outage"),
            common=False,
            record="incident",
        ),
        FilterSpec(
            "sender",
            T("ticketing.ticket.filter.sender", "Sender"),
            common=False,
            options=(
                (
                    "unknown",
                    T(
                        "ticketing.ticket.filter.sender.unknown",
                        "From a message, no customer",
                    ),
                ),
            ),
        ),
    ),
    tabs=(
        TabSpec("all", T("ticketing.ticket.tab.all", "All")),
        TabSpec("open", T("ticketing.ticket.tab.open", "Open"), {"running": "open"}),
        TabSpec(
            "mine",
            T("ticketing.ticket.tab.mine", "Mine"),
            {"assigned_to_id": "me", "running": "open"},
        ),
        TabSpec(
            "unassigned",
            T("ticketing.ticket.tab.unassigned", "Unassigned"),
            {"holder": "nobody", "running": "open"},
        ),
        TabSpec(
            "closed", T("ticketing.ticket.tab.closed", "Closed"), {"status": "closed"}
        ),
        TabSpec(
            "no_customer",
            T("ticketing.ticket.tab.no_customer", "No customer"),
            {"sender": "unknown"},
        ),
    ),
)

FIGURES = (
    FigureSpec(
        "tickets_unassigned",
        T("ticketing.figure.unassigned", "Unassigned tickets"),
        CODE,
        READ,
        "attention",
        {"running": "open", "holder": "nobody"},
        position=20,
    ),
    FigureSpec(
        "tickets_mine",
        T("ticketing.figure.mine", "My open tickets"),
        CODE,
        READ,
        "work",
        {"running": "open", "assigned_to_id": "me"},
        position=10,
    ),
    FigureSpec(
        "tickets_open",
        T("ticketing.figure.open", "Open tickets"),
        CODE,
        READ,
        "performance",
        {"running": "open"},
        position=10,
    ),
)

__all__ = [
    "CATEGORIES",
    "CODE",
    "COMPLAINT_CLASSES",
    "FIGURES",
    "REASONS",
    "SETTINGS",
    "TICKETS",
]
