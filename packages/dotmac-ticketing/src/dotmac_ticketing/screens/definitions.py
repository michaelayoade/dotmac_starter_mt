"""The ticket and its category, said as records beside their existing tables.

The list, the page and the forms come of this (`screens.tickets`). Every write is
ticketing's own command (`screens.commands`), and the status changes only by the
actions here. A customer is shown
the summary of their own tickets and a reseller that of their own customers'
tickets, both by the ticket's customer; the description is left out because it
can be internal. The accounts each may see are the application's
(`datasets.install_accounts`). An installer is shown nothing until a visit links
one to a ticket (projects).
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    BIN,
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    action,
    choice,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    none,
    reference,
    shown_to,
    steps,
    whole,
)
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER

from dotmac_ticketing.actions import next_statuses
from dotmac_ticketing.contracts import Channel
from dotmac_ticketing.lifecycle import (
    RUNNING,
    TERMINAL_CLASSES,
    LifecycleClass,
    Priority,
    Status,
)
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketCategory,
    TicketCategoryHours,
    TicketComplaintClass,
    TicketReason,
    TicketSettingsRow,
)

#: After closing, nothing changes until the ticket is reopened.
NOT_CLOSED = tuple(s.value for s in Status if s.lifecycle_class not in TERMINAL_CLASSES)
#: The working fields. The customer and the channel it came by are not among
#: them: a plain change never moves a ticket to another origin.
WORKING = (
    "title",
    "description",
    "priority",
    "category_id",
    "assigned_team_id",
    "assigned_to_id",
    "due_at",
    "tags",
    "service_id",
    "device_id",
    "invoice_id",
    "visit_id",
)

#: The records a ticket may name: column, label and kind. Offered only where the
#: module that keeps the kind is on.
ABOUT = {
    "service_id": ("Service", "services.service"),
    "device_id": ("Device", "network_inventory.network_device"),
    "invoice_id": ("Invoice", "billing.billing_invoice"),
    "visit_id": ("Visit", "work_orders.visit"),
}


#: Those offered only of the ticket's customer. A device and a visit say no
#: customer of their own.
OF_THE_CUSTOMER = ("service_id", "invoice_id")


def _about(name: str):
    label, of = ABOUT[name]
    return reference(
        label,
        why="a record of another module that may be off",
        of=of,
        uses=_LISTED | Use.CREATE | Use.CHANGE,
        shares="customer_id" if name in OF_THE_CUSTOMER else "",
        # invoices only: no credit note, receipt or other paper
        only={"document_kind": "invoice"} if name == "invoice_id" else None,
        # billing declares the invoice as a record only with its customer pages
        of_variant=name == "invoice_id",
    )


#: What a customer, or their reseller, sees of a ticket.
SUMMARY = ("number", "title", "status", "priority", "resolved_at", "closed_at")

_LISTED = Use.LIST | Use.FILE

#: Action code to the status it moves to, its label and its right.
MOVES = {
    "resolve": (Status.RESOLVED, "Resolve", "ticketing.work"),
    "reopen": (Status.OPEN, "Mark open", "ticketing.work"),
    "pend": (Status.PENDING, "Mark pending", "ticketing.work"),
    "await_customer": (
        Status.WAITING_ON_CUSTOMER,
        "Wait for the customer",
        "ticketing.work",
    ),
    "hold": (Status.ON_HOLD, "Put on hold", "ticketing.work"),
    "close": (Status.CLOSED, "Close ticket", "ticketing.work"),
    "cancel": (Status.CANCELLED, "Cancel ticket", "ticketing.administer"),
}
#: The moves that take a reason code (some settings require one).
_WITH_REASON = (LifecycleClass.WAITING, LifecycleClass.CANCELLED)


def _step(code: str):
    target, label, right = MOVES[code]
    why = ("status_reason",) if target.lifecycle_class in _WITH_REASON else ()
    made = action(
        code,
        label,
        right=right,
        from_states=tuple(s.value for s in Status if target in next_statuses(s.value)),
        to=target.value,
        sets=why,
        undone_by="resolve" if code == "reopen" else "reopen",
        optional=why,  # no reason is always valid (`vocabulary.validate_reason`)
        # the requester's answer, or the wait running out, moves these too
        # a visit sent back as not good opens its ticket again
        follows={
            "close": ("confirmation",),
            "reopen": ("confirmation", "visit_sent_back"),
        }.get(code, ()),
        no_reason="The answer is already on the ticket." if code == "close" else "",
    )
    # closing and cancelling give the request up
    return lets_go(made) if code in ("close", "cancel") else made


_MERGE = action(
    "merge",
    "Merge into",
    right="ticketing.administer",
    from_states=tuple(
        s.value
        for s in Status
        if s not in (Status.RESOLVED, Status.CANCELLED, Status.MERGED)
    ),
    to=Status.MERGED.value,
    ask={"into": link("ticket", "Ticket to keep")},
    warns="Comments, files, people and links move over, and this ticket closes.",
    undone_by="can't be undone, because messages, files and people have moved to "
    "the other ticket; a new ticket is opened for what did not belong",
)


#: The requester's answer on a repair they were asked about, given on the portal,
#: or written down by staff. Only while the question waits.
ANSWERS = (
    action(
        "fix_confirmed",
        "It is solved",
        right="ticketing.work",
        from_states=(Status.RESOLVED.value,),
        to=Status.CLOSED.value,
        warns="The ticket closes.",
        undone_by="reopen",
    ),
    action(
        "fix_disputed",
        "It isn't solved",
        right="ticketing.work",
        from_states=(Status.RESOLVED.value,),
        to=Status.OPEN.value,
        ask={"note": text_field("What is still wrong", 2000)},
        optional=("note",),
        warns="The ticket opens again.",
        undone_by="resolve",
    ),
)

_table = TenantTicket.__table__
assert isinstance(_table, sa.Table)
# The key `tk_0018` made. By name, so ticketing imports nothing of customers.
_table.append_constraint(
    sa.ForeignKeyConstraint(
        ["tenant_id", "customer_id"],
        [
            "mod_customers.customer_accounts.tenant_id",
            "mod_customers.customer_accounts.id",
        ],
        name="fk_tickets_customer",
    )
)

existing(
    TenantTicket,
    kind(
        "ticket",
        "Ticket",
        read="ticketing.read",
        change="ticketing.work",
        lifecycle=steps(
            "status",
            start=Status.NEW.value,
            actions=(*(_step(code) for code in MOVES), _MERGE, *ANSWERS),
            # an imported ticket arrives in the status it had
            may_start=tuple(
                s.value for s in Status if s not in (Status.NEW, Status.MERGED)
            ),
            running=RUNNING,
            open={name: NOT_CLOSED for name in WORKING},
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        plural="Tickets",
        # staff add files here and send them with an answer (`screens.files`)
        files=NOT_CLOSED,
        shown=(
            shown_to(
                CUSTOMER,
                account="customer_id",
                # a company's contacts given "Requests" open and follow them too
                needs="requests",
                actions=("fix_confirmed", "fix_disputed"),
                acting={
                    "create": "requests",
                    "fix_confirmed": "requests",
                    "fix_disputed": "requests",
                },
                fields=(*SUMMARY, "customer_text", "category_id", *OF_THE_CUSTOMER),
                creates=(
                    "title",
                    "customer_text",
                    "priority",
                    "category_id",
                    *OF_THE_CUSTOMER,
                ),
                follows={
                    "create": "Customers report faults in their portal",
                    "fix_confirmed": "Ask the requester to confirm",
                    "fix_disputed": "Ask the requester to confirm",
                },
                area="help",
                waits_for=("fix_confirmed",),
            ),
            shown_to(RESELLER, account="customer_id", fields=SUMMARY),
        ),
        never_from_file="Opening a ticket tells people and starts its deadlines.",
        ends=BIN,
    ),
    # every write is ticketing's own command (`screens.tickets`)
    forms=True,
    number=text_field("Number", 50, fixed=True, uses=_LISTED | Use.SEARCH),
    title=text_field(
        "Subject", 255, uses=_LISTED | Use.SEARCH | Use.CREATE | Use.CHANGE
    ),
    description=text_field("Description", uses=Use.FILE | Use.CREATE | Use.CHANGE),
    status=choice("Status", Status, uses=_LISTED | Use.FILTER | Use.SORT),
    status_reason=text_field("Reason code", 64, uses=Use.FILE),
    priority=choice(
        "Priority",
        Priority,
        uses=_LISTED | Use.FILTER | Use.SORT | Use.CREATE | Use.CHANGE,
    ),
    channel=choice("Channel", Channel, uses=Use.FILE | Use.CREATE),
    # the key is tk_0018's, said above
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=_LISTED,
    ),
    category_id=link(
        "ticket_category",
        "Category",
        uses=_LISTED | Use.CREATE,
        only={"active": True},
    ),
    customer_text=text_field("What the customer wrote", uses=Use.PAGE | Use.FILE),
    return_level=text_field("Level", 80, uses=_LISTED | Use.FILTER),
    return_language=text_field("Language", 80, uses=Use.FILE | Use.FILTER),
    return_device=text_field("Reported device", 80, uses=Use.FILE | Use.FILTER),
    regulator_reference=text_field("Regulator's reference", 120, uses=_LISTED),
    regulator_code=text_field("Regulator's code", 60, uses=Use.FILE),
    return_remark=text_field("Remark for the return", uses=Use.PAGE | Use.FILE),
    complaint_class_id=link(
        "ticket_complaint_class",
        "Complaint class",
        uses=_LISTED | Use.FILTER,
        only={"active": True},
    ),
    service_id=_about("service_id"),
    device_id=_about("device_id"),
    invoice_id=_about("invoice_id"),
    visit_id=_about("visit_id"),
    resolved_at=moment("Resolved", uses=Use.FILE),
    closed_at=moment("Closed", uses=Use.FILE),
    created_at=moment("Created", uses=_LISTED | Use.SORT | Use.FILTER),
    updated_at=moment("Updated", uses=_LISTED | Use.SORT),
)
# What was said is data too, so lists, history and a summary can read it. It is
# written by ticketing's commands only, and is seen through its ticket.
existing(
    TenantTicketComment,
    kind(
        "ticket_comment",
        "Comment",
        read="ticketing.read",
        change="ticketing.work",
        lifecycle=none("a comment is written by ticketing's commands"),
        sees=THROUGH_PARENT,
        parent="ticket_id",
        title="body",
        # never an internal note, and a removed comment is made one
        shown=(
            shown_to(
                CUSTOMER,
                fields=("body", "created_at"),
                only={"is_internal": (False,)},
                area="help",
            ),
        ),
        ends="deleted_at",
    ),
    ticket_id=link("ticket", "Ticket"),
    body=text_field("Text", uses=Use.LIST | Use.SEARCH | Use.FILE),
    is_internal=flag("Internal note", True, uses=_LISTED | Use.FILTER),
    author_kind=text_field("Written by", 16, uses=_LISTED | Use.FILTER),
    created_at=moment("Written", uses=_LISTED | Use.SORT),
)
existing(
    TicketCategory,
    kind(
        "ticket_category",
        "Ticket category",
        read="ticketing.read",
        change="ticketing.administer",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="active",
    ),
    forms=True,  # written by `screens.setup`
    code=text_field("Code", 80, fixed=True, uses=_LISTED | Use.CREATE),
    name=text_field("Name", 200, uses=_LISTED | Use.CREATE | Use.CHANGE),
    description=text_field("Description", uses=Use.FILE | Use.CREATE | Use.CHANGE),
    counts_as_complaint=flag(
        "Counts as a complaint", False, uses=_LISTED | Use.CREATE | Use.CHANGE
    ),
    active=flag("Active", True, uses=_LISTED | Use.CHANGE | Use.FILTER),
    stops_waiting=flag(
        "Clock stops while waiting for the customer",
        True,
        uses=Use.FILE | Use.PAGE | Use.CREATE | Use.CHANGE,
    ),
    stops_on_hold=flag(
        "Clock stops while on hold",
        False,
        uses=Use.FILE | Use.PAGE | Use.CREATE | Use.CHANGE,
    ),
    stops_pending=flag(
        "Clock stops while pending",
        False,
        uses=Use.FILE | Use.PAGE | Use.CREATE | Use.CHANGE,
    ),
)
# Not in the history, as before: its rows are added only and say who set them,
# and ``told_at`` would give a line each time the deadline clocks are told.
audited(record=False)(TicketCategoryHours)
existing(
    TicketCategoryHours,
    kind(
        "category_hours",
        "Category hours",
        read="ticketing.read",
        change="ticketing.administer",
        lifecycle=none("added from a day on; a later day's row takes over"),
        sees=THROUGH_PARENT,
        parent="category_id",
        title="from_day",
        ends=kept("What a ticket's deadline was counted by."),
        made_by=("ticketing.ticket_category.set_hours",),
    ),
    category_id=link("ticket_category", "Category", uses=Use.LIST),
)
existing(
    TicketComplaintClass,
    kind(
        "ticket_complaint_class",
        "Complaint class",
        read="ticketing.read",
        change="ticketing.administer",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Complaint classes",
        ends="active",
    ),
    forms=True,  # the company's own list, written like any record (D-1787)
    code=text_field("Code", 40, fixed=True, uses=_LISTED | Use.CREATE),
    name=text_field("Name", 200, uses=_LISTED | Use.CREATE | Use.CHANGE),
    group_code=text_field("Class code", 40, uses=_LISTED | Use.CREATE | Use.CHANGE),
    group_name=text_field(
        "Class", 200, uses=_LISTED | Use.CREATE | Use.CHANGE | Use.FILTER
    ),
    description=text_field("Description", uses=Use.FILE | Use.CREATE | Use.CHANGE),
    active=flag("Active", True, uses=_LISTED | Use.CHANGE | Use.FILTER),
)
existing(
    TicketSettingsRow,
    kind(
        "ticket_settings",
        "Ticket settings",
        read="ticketing.administer",
        change="ticketing.administer",
        lifecycle=none("one for each organisation"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="category_required",
        plural="Ticket settings",
        ends=kept("One row of settings; changed, not removed."),
    ),
    forms=True,  # written by `screens.setup`
    category_required=text_field(
        "Category required", 12, uses=_LISTED | Use.CREATE | Use.CHANGE
    ),
    return_levels=text_field(
        "Regulator return: levels", 500, uses=Use.PAGE | Use.CHANGE
    ),
    return_reference_levels=text_field(
        "Levels that need the regulator's reference", 500, uses=Use.PAGE | Use.CHANGE
    ),
    return_languages=text_field(
        "Regulator return: languages", 500, uses=Use.PAGE | Use.CHANGE
    ),
    return_devices=text_field(
        "Regulator return: devices", 500, uses=Use.PAGE | Use.CHANGE
    ),
    portal_reports=flag(
        "Customers report faults in the portal", True, uses=_LISTED | Use.CHANGE
    ),
    confirmation_enabled=flag(
        "Ask the requester to confirm", False, uses=_LISTED | Use.CHANGE
    ),
    auto_confirm=flag("Close when nobody answers", True, uses=_LISTED | Use.CHANGE),
    waiting_reason_required=flag(
        "A reason when waiting", False, uses=_LISTED | Use.CHANGE
    ),
    cancel_reason_required=flag(
        "A reason when cancelling", False, uses=_LISTED | Use.CHANGE
    ),
    stops_waiting=flag(
        "No category: waiting for customer stops the clock",
        True,
        uses=Use.PAGE | Use.CHANGE,
    ),
    stops_on_hold=flag(
        "No category: on hold stops the clock", False, uses=Use.PAGE | Use.CHANGE
    ),
    stops_pending=flag(
        "No category: pending stops the clock", False, uses=Use.PAGE | Use.CHANGE
    ),
    duplicate_block=flag("Stop a likely duplicate", False, uses=_LISTED | Use.CHANGE),
    confirmation_hours=whole("Hours to answer", uses=Use.PAGE | Use.CHANGE),
    confirmation_link_hours=whole("Hours the link works", uses=Use.PAGE | Use.CHANGE),
    duplicate_warn=whole("Duplicate: warn from score", uses=Use.PAGE | Use.CHANGE),
    duplicate_likely=whole("Duplicate: likely from score", uses=Use.PAGE | Use.CHANGE),
    bulk_limit=whole("Most tickets changed at once", uses=Use.PAGE | Use.CHANGE),
)
existing(
    TicketReason,
    kind(
        "ticket_reason",
        "Ticket reason",
        read="ticketing.read",
        change="ticketing.administer",
        lifecycle=none("in use or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        ends="active",
    ),
    forms=True,  # written by `screens.setup`
    code=text_field("Code", 64, fixed=True, uses=_LISTED | Use.CREATE),
    label=text_field("Reason", 120, uses=_LISTED | Use.CREATE | Use.CHANGE),
    position=whole("Order", uses=_LISTED | Use.CREATE | Use.CHANGE),
    active=flag("Active", True, uses=_LISTED | Use.CHANGE),
)
