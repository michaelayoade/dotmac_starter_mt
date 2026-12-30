"""Sales records as definitions: their lists, record pages, API and import.

The tables are the module's own. A lead and a quote are made and changed by the
commands here; a sales order is made only by accepting a quote, so it has no
form. What a person may not type is in no form.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final, cast
from uuid import UUID, uuid4, uuid5

from dotmac_customers import accounts_seen, people_reached
from dotmac_kernel import places as _places  # noqa: F401  (declares "place")
from dotmac_kernel import record_actions
from dotmac_kernel.access_links import GROUND, end_links, visit
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting
from dotmac_kernel.command_guard import under_a_rule
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.consent import normalize_address, normalize_channel
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.contributions import (
    ContributionError,
    NothingInstalled,
    active_contributions,
    link_on,
    partner,
)
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Use,
    action,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    named_by,
    none,
    percentage,
    quantity,
    reference,
    removed_only,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    STAFF,
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    TabSpec,
    Worked,
)
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.needs import must
from dotmac_kernel.outside_switches import closed_rights
from dotmac_kernel.prerequisites import PARTY_PERSON_CATALOG_V1
from dotmac_kernel.record_actions import Step
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import agreed_to_marketing, normalised, ways_seen, withdrew_marketing
from dotmac_party import models as _party  # noqa: F401  (declares kind "party")
from dotmac_party.models import PartyContactPoint
from sqlalchemy import false, func, or_, select, true
from sqlalchemy.orm import Session, lazyload, object_session

from dotmac_sales import (
    answered,
    coverage,
    doubles,
    handover,
    moments,
    paid,
    service,
)
from dotmac_sales.contracts import (
    AcceptQuoteCommand,
    ChangeQuoteDiscountCommand,
    DiscountInput,
    DiscountType,
    HowAgreed,
    InvalidSalesTransition,
    LeadStatus,
    LineKind,
    QuoteStatus,
    SalesActorRef,
    SalesActorSnapshot,
    SalesConflict,
    SalesSubjectRef,
    SalesSubjectSnapshot,
)
from dotmac_sales.handover import (
    LINE_CANCELLED_EVENT,
    ORDER_CANCELLED_EVENT,
    PLAN_CHOSEN_EVENT,
    PRICE_VERSION,
    billed_said,
    cancelled_total,
    end_on,
    left_total,
    let_go,
    plan_lines,
    running_shown,
    started,
    work_said,
)
from dotmac_sales.models import (
    Lead,
    LeadEnquiry,
    LeadSource,
    LineStatus,
    OrderStatus,
    Pipeline,
    PipelineStage,
    Quote,
    QuoteLine,
    SalesOrder,
    SalesOrderLine,
)
from dotmac_sales.settings import (
    CUSTOMER_REQUESTS,
    LEAD_DEDUP,
    LOST_WITHDRAWS_QUOTES,
    ORDER_HOW_TO_PAY,
)
from dotmac_sales.stands import note_cancelled

__all__ = ["LEAD", "ORDER", "PIPELINE", "QUOTE", "RESOURCES", "wire"]

_HISTORY: Final = none("switched on and off")
#: Why nothing undoes these steps.
_ACCEPTED_STAYS: Final = (
    "an accepted quote made its order; cancel the order and write a new quote"
)
_QUOTE_STAYS: Final = "a quote once closed stays closed; write a new one"
_ORDER_STAYS: Final = "a cancelled order stays cancelled; sell again by a new quote"
_LINE_STAYS: Final = "a cancelled line stays cancelled; sell it again by a new quote"
_OPEN: Final = (
    "new",
    "contacted",
    "qualified",
    "proposal",
    "negotiation",
)


def _said(code: str, name: str, **more: Any) -> Any:
    more.setdefault("lifecycle", _HISTORY)
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code.rsplit(".", 1)[-1] if "." in code else code,
        name,
        read=f"sales.{code}.read",
        change=f"sales.{code}.change",
        **more,
    )


def _line(
    code: str,
    name: str,
    parent: str,
    line: str,
    title: str,
    lifecycle: Any = None,
    shown: Any = (),
    ends: Any = "",
) -> Any:
    return kind(
        code,
        name,
        read=f"sales.{code}.read",
        change=f"sales.{code}.change",
        lifecycle=lifecycle or none("a line of its record"),
        sees=THROUGH_PARENT,
        parent=parent,
        line=line,
        numbered=True,
        title=title,
        shown=shown,
        ends=ends,
    )


existing(
    Pipeline,
    _said(
        "pipeline", "Pipeline", ends="is_active", from_file="Set up: it moves nothing."
    ),
    forms=True,
    name=text("Name", 160, uses=Use.LIST | Use.SEARCH | Use.CREATE | Use.CHANGE),
    # off: not offered for a new choice; the leads in it stay as they are
    is_active=flag("Active", True, uses=Use.LIST | Use.PAGE, switches=True),
)
existing(
    PipelineStage,
    _line(
        "pipeline_stage",
        "Stage",
        "pipeline_id",
        "order_index",
        "name",
        ends=removed_only("when its pipeline is changed"),
    ),
    forms=True,
    pipeline_id=link("pipeline", "Pipeline", uses=Use.LIST | Use.CREATE),
    order_index=whole("Order", uses=Use.LIST),
    name=text("Name", 160, uses=Use.LIST | Use.CREATE | Use.CHANGE),
    default_probability=whole(
        "Chance in percent", minimum=0, uses=Use.LIST | Use.CREATE | Use.CHANGE
    ),
)


CANCEL_WARNS: Final = (
    "Cancel this order? Lines nobody has started on are cancelled; what is "
    "already running keeps running, and its line says so. No money moves: a "
    "deposit stays set aside for this order, an invoice stays owing, and money "
    "is given back only by a refund."
)
LINE_WARNS: Final = (
    "The order keeps the price that was accepted; this line is not invoiced or "
    "delivered"
)


#: Filled where billing is composed, both or neither.
#: ``(db, tenant_id, customer_id or None, currency) -> state``.
ACCOUNT_SAYS: Final[list[Callable[..., str]]] = []
#: ``(ctx, customer_id, currency) -> why``: open it where there is none; why a
#: closed one stays closed, else empty.
OPEN_ACCOUNT: Final[list[Callable[..., None]]] = []
#: ``(db, tenant_id, quote_id, why)``: accepted, and the customer's closed
#: billing account stays closed.
ACCOUNT_CLOSED: Final[list[Callable[..., None]]] = []
#: ``(db, tenant_id, quote_ids) -> {id: word}``: the accepted quotes whose
#: customer's billing account is still closed.
QUOTES_CLOSED: Final[list[Callable[..., dict[Any, str]]]] = []
#: ``(ctx, quote_id)``: reopen it, and the accepted quote goes on.
REOPEN_ACCOUNT: Final[list[Callable[[ListContext, UUID], None]]] = []
#: Points a link that knows resellers answers, each with one giver.
#: ``(tenant_id, ours)``: a select of the orders a reseller brought whose
#: customer is nobody's yet; ``ours``: only those who were customers before the
#: lead, or only those who were not.
RESELLER_UNLINKED_POINT: Final = "sales.reseller_unlinked"
#: ``(ctx, order_id)``: what linking it gives the reseller, before the press.
RESELLER_WOULD_SEE_POINT: Final = "sales.reseller_would_see"
#: ``(ctx, order_id)``: a person links that order's customer to the reseller.
RESELLER_LINK_POINT: Final = "sales.reseller_link"
#: ``(db, tenant_id, order)``: staff said who an order's customer is.
CUSTOMER_NAMED: Final[list[Callable[..., None]]] = []


def _how_to_accept(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """A customer whose portal can't accept a quote is told how else."""
    right = f"sales.quote.{CUSTOMER}.agree"
    if viewer.audience != CUSTOMER or right not in closed_rights(db, scope.tenant_id):
        return {}
    waiting = db.scalars(
        select(Quote.id).where(
            Quote.tenant_id == scope.tenant_id,
            Quote.id.in_(ids),
            Quote.status == "sent",
        )
    )
    return dict.fromkeys(waiting, "Contact us to accept")


def _accept_says(ctx: Any, record_id: Any, _values: Any) -> Worked:
    """What to check of the plan lines, and what acceptance does about the
    customer's billing account."""
    selling = handover.sells_plans()
    if not ACCOUNT_SAYS and not selling:
        return Worked()
    quote = ctx.db.get(Quote, UUID(str(record_id)))
    if quote is None or quote.tenant_id != ctx.tenant_id:
        return Worked()
    notes = _notes_of(ctx.db, ctx.tenant_id, quote) if selling else []
    rows = tuple((one,) for one in notes)
    if not ACCOUNT_SAYS:
        if not rows:
            return Worked()
        return Worked(columns=("Before you record it",), rows=rows)
    state = ACCOUNT_SAYS[0](ctx.db, ctx.tenant_id, quote.customer_id, quote.currency)
    words = {
        "used": f"The customer's {quote.currency} account is used",
        "several": "Several accounts: staff choose one on the subscription",
        "new": f"A new account in {quote.currency} is opened",
        "closed": f"The customer's {quote.currency} account is closed: it is "
        "reopened if nothing is left on it and you may, else its owner is told",
    }[state]
    if not rows:
        return Worked(columns=("Billing account",), rows=((words,),))
    return Worked(columns=("Before you record it",), rows=(*rows, (words,)))


def _step(
    of: str,
    code: str,
    label: str,
    states: tuple[str, ...],
    to: str,
    **more: Any,
) -> Any:
    right = f"sales.{of}.{code}"
    return action(code, label, right=right, from_states=states, to=to, **more)


def _person(label: str, uses: Use) -> Any:
    return link_outside(
        "kernel",
        "party",
        label,
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=uses,
    )


_EDIT: Final = Use.LIST | Use.CREATE | Use.CHANGE


class Served(enum.StrEnum):
    """What coverage said of the lead's area."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


existing(
    Lead,
    _said(
        "lead",
        "Lead",
        title="title",
        # a reseller whose list allows it sees how the leads they brought stand
        shown=(
            shown_to(
                RESELLER,
                fields=("title", "subject_label", "status"),
                through=named_by(
                    "reseller_management.reseller_lead_sight",
                    account="account_id",
                    record="account_id",
                    column="brought_by_id",
                    while_={"sees": ("yes",)},
                ),
                named="My leads",
            ),
        ),
        lifecycle=steps(
            "status",
            start="new",
            actions=(
                *(
                    _step(
                        "lead",
                        code,
                        label,
                        tuple(s for s in _OPEN if s != code),
                        code,
                        undone_by=(
                            "can't be undone, because a lead at the wrong stage "
                            "is moved to another the same way"
                        )
                        if code == "contacted"
                        else "contacted"
                        if code == "qualified"
                        else "qualified",
                    )
                    for code, label in (
                        ("contacted", "Contacted"),
                        ("qualified", "Qualified"),
                        ("proposal", "Proposal"),
                        ("negotiation", "Negotiation"),
                    )
                ),
                _step(
                    "lead",
                    "take",
                    "Take it",
                    _OPEN,
                    "",
                    undone_by=(
                        "can't be undone, because another person takes it or "
                        "is given it the same way"
                    ),
                ),
                lets_go(
                    _step(
                        "lead",
                        "lost",
                        "Lost",
                        _OPEN,
                        "lost",
                        reason=True,
                        ask={
                            "withdraw_quotes": flag(
                                "Withdraw the sent quotes too?", True
                            )
                        },
                        start={"withdraw_quotes": LOST_WITHDRAWS_QUOTES},
                        optional=("withdraw_quotes",),
                        undone_by="reopen",
                    )
                ),
                _step(
                    "lead",
                    "reopen",
                    "Reopen",
                    ("lost",),
                    "new",
                    undone_by="lost",
                ),
            ),
        ),
        ends=kept("A lead is lost or won; it stays."),
    ),
    forms=True,
    title=text(
        "Title (seen by a reseller who brought it)", 240, uses=Use.SEARCH | _EDIT
    ),
    subject_label=text("Person or company", 240, uses=Use.LIST | Use.SEARCH),
    pipeline_id=link("pipeline", "Pipeline", uses=_EDIT | Use.FILTER),
    stage_id=link("pipeline_stage", "Stage", uses=_EDIT),
    status=choice("Status", LeadStatus, uses=Use.LIST | Use.FILTER | Use.FILE),
    party_id=_person("Person or company", Use.PICK | Use.CREATE | Use.FILTER),
    owner_id=_person("Owner", _EDIT | Use.FILTER),
    source=text("Source", 80, uses=Use.LIST | Use.FILTER | Use.FILE),
    source_id=link("lead_source", "Choose source", uses=Use.CREATE | Use.CHANGE),
    brought_by_id=reference(
        "Brought by reseller",
        why="the reseller who brought it, where that module is on",
        of="reseller_management.reseller",
        uses=_EDIT | Use.FILTER,
    ),
    estimated_value=quantity("Expected value", uses=_EDIT | Use.SORT | Use.FILE),
    currency=currency("Currency", uses=_EDIT | Use.FILE),
    probability=whole("Chance in percent", minimum=0, uses=_EDIT),
    expected_close_at=moment("Expected close", uses=_EDIT),
    won_at=moment("Won on", uses=Use.LIST | Use.FILTER | Use.FILE),
    lost_at=moment("Lost on", uses=Use.PAGE),
    last_contact_at=moment("Last in touch", uses=Use.LIST | Use.SORT),
    follow_up_task_id=reference(
        "Follow-up task",
        why="a task of Projects, where that module is on",
        of="projects.task",
        uses=Use.PAGE,
    ),
    reason_lost=text("Reason lost", 500, uses=Use.LIST),
    installation_place=text("Street of installation", 500, uses=_EDIT),
    installation_place_id=link_outside(
        "kernel",
        "place",
        "Area of installation",
        prerequisite="places.v1",
        uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.FILTER,
    ),
    coverage_answer=choice(
        "Served there", Served, uses=Use.LIST | Use.FILTER | Use.PAGE
    ),
    coverage_asked_on=day("Coverage asked on", uses=Use.PAGE),
    tell_when_served_at=moment(
        "Asked to be told when served", uses=Use.LIST | Use.FILTER | Use.PAGE
    ),
    tell_when_served_words=text("What they pressed", 500, uses=Use.PAGE),
    tell_when_served_told_at=moment("Told on", uses=Use.LIST | Use.PAGE),
    notes=text("Notes", uses=_EDIT),
)

existing(
    Quote,
    _said(
        "quote",
        "Quote",
        from_file="A draft: people send it; the customer accepts it.",
        file_money=True,
        title="number",
        # the send step and the acceptance refuse an empty quote themselves
        must=(
            must(
                "lines:quote_line",
                at=("send", "accept", "accept_by_link", "agree", "accept_choice"),
                checked_in_code=True,
            ),
        ),
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "number",
                    "status",
                    "currency",
                    "subtotal",
                    "discount_amount",
                    "tax_total",
                    "total",
                    "expires_at",
                    "price_provisional",
                    "accepting",
                ),
                account="customer_id",
                only={"status": ("sent", "accepted", "rejected", "expired")},
                actions=("agree", "reject"),
                sealed=("agree",),
                switches={"Customers accept quotes in the portal": ("agree",)},
                seen="viewed_at",
                seen_in=("sent",),
                own_only="whether somebody who helps sees it is not decided",
                named="My quotes",
                starts_on=("reject",),
                area="documents",
                waits={"status": ("sent",)},
            ),
            # their own customers' quotes: no price, nothing to do
            shown_to(
                RESELLER,
                fields=("number", "status"),
                account="customer_id",
                only={"status": ("sent", "accepted", "rejected", "expired")},
            ),
        ),
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "quote",
                    "send",
                    "Send",
                    ("draft",),
                    "sent",
                    undone_by="back_to_draft",
                ),
                _step(
                    "quote",
                    "accept",
                    "Accept",
                    ("sent",),
                    "accepted",
                    sets=("how_agreed", "agreed_on"),
                    ask={"somebody_else": flag("Somebody else", False)},
                    optional=("somebody_else", "agreed_on"),
                    works_out=_accept_says,
                    undone_by=_ACCEPTED_STAYS,
                ),
                # the customer's own acceptance; staff say how they agreed
                _step(
                    "quote",
                    "agree",
                    "Accept",
                    ("sent",),
                    "accepted",
                    undone_by=_ACCEPTED_STAYS,
                ),
                # only the visit of a one-time link to this quote gets through
                action(
                    "accept_by_link",
                    "Accepted by link",
                    right="sales.quote.send",
                    from_states=("sent",),
                    to="accepted",
                    undone_by=_ACCEPTED_STAYS,
                ),
                lets_go(
                    _step(
                        "quote",
                        "reject",
                        "Reject",
                        ("draft", "sent"),
                        "rejected",
                        reason=True,
                        undone_by=_QUOTE_STAYS,
                    )
                ),
                lets_go(
                    _step(
                        "quote",
                        "back_to_draft",
                        "Back to draft",
                        ("sent",),
                        "draft",
                        no_reason="It only opens the quote for changes again.",
                        undone_by="send",
                    )
                ),
                # nobody holds its right: the hourly run does, past the last day
                lets_go(
                    _step(
                        "quote",
                        "expire",
                        "Expire",
                        ("sent",),
                        "expired",
                        job_only=True,
                        undone_by=_QUOTE_STAYS,
                        no_reason="It records that the last day passed.",
                    )
                ),
                # nobody holds its right: the job that takes a visitor's choice
                _step(
                    "quote",
                    "accept_choice",
                    "Accepted by plan choice",
                    ("draft",),
                    "accepted",
                    job_only=True,
                    undone_by=_ACCEPTED_STAYS,
                ),
                # both change amounts: their own right, and a reason
                _step(
                    "quote",
                    "type_vat",
                    "Type the VAT",
                    ("draft",),
                    "",
                    reason=True,
                    sets=("tax_total",),
                    undone_by="vat_from_lines",
                ),
                _step(
                    "quote",
                    "vat_from_lines",
                    "Work the VAT out again",
                    ("draft",),
                    "",
                    reason=True,
                    undone_by="type_vat",
                ),
            ),
        ),
        ends=kept("A quote is rejected or expires; it stays."),
    ),
    forms=True,
    lead_id=link("lead", "Lead", uses=Use.LIST | Use.CREATE | Use.FILTER),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.FILTER,
    ),
    status=choice("Status", QuoteStatus, uses=Use.LIST | Use.FILTER | Use.FILE),
    currency=currency("Currency", uses=Use.LIST | Use.CREATE | Use.FILE),
    subtotal=quantity("Subtotal", uses=Use.LIST),
    discount_amount=quantity("Discount", uses=Use.LIST),
    tax_rate=percentage("VAT rate", uses=_EDIT),
    discount_periods=whole("Discount holds for periods", minimum=1, uses=_EDIT),
    tax_total=quantity("VAT amount", uses=Use.LIST),
    total=quantity("Total", uses=Use.LIST | Use.SORT | Use.FILE),
    expires_at=moment("Valid until", uses=_EDIT),
    owner_id=_person("Owner", Use.LIST | Use.CHANGE | Use.FILTER),
    place_id=link_outside(
        "kernel",
        "place",
        "Place of installation",
        prerequisite="places.v1",
        uses=Use.LIST | Use.CREATE | Use.CHANGE,
    ),
    provisional_reason=text("Why provisional", 200, uses=Use.LIST),
    how_agreed=choice("How agreed", HowAgreed, uses=Use.PAGE),
    agreed_on=day("Agreed on", uses=Use.PAGE),
    tax_by_hand=flag("VAT typed by hand", False, uses=Use.LIST),
    price_provisional=flag("Provisional price", False, uses=Use.LIST | Use.CHANGE),
    notes=text("Notes", uses=_EDIT),
    authored_by_label=text("Made by", 240, uses=Use.PAGE),
    sent_at=moment("Sent on", uses=Use.PAGE),
    viewed_at=moment("First viewed", uses=Use.LIST),
    accepted_at=moment("Accepted on", uses=Use.LIST),
    accepted_by_label=text("Accepted by", 240, uses=Use.PAGE),
    accepted_typed_name=text("Name typed when accepting", 200, uses=Use.PAGE),
)
existing(
    QuoteLine,
    _line(
        "quote_line",
        "Quote line",
        "quote_id",
        "position",
        "description",
        # seen with the quote that holds them, and only with it
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "quote_id",
                    "position",
                    "description",
                    "quantity",
                    "unit_price",
                    "amount",
                ),
                area="documents",
            ),
        ),
        ends=removed_only("when its quote is still a draft"),
    ),
    forms=True,
    quote_id=link("quote", "Quote", uses=Use.LIST | Use.CREATE),
    position=whole("Line", uses=Use.LIST),
    description=text("Description", 500, uses=_EDIT),
    quantity=quantity("Quantity", uses=_EDIT),
    unit_price=quantity("Price each", uses=_EDIT),
    amount=quantity("Amount", uses=Use.LIST),
    line_kind=choice("Kind", LineKind, uses=_EDIT),
    for_line=whole("Installs line", uses=_EDIT),
    catalogue_ref=text("Plan, add-on or item", 240, uses=Use.PAGE),
)

existing(
    SalesOrder,
    _said(
        "order",
        "Sales order",
        title="number",
        # no price: a reseller is given none
        shown=(
            shown_to(RESELLER, fields=("number", "status"), account="customer_ref"),
        ),
        # none of these can run yet: each says which billing entry is missing
        lifecycle=steps(
            "status",
            start="waiting_payment",
            actions=(
                _step(
                    "order",
                    "confirm",
                    "Confirm without payment",
                    ("waiting_payment",),
                    "confirmed",
                    reason=True,
                    warns="What was sold is delivered now, whether it was paid or not.",
                    ask={
                        "despite_coverage": text(
                            "Go ahead without a yes from coverage, because", 300
                        )
                    },
                    optional=("despite_coverage",),
                    undone_by="held",
                ),
                # the job's, when nobody paid in time; held by nobody
                lets_go(
                    _step(
                        "order",
                        "lapse",
                        "Ended unpaid",
                        ("waiting_payment",),
                        "cancelled",
                        job_only=True,
                        undone_by=_ORDER_STAYS,
                        no_reason="It records that the payment never came in time.",
                    )
                ),
                # the job's, when money is taken back; held by nobody
                _step(
                    "order",
                    "held",
                    "Waits again",
                    ("confirmed",),
                    "waiting_payment",
                    job_only=True,
                    undone_by="confirm",
                ),
                # the job's, once enough is booked; held by nobody
                _step(
                    "order",
                    "paid",
                    "Paid",
                    ("waiting_payment",),
                    "confirmed",
                    job_only=True,
                    undone_by="held",
                ),
                _step(
                    "order",
                    "charge",
                    "Invoice the order",
                    ("confirmed",),
                    "",
                    undone_by=(
                        "can't be undone, because what was charged is put "
                        "right in Billing, not taken back here"
                    ),
                ),
                lets_go(
                    _step(
                        "order",
                        "cancel",
                        "Cancel",
                        ("waiting_payment", "confirmed"),
                        "cancelled",
                        reason=True,
                        warns=CANCEL_WARNS,
                        # per line: empty leaves what runs on it running
                        sets=("lines.end_service_on",),
                        undone_by=_ORDER_STAYS,
                    )
                ),
            ),
        ),
        ends=kept("An order is cancelled or lapses; it stays."),
    ),
    quote_id=link("quote", "Quote", uses=Use.LIST | Use.FILTER),
    lead_id=link("lead", "Lead", uses=Use.PAGE | Use.FILTER),
    status=choice("Status", OrderStatus, uses=Use.LIST | Use.FILTER | Use.FILE),
    currency=currency("Currency", uses=Use.LIST | Use.FILE),
    subtotal=quantity("Subtotal", uses=Use.LIST),
    discount_amount=quantity("Discount", uses=Use.LIST),
    tax_total=quantity("VAT amount", uses=Use.LIST),
    total=quantity("Accepted total", uses=Use.LIST | Use.SORT | Use.FILE),
)
existing(
    SalesOrderLine,
    _line(
        "sales_order_line",
        "Order line",
        "order_id",
        "position",
        "description",
        lifecycle=steps(
            "status",
            start="open",
            actions=(
                lets_go(
                    _step(
                        "sales_order_line",
                        "cancel",
                        "Cancel line",
                        ("open",),
                        "cancelled",
                        reason=True,
                        warns=LINE_WARNS,
                        undone_by=_LINE_STAYS,
                    )
                ),
                _step(
                    "sales_order_line",
                    "for_plan",
                    "Say which plan it installs",
                    ("open",),
                    "",
                    sets=("for_line",),
                    undone_by=(
                        "can't be undone, because it records which plan the "
                        "line was made into"
                    ),
                ),
            ),
        ),
        ends=kept("A line is cancelled; it stays on its order."),
    ),
    order_id=link("order", "Sales order", uses=Use.LIST),
    position=whole("Line", uses=Use.LIST),
    description=text("Description", 500, uses=Use.LIST),
    quantity=quantity("Quantity", uses=Use.LIST),
    unit_price=quantity("Price each", uses=Use.LIST),
    amount=quantity("Amount", uses=Use.LIST),
    for_line=whole("Installs line", uses=Use.LIST),
    status=choice("Status", LineStatus, uses=Use.LIST),
    end_service_on=day("End its service on", uses=Use.LIST),
)


# ── the commands behind the forms ───────────────────────────────────────────

_GONE: Final = T("sales.gone", "This record was not found")
_LOCKED: Final = T("sales.locked", "This quote can no longer be changed")
_NOT_NOW: Final = T("sales.not_now", "This is not possible now")
_NOT_SERVED_NOW: Final = T(
    "sales.order.not_served_now",
    "Coverage now says this place can't be served. Say why you go ahead",
)
_NOT_KNOWN_NOW: Final = T(
    "sales.order.not_known_now",
    "Coverage of this place is not known. Say why you go ahead",
)
_WHO_FIRST: Final = T("sales.order.who_first", "Say who the customer is first")
_STAGE: Final = T("sales.stage", "That stage is of another pipeline")
_STAGE_OFF: Final = T("sales.stage.off", "That pipeline is switched off")
#: Said until a charge can be asked from this page.
_NOTHING_RUNS: Final = T(
    "sales.order.nothing_runs", "Nothing runs on that line that can be ended"
)
_NO_CHARGE: Final = T(
    "sales.no_charge", "Billing cannot yet take a charge asked from this page"
)
_VAT: Final = T("sales.vat", "That VAT amount does not fit this quote")
_KIND: Final = T("sales.line_kind", "Say what kind of line this is")
_AGREED: Final = T("sales.agreed", "Say how the customer agreed")
_FOR_WHOM: Final = T("sales.for_whom", "Choose a lead or a customer, not both")
_CURRENCY: Final = T("sales.currency", "Choose the currency")
_DOUBLE: Final = T(
    "sales.quote.double",
    "This may already be a customer: see the quote's page. Merge the two, or "
    "tick 'Somebody else'",
)
TAX_TREATMENT: Final = T(
    "sales.tax.treatment", "The customer's tax treatment can't be applied: see Tax"
)
TAX_CHANGED: Final = T("sales.tax.changed", "The tax changed since it was agreed")
_TAX_ASK: Final = T(
    "sales.tax.ask", "The total rises: say how the customer agreed to it"
)
NO_APP_ADDRESS: Final = T(
    "sales.accept_link.no_app_address", "Set the application's address first."
)
NO_ACCEPT_LINK: Final = T(
    "sales.accept_link.not_made",
    "No link: the quote must be open and the customer's e-mail address confirmed",
)
#: ``accept_link.make`` where a quote can be sent: it offers the action.
MAKE_ACCEPT_LINK: Final[list[Callable[..., None]]] = []
LINK_NOT_YET: Final = T(
    "sales.accept_link.not_yet",
    "No link can be sent: the customer's e-mail address has not been on record "
    "long enough, or there is none",
)
LINK_TOO_OFTEN: Final = T(
    "sales.accept_link.too_often",
    "A link was sent for this quote too often in the last hour. Try again later",
)
LINK_NOT_SENT: Final = T(
    "sales.accept_link.not_sent",
    "Nothing was sent: the customer has no e-mail address, or this message is "
    "switched off",
)
#: ``(may it be offered, send)`` where a quote can be sent, filled with `papers`.
SEND_LINK_AGAIN: Final[
    list[tuple[Callable[[ListContext], bool], Callable[..., None]]]
] = []


def _send_link_again(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    SEND_LINK_AGAIN[0][1](ctx, record_id)


def _quote_sent(row: Mapping[str, Any]) -> bool:
    held = row.get("status")
    return str(getattr(held, "value", held)) == QuoteStatus.SENT.value


def _accept_link(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not MAKE_ACCEPT_LINK:
        raise ActionRefused(_NOT_NOW)
    MAKE_ACCEPT_LINK[0](ctx, record_id, values)


_REFUSALS: Final = (
    TAX_TREATMENT,
    _GONE,
    _LOCKED,
    _NOT_NOW,
    _STAGE,
    _STAGE_OFF,
    _VAT,
    _KIND,
    _AGREED,
    _FOR_WHOM,
    _CURRENCY,
    _DOUBLE,
)


def _own(ctx: ListContext, model: Any, record_id: UUID) -> Any:
    row = ctx.db.get(model, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return row


def _own_account(ctx: ListContext, account_id: UUID) -> UUID:
    """A customer account of this company, asked of customers."""
    seen = accounts_seen(ctx.tenant_id).subquery()
    found = ctx.db.scalar(select(seen.c.id).where(seen.c.id == account_id))
    if found is None:
        raise ActionRefused(_GONE)
    return found


def _name(ctx: ListContext, party_id: UUID) -> str:
    return str(_own(ctx, Party, party_id).display_name)


def _source_named(ctx: ListContext, values: dict[str, Any]) -> None:
    if values.get("source_id"):
        values["source"] = str(_own(ctx, LeadSource, values["source_id"]).name)


def _stage_fits(ctx: ListContext, values: dict[str, Any]) -> None:
    stage_id = values.get("stage_id")
    if stage_id is None:
        return
    stage = _own(ctx, PipelineStage, stage_id)
    if values.get("pipeline_id") not in (None, stage.pipeline_id):
        raise ActionRefused(_STAGE)
    values["pipeline_id"] = stage.pipeline_id


def _stage_entered(ctx: ListContext, stage_id: UUID) -> None:
    """Nothing new enters a pipeline that is switched off; what is there stays."""
    stage = _own(ctx, PipelineStage, stage_id)
    if not _own(ctx, Pipeline, stage.pipeline_id).is_active:
        raise ActionRefused(_STAGE_OFF)


def _takes_chance(ctx: ListContext, held: dict[str, Any], row: Lead | None) -> None:
    """A lead entering a stage takes the stage's chance, unless a person gave it
    one of its own: what is expected of it is worked out from the lead's."""
    stage_id = held.get("stage_id")
    if stage_id is None or (row is not None and stage_id == row.stage_id):
        return
    given = held.get("probability")
    if row is not None:
        before = (
            None
            if row.stage_id is None
            else _own(ctx, PipelineStage, row.stage_id).default_probability
        )
        given = held.get("probability", row.probability)
        if given != row.probability or given not in (None, before):
            return
    elif given is not None:
        return
    held["probability"] = _own(ctx, PipelineStage, stage_id).default_probability


def _make_lead(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = dict(values)
    party_id = held.pop("party_id", None)
    if party_id is None:
        raise ActionRefused(_GONE)
    label = _name(ctx, party_id)
    _stage_fits(ctx, held)
    if held.get("stage_id") is not None:
        _stage_entered(ctx, held["stage_id"])
    _source_named(ctx, held)
    # one open lead per person and pipeline: the newest comes back
    if resolve(ctx.db, LEAD_DEDUP, tenant_id=ctx.tenant_id):
        found = ctx.db.scalar(
            select(Lead.id)
            .where(
                Lead.tenant_id == ctx.tenant_id,
                Lead.party_id == party_id,
                Lead.pipeline_id == held.get("pipeline_id"),
                Lead.status.notin_((LeadStatus.WON, LeadStatus.LOST)),
            )
            .order_by(Lead.created_at.desc())
            .limit(1)
        )
        if found is not None:
            return found
    held["title"] = (held.get("title") or "").strip() or label
    held["currency"] = str(held.get("currency") or "").upper()
    _takes_chance(ctx, held, None)
    ctx.db.add(
        Lead(
            id=record_id,
            tenant_id=ctx.tenant_id,
            party_id=party_id,
            status=LeadStatus.NEW.value,
            subject_kind="party",
            subject_opaque_id=str(party_id),
            subject_label=label,
            **{k: v for k, v in held.items() if k != "subject_label"},
        )
    )
    if held.get("owner_id"):
        ctx.db.flush()
        _moment(ctx, record_id, moments.GIVEN, person_id=held["owner_id"])
    if held.get("installation_place_id"):
        ctx.db.flush()
        _ask_lead_coverage(ctx, _own(ctx, Lead, record_id))
    return record_id


def _change_lead(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = dict(values)
    _stage_fits(ctx, held)
    _source_named(ctx, held)
    row = _own(ctx, Lead, record_id)
    if held.get("stage_id") not in (None, row.stage_id):
        _stage_entered(ctx, held["stage_id"])
    _takes_chance(ctx, held, row)
    if row.source_id and "source_id" in held and not held["source_id"]:
        held["source"] = None
    moved = (
        "installation_place_id" in held
        and held["installation_place_id"] != row.installation_place_id
    )
    handed = "owner_id" in held and held["owner_id"] != row.owner_id
    for name, value in held.items():
        setattr(row, name, value)
    if handed:
        ctx.db.flush()
        _moment(ctx, row.id, moments.GIVEN, person_id=row.owner_id)
    if moved:
        # the point was the old area's
        row.installation_latitude = row.installation_longitude = None
        _ask_lead_coverage(ctx, row)


def _ask_lead_coverage(ctx: ListContext, lead: Lead) -> None:
    """What coverage says of the lead's area today; nothing where no module
    answers or no area is kept."""
    found = (
        None
        if lead.installation_place_id is None
        else coverage.ask(ctx.db, ctx.tenant_id, lead.installation_place_id)
    )
    lead.coverage_answer = None if found is None else found.reachable
    lead.coverage_asked_on = (
        None if found is None else company_day(ctx.db, ctx.tenant_id, ctx.now)
    )


def _make_quote(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    lead_id, customer_id = values.get("lead_id"), values.get("customer_id")
    if (lead_id is None) == (customer_id is None):
        raise ActionRefused(_FOR_WHOM)
    lead = None if lead_id is None else _own(ctx, Lead, lead_id)
    if customer_id is not None:
        _own_account(ctx, customer_id)
    if lead is not None and customer_id is None:
        # only where every enquiry of the lead was for one customer; otherwise
        # the salesperson chooses, on the draft
        named = ctx.db.scalars(
            select(LeadEnquiry.customer_id)
            .where(
                LeadEnquiry.tenant_id == ctx.tenant_id,
                LeadEnquiry.lead_id == lead.id,
            )
            .distinct()
        ).all()
        customer_id = named[0] if len(named) == 1 else None
    currency_code = values.get("currency") or (lead.currency if lead else "")
    if not currency_code:
        raise ActionRefused(_CURRENCY)
    person = str(ctx.actor.id)
    quote = Quote(
        id=record_id,
        tenant_id=ctx.tenant_id,
        lead_id=lead_id,
        customer_id=customer_id,
        status=QuoteStatus.DRAFT,
        currency=str(currency_code).upper(),
        subtotal=Decimal("0.00"),
        discount_amount=Decimal("0.00"),
        discount_revision=0,
        tax_rate=values.get("tax_rate") or Decimal("0"),
        discount_periods=values.get("discount_periods"),
        expires_at=values.get("expires_at"),
        owner_id=lead.owner_id if lead else None,
        place_id=values.get("place_id")
        or (lead.installation_place_id if lead else None),
        tax_total=Decimal("0.00"),
        total=Decimal("0.00"),
        notes=values.get("notes"),
        authored_by_kind="staff",
        authored_by_opaque_id=person,
        authored_by_label=_name(ctx, ctx.actor.id),
    )
    ctx.db.add(quote)
    quote.number = give_numbers(
        ctx.db, ctx.tenant_id, cast(Any, Quote.__table__), record_id
    )["number"]
    _ask_coverage(ctx, quote)
    return record_id


def _draft(ctx: ListContext, quote_id: UUID) -> Quote:
    quote = _own(ctx, Quote, quote_id)
    if quote.status != QuoteStatus.DRAFT:
        raise ActionRefused(_LOCKED)
    return quote


def _change_quote(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    quote = _draft(ctx, record_id)
    moved = "place_id" in values and values["place_id"] != quote.place_id
    if "customer_id" in values:
        if values["customer_id"] is not None:
            _own_account(ctx, values["customer_id"])
        elif quote.lead_id is None:
            raise ActionRefused(_FOR_WHOM)
    for name, value in values.items():
        setattr(quote, name, value)
    if moved:
        _ask_coverage(ctx, quote)
    _totals(ctx, quote)
    ctx.db.flush()


def _ask_coverage(ctx: ListContext, quote: Quote) -> None:
    """Where a module answers, anything but a yes leaves the price provisional,
    with the reason."""
    found = (
        None
        if quote.place_id is None
        else coverage.ask(ctx.db, ctx.tenant_id, quote.place_id)
    )
    if found is None or found.reachable == coverage.YES:
        if quote.provisional_reason:
            quote.price_provisional = False
        quote.provisional_reason = None
    else:
        quote.price_provisional = True
        quote.provisional_reason = (found.reason or found.reachable)[:200]


#: Where billing is composed: ``(db, tenant_id, price without VAT, currency, day,
#: customer_id) -> VAT`` as an invoice of that day would say it; None: tax isn't
#: set up to say.
TAX_OF: Final[list[Callable[..., Decimal | None]]] = []


def _totals(ctx: ListContext, quote: Quote) -> None:
    try:
        service._recalculate(quote)
    except ValueError:
        raise ActionRefused(_VAT) from None
    if quote.tax_by_hand or not TAX_OF or not quote.lines:
        return
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    prices = [line.amount - line.tax_amount for line in quote.lines]
    taxes = [
        TAX_OF[0](
            ctx.db,
            ctx.tenant_id,
            price,
            quote.currency,
            day,
            quote.customer_id,
        )
        for price in prices
    ]
    if None in taxes:
        return  # tax isn't set up: the quote's own rate stands
    for line, price, tax in zip(quote.lines, prices, taxes, strict=True):
        line.tax_amount = tax
        line.amount = price + tax
    quote.tax_total = sum((tax for tax in taxes if tax is not None), Decimal("0.00"))
    quote.total = sum(prices, Decimal("0.00")) + quote.tax_total


def _make_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    quote = _draft(ctx, values["quote_id"])
    if not values.get("line_kind"):
        raise ActionRefused(_KIND)
    line = QuoteLine(
        line_kind=str(values["line_kind"]),
        catalogue_ref=values.get("catalogue_ref"),
        id=record_id,
        tenant_id=ctx.tenant_id,
        quote=quote,
        position=values["position"],
        for_line=values.get("for_line"),
        description=values["description"],
        quantity=values["quantity"],
        unit_price=values["unit_price"],
        gross_amount=Decimal("0.00"),
        discount_amount=Decimal("0.00"),
        tax_amount=Decimal("0.00"),
        amount=Decimal("0.00"),
    )
    ctx.db.add(line)
    _totals(ctx, quote)
    return record_id


_PLAN_NOT_SOLD: Final = T(
    "sales.quote.plan_not_sold",
    "This plan is not sold to this customer or at this place in the quote's currency",
)
#: How a line names the published version whose price it took.


def _plan_choices(ctx: ListContext) -> list[tuple[str, str]]:
    return handover.staff_plans(ctx.db, ctx.tenant_id)


def _add_plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A line of a plan, at its price of today: the line keeps it."""
    ctx.db.scalar(select(Quote.id).where(Quote.id == record_id).with_for_update())
    quote = _draft(ctx, record_id)
    count = Decimal(str(values.get("quantity") or "1"))
    reference = str(values.get("plan") or "")
    found = handover.for_line(
        ctx.db,
        ctx.tenant_id,
        reference,
        quote.currency,
        quote.customer_id,
        quote.place_id,
    )
    if found is None or count < 1 or count != int(count):
        raise ActionRefused(_PLAN_NOT_SOLD)
    name, price, version = found
    last = ctx.db.scalar(
        select(func.max(QuoteLine.position)).where(
            QuoteLine.tenant_id == ctx.tenant_id, QuoteLine.quote_id == quote.id
        )
    )
    ctx.db.add(
        QuoteLine(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            quote=quote,
            position=(last or 0) + 1,
            line_kind=LineKind.RUNNING_SERVICE.value,
            catalogue_ref=reference,
            pricing_snapshot_ref=f"{PRICE_VERSION}{version}",
            description=name,
            quantity=count,
            unit_price=price,
            gross_amount=Decimal("0.00"),
            discount_amount=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            amount=Decimal("0.00"),
        )
    )
    _totals(ctx, quote)
    ctx.db.flush()


_ITEM_NOT_SOLD: Final = T(
    "sales.quote.item_not_sold",
    "Choose an item that is kept in stock and still used, a whole quantity and a price",
)


def _goods_choices(ctx: ListContext) -> list[tuple[str, str]]:
    return handover.staff_goods(ctx.db, ctx.tenant_id)


def _add_item(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A line of goods kept in stock, at the price staff type: the line names the
    item, so whoever keeps it holds it for the order."""
    ctx.db.scalar(select(Quote.id).where(Quote.id == record_id).with_for_update())
    quote = _draft(ctx, record_id)
    reference = str(values.get("item") or "")
    name = handover.goods_name(ctx.db, ctx.tenant_id, reference)
    try:
        count = Decimal(str(values.get("quantity") or "1"))
        price = Decimal(str(values.get("price") or ""))
    except InvalidOperation:
        raise ActionRefused(_ITEM_NOT_SOLD) from None
    if name is None or count < 1 or count != int(count) or price < 0:
        raise ActionRefused(_ITEM_NOT_SOLD)
    last = ctx.db.scalar(
        select(func.max(QuoteLine.position)).where(
            QuoteLine.tenant_id == ctx.tenant_id, QuoteLine.quote_id == quote.id
        )
    )
    ctx.db.add(
        QuoteLine(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            quote=quote,
            position=(last or 0) + 1,
            line_kind=LineKind.OTHER.value,
            catalogue_ref=reference,
            description=name,
            quantity=count,
            unit_price=price,
            gross_amount=Decimal("0.00"),
            discount_amount=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            amount=Decimal("0.00"),
        )
    )
    _totals(ctx, quote)
    ctx.db.flush()


def _quote_draft(row: Mapping[str, Any]) -> bool:
    held = row.get("status")
    return str(getattr(held, "value", held)) == QuoteStatus.DRAFT.value


def _change_line(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    line = _own(ctx, QuoteLine, record_id)
    quote = _draft(ctx, line.quote_id)
    if "unit_price" in values:
        # a price staff set is no longer an estimate
        quote.price_provisional = False
        quote.provisional_reason = None
    for name, value in values.items():
        setattr(line, name, value)
    _totals(ctx, quote)


def _stage_names(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(Lead.id, PipelineStage.name)
        .join(
            PipelineStage,
            (PipelineStage.tenant_id == Lead.tenant_id)
            & (PipelineStage.id == Lead.stage_id),
        )
        .where(Lead.tenant_id == scope.tenant_id, Lead.id.in_(ids))
    )
    return dict(rows.all())


def _moment(ctx: ListContext, lead_id: UUID, moment: str, **more: Any) -> None:
    if moment == moments.CONTACTED:
        # an answer already sent from the Inbox came first
        answered.note(ctx.db, ctx.tenant_id, lead_id)
    moments.note(
        ctx.db,
        tenant_id=ctx.tenant_id,
        lead_id=lead_id,
        moment=moment,
        at=ctx.now,
        by_id=None if ctx.actor is None else ctx.actor.id,
        **more,
    )


def give_to(ctx: ListContext, record_id: UUID, owner: UUID) -> None:
    """The lead becomes this person's: for another module's handover."""
    _give(ctx, record_id, {"owner": owner})


def _give(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    lead = _own(ctx, Lead, record_id)
    if lead.status not in _OPEN or not values.get("owner"):
        raise ActionRefused(_NOT_NOW)
    lead.owner_id = UUID(str(values["owner"]))
    ctx.db.flush()
    _moment(ctx, lead.id, moments.GIVEN, person_id=lead.owner_id)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="sales.lead.give",
        entity_type="sales.lead",
        entity_id=str(lead.id),
        details={"owner": str(lead.owner_id)},
    )


_NOT_ASKED: Final = T(
    "sales.lead.make_customer.off", "New customers from enquiries are switched off"
)
_LOOKS_HELD: Final = T(
    "sales.lead.make_customer.double",
    "Somebody else has this e-mail or phone. Merge the two, or tick 'Somebody else'",
)
_CUSTOMER_ALREADY: Final = T(
    "sales.lead.make_customer.already", "They are a customer already"
)


def _asks_accounts(ctx: ListContext) -> bool:
    return bool(resolve(ctx.db, CUSTOMER_REQUESTS, tenant_id=ctx.tenant_id))


def _make_customer(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """The request of an open lead to become a customer is accepted."""
    if not _asks_accounts(ctx):
        raise ActionRefused(_NOT_ASKED)
    lead = ctx.db.scalar(
        select(Lead)
        .where(Lead.tenant_id == ctx.tenant_id, Lead.id == record_id)
        .with_for_update()
    )
    if lead is None or lead.status not in _OPEN or lead.party_id is None:
        raise ActionRefused(_NOT_NOW)
    seen = accounts_seen(ctx.tenant_id).subquery()
    if ctx.db.scalar(
        select(seen.c.id).where(seen.c.party_id == lead.party_id).limit(1)
    ):
        raise ActionRefused(_CUSTOMER_ALREADY)
    if not values.get("somebody_else") and _reached_elsewhere(ctx, lead.party_id):
        raise ActionRefused(_LOOKS_HELD)
    account = service.KernelCustomers().customer_for(
        ctx.db, tenant_id=ctx.tenant_id, party_id=lead.party_id, actor=ctx.actor.id
    )
    service.keep_source(ctx.db, lead, account, ctx.actor.id)
    service.carry_address(ctx.db, lead, account, ctx.actor.id)
    ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="sales.lead.made_customer",
        entity_type="sales.lead",
        entity_id=str(lead.id),
        details={"customer": str(account)},
    )


def _unowned(scope: Any, value: str) -> Any:
    if value != "yes":
        raise ValueError(value)
    return select(Lead.id).where(
        Lead.tenant_id == scope.tenant_id,
        Lead.owner_id.is_(None),
        Lead.status == LeadStatus.NEW.value,
    )


_BY_CUSTOMER: Final = FilterSpec(
    "customer",
    T("sales.filter.customer", "Customer"),
    common=False,
    record="customer",
)


def _leads_of(scope: Any, customer: str) -> Any:
    """The leads of the customer's person or company."""
    return select(Lead.id).where(
        Lead.tenant_id == scope.tenant_id,
        Lead.party_id.in_(_people_of(scope, customer)),
    )


#: Given by the composition with Projects: ``make(ctx, lead, what, on)`` the
#: task's id, and ``state(db, tenant_id, task_ids)``.
FOLLOW_UPS: list[Any] = []
_OPEN_ALREADY: Final = T(
    "sales.follow_up.open", "Finish the open follow-up first: it is in Tasks"
)
_CANNOT_SEE: Final = T(
    "sales.follow_up.cannot_see",
    "Whoever has this lead can't open staff pages: give the lead to somebody who can.",
)
_FOLLOW_NEEDS: Final = T("sales.follow_up.needs", "Say what to do and on which day")


def _follow_up_state(db: Any, tenant_id: UUID, ids: Any) -> dict[Any, Any]:
    held = dict(
        db.execute(
            select(Lead.id, Lead.follow_up_task_id).where(
                Lead.tenant_id == tenant_id,
                Lead.id.in_(ids),
                Lead.follow_up_task_id.is_not(None),
            )
        ).all()
    )
    if not FOLLOW_UPS:
        return {}
    said = FOLLOW_UPS[0].state(db, tenant_id, list(held.values()))
    return {lead: said[task] for lead, task in held.items() if task in said}


def _follow_up_words(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        lead: state[0]
        for lead, state in _follow_up_state(db, scope.tenant_id, ids).items()
    }


def _follow_up(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    lead = _own(ctx, Lead, record_id)
    what = str(values.get("what") or "").strip()
    on = values.get("on")
    if lead.status not in _OPEN or not FOLLOW_UPS:
        raise ActionRefused(_NOT_NOW)
    if not what or not on:
        raise ActionRefused(_FOLLOW_NEEDS)
    held = _follow_up_state(ctx.db, ctx.tenant_id, [record_id]).get(record_id)
    if held is not None and held[1]:
        raise ActionRefused(_OPEN_ALREADY)
    if not FOLLOW_UPS[0].can_see(ctx, lead.owner_id or ctx.actor.id):
        raise ActionRefused(_CANNOT_SEE)
    day_ = date.fromisoformat(on) if isinstance(on, str) else on
    lead.follow_up_task_id = FOLLOW_UPS[0].make(ctx, lead, what, day_)
    ctx.db.flush()
    _moment(
        ctx,
        lead.id,
        moments.FOLLOW_UP_DUE,
        person_id=lead.owner_id or ctx.actor.id,
        about_id=lead.follow_up_task_id,
        due_on=day_,
    )


def _in_touch(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    lead = _own(ctx, Lead, record_id)
    if lead.status not in _OPEN:
        raise ActionRefused(_NOT_NOW)
    lead.last_contact_at = ctx.now
    ctx.db.flush()
    _moment(ctx, lead.id, moments.CONTACTED)


def _touched(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    """A step on a lead, or its quote sent, is being in touch."""
    lead_id = None
    if model is Lead and code in (
        "contacted",
        "qualified",
        "proposal",
        "negotiation",
        "reopen",
    ):
        lead_id = record_id
    elif model is Quote and code == "send":
        quote = ctx.db.get(Quote, record_id)
        lead_id = quote.lead_id if quote is not None else None
    lead = ctx.db.get(Lead, lead_id) if lead_id is not None else None
    if lead is not None and lead.tenant_id == ctx.tenant_id:
        lead.last_contact_at = ctx.now
        ctx.db.flush()
        # a step a job followed is nobody's contact
        if ctx.actor is not None:
            _moment(ctx, lead.id, moments.CONTACTED)


record_actions.after_action(_touched)


def _customer_reach(tenant_id: UUID) -> Any:
    """``(person, customer's name)`` of everyone who is a customer or is written
    to for one: customers' own answer, with the account's name. The one rule for
    every place that asks."""
    reached = people_reached(tenant_id).subquery()
    seen = accounts_seen(tenant_id).subquery()
    return (
        select(reached.c.person_id.label("person"), seen.c.name)
        .join(seen, seen.c.id == reached.c.account_id)
        .distinct()
        .subquery()
    )


def customer_people(tenant_id: UUID) -> Any:
    """The persons of ``_customer_reach``, for an ``in_``."""
    return select(_customer_reach(tenant_id).c.person)


def _same_value(tenant_id: UUID) -> Any:
    """``mine, theirs``: two people reached at one e-mail or number, ended and
    claimed ones too."""
    mine = ways_seen(tenant_id, ended=True).subquery()
    theirs = ways_seen(tenant_id, ended=True).subquery()
    return (
        select(mine.c.party_id.label("mine"), theirs.c.party_id.label("theirs"))
        .join_from(
            mine,
            theirs,
            (theirs.c.value == mine.c.value) & (theirs.c.party_id != mine.c.party_id),
        )
        .subquery()
    )


def _looks_like(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The customers reached at an address a lead's person or enquiry gave; for
    a person who may see customers."""
    if not viewer.holds("customers.read"):
        return {}
    same = _same_value(scope.tenant_id)
    customer = _customer_reach(scope.tenant_id)
    found: dict[Any, set[str]] = {}
    for lead_id, name in db.execute(
        select(Lead.id, customer.c.name)
        .join(same, same.c.mine == Lead.party_id)
        .join(customer, customer.c.person == same.c.theirs)
        .where(Lead.tenant_id == scope.tenant_id, Lead.id.in_(ids))
    ):
        found.setdefault(lead_id, set()).add(name)
    return {key: ", ".join(sorted(names)[:3]) for key, names in found.items()}


def _stopped_since(
    db: Any, tenant_id: UUID, reach: list[tuple[str, str]], since: datetime
) -> bool:
    """A stop pressed in a message after ``since``, from one of these."""
    for channel, value in reach:
        name = normalize_channel("sms" if channel == "phone" else channel)
        found = db.scalar(
            select(CommunicationSuppression.id)
            .where(
                CommunicationSuppression.tenant_id == tenant_id,
                CommunicationSuppression.channel == name,
                CommunicationSuppression.address == normalize_address(name, value),
                CommunicationSuppression.created_at > since,
            )
            .limit(1)
        )
        if found is not None:
            return True
    return False


def in_use_on(
    db: Session, tenant_id: UUID, party_id: UUID, channel: str, address: str
) -> bool:
    """The address is still in use on this person: on the row of this channel,
    or for a number with no such row, on the phone row. One that staff
    corrected, ended or moved since is not brought back by a press (D-1639)."""
    kinds = (channel,) if channel == "email" else (channel, "phone")
    rows = db.scalars(
        select(PartyContactPoint).where(
            PartyContactPoint.tenant_id == tenant_id,
            PartyContactPoint.party_id == party_id,
            PartyContactPoint.channel_type.in_(kinds),
            PartyContactPoint.normalized_value == normalised(channel, address),
        )
    ).all()
    of_channel = [one for one in rows if one.channel_type == channel]
    return any(one.is_active for one in of_channel or rows)


def _not_in_use(
    db: Any,
    tenant_id: UUID,
    party_id: UUID,
    email: str | None,
    phone: str | None,
    channels: str,
) -> str:
    """Why nobody can be asked: what of the entry is not on the lead's person, in
    words that name no address and nobody else. ``channels``: those asked about
    or waiting, comma separated."""
    numbers = [c for c in channels.split(",") if c and c != "email"] or ["phone"]
    gone = []
    if email and not in_use_on(db, tenant_id, party_id, "email", email):
        gone.append("the e-mail address")
    if phone and not any(
        in_use_on(db, tenant_id, party_id, channel, phone)
        for channel in dict.fromkeys(numbers)
    ):
        gone.append("the phone number")
    if not gone:
        return ""
    verb = "are" if len(gone) > 1 else "is"
    return f"{' and '.join(gone)} {verb} not in use on this person's page"


def _said_yes(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """A yes typed on a public or platform form that doesn't count: not confirmed
    (a customer's address, one with an earlier no, or one not in use on the
    lead's person), or withdrawn since. It stays the person's word on the
    lead."""
    found: dict[Any, str] = {}
    for lead_id, party_id, email, phone, at, asked, waiting in db.execute(
        select(
            LeadEnquiry.lead_id,
            Lead.party_id,
            LeadEnquiry.email,
            LeadEnquiry.phone,
            LeadEnquiry.received_at,
            LeadEnquiry.yes_asked_channel,
            LeadEnquiry.yes_waiting,
        )
        .join(
            Lead,
            (Lead.tenant_id == LeadEnquiry.tenant_id)
            & (Lead.id == LeadEnquiry.lead_id),
        )
        .where(
            LeadEnquiry.tenant_id == scope.tenant_id,
            LeadEnquiry.lead_id.in_(ids),
            LeadEnquiry.method.in_(("form", "lead_form")),
            LeadEnquiry.consent_how.is_not(None),
        )
        .order_by(LeadEnquiry.received_at)
    ):
        # a number's yes may be for any channel that sends to it
        reach = [
            (c, v)
            for c, v in (
                ("email", email),
                ("phone", phone),
                ("sms", phone),
                ("whatsapp", phone),
            )
            if v
        ]
        if any(agreed_to_marketing(db, scope.tenant_id, c, v) for c, v in reach):
            continue
        since = any(
            withdrew_marketing(db, scope.tenant_id, c, v, at) for c, v in reach
        ) or _stopped_since(db, scope.tenant_id, reach, at)
        word = "withdrawn" if since else "not confirmed"
        channels = f"{asked or ''},{waiting or ''}"
        if not since and (
            why := _not_in_use(db, scope.tenant_id, party_id, email, phone, channels)
        ):
            word = f"{word}: {why}"
        found[lead_id] = (
            f"Said yes on the form, "
            f"{company_day(db, scope.tenant_id, at):%Y-%m-%d}; {word}"
        )
    return found


def _looks_like_column() -> Any:
    made = computed("looks_like", "Looks like", _looks_like)
    return replace(
        made,
        column=replace(made.column, private=True, permission="customers.read"),
    )


def _maybe_same(db: Any, scope: Any, ids: Any, _viewer: Any) -> dict[Any, str]:
    """Who else, not a customer, is reached at a lead's person's e-mail or
    phone, by name."""
    of = dict(
        db.execute(
            select(Lead.id, Lead.party_id).where(
                Lead.tenant_id == scope.tenant_id,
                Lead.id.in_(ids),
                Lead.party_id.is_not(None),
            )
        )
        .tuples()
        .all()
    )
    same = _same_value(scope.tenant_id)
    found: dict[UUID, set[str]] = {}
    for party, name in db.execute(
        select(same.c.mine, Party.display_name)
        .join_from(
            same,
            Party,
            (Party.tenant_id == scope.tenant_id) & (Party.id == same.c.theirs),
        )
        .where(
            same.c.mine.in_(of.values()),
            # a customer's name is told only by "Looks like", by its own right
            same.c.theirs.not_in(customer_people(scope.tenant_id)),
        )
    ):
        found.setdefault(party, set()).add(name)
    return {
        row: ", ".join(sorted(found.get(party, ()))[:3]) for row, party in of.items()
    }


def _reached_elsewhere(
    ctx: ListContext, party_id: UUID | None, *, unused_too: bool = True
) -> bool:
    """Whether anybody else, a customer too, is reached at this person's e-mail
    or phone. Says nobody's name."""
    if party_id is None:
        return False
    same = _same_value(ctx.tenant_id)
    found = ctx.db.scalar(
        select(same.c.theirs)
        .where(
            same.c.mine == party_id,
            true()
            if unused_too
            else same.c.theirs.not_in(doubles.never_used(ctx.tenant_id)),
        )
        .limit(1)
    )
    return found is not None


def _same_person(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Staff say who it is; the lead is theirs from then on."""
    lead = _own(ctx, Lead, record_id)
    if lead.status in (LeadStatus.WON, LeadStatus.LOST):
        raise ActionRefused(_NOT_NOW)
    party_id = UUID(str(values.get("who")))
    label = _name(ctx, party_id)
    lead.party_id = party_id
    lead.subject_opaque_id = str(party_id)
    lead.subject_label = lead.title = label
    ctx.db.flush()


LEAD: Final = resource(
    cast(Any, Lead),
    create=_make_lead,
    change=_change_lead,
    asks_rights=lambda: ("sales.quote.reject",),
    refusals=_REFUSALS,
    computed=(
        computed("stage_name", "Stage", _stage_names),
        computed("follow_up_said", "Planned", _follow_up_words),
        computed("maybe_same", "Same address as", _maybe_same),
        _looks_like_column(),
        computed("said_yes", "Marketing yes not counted", _said_yes),
    ),
    actions=(
        record_action(
            "make_customer",
            T("sales.lead.make_customer", "Make them a customer"),
            ("sales.lead.change", "customers.manage"),
            _make_customer,
            confirm=T(
                "sales.lead.make_customer.effect",
                "A customer account is opened for this person or company",
            ),
            ask=(
                ActionField(
                    "somebody_else",
                    T("sales.lead.make_customer.other", "Somebody else"),
                    kind="checkbox",
                ),
            ),
            refusals=(_NOT_NOW, _NOT_ASKED, _CUSTOMER_ALREADY, _LOOKS_HELD),
            when=_asks_accounts,
        ),
        record_action(
            "same_person",
            T("sales.lead.same_person", "It is the same person as"),
            "sales.lead.change",
            _same_person,
            ask=(
                ActionField(
                    "who",
                    T("sales.lead.same_person.who", "Who"),
                    kind="record",
                    record="party",
                    required=True,
                ),
            ),
            refusals=(_NOT_NOW,),
        ),
        record_action(
            "follow_up",
            T("sales.lead.follow_up", "Plan a follow-up"),
            "sales.lead.change",
            _follow_up,
            ask=(
                ActionField(
                    "what",
                    T("sales.lead.follow_up.what", "What to do"),
                    required=True,
                    max_length=150,
                ),
                ActionField(
                    "on",
                    T("sales.lead.follow_up.on", "On"),
                    kind="date",
                    required=True,
                ),
            ),
            refusals=(_NOT_NOW, _OPEN_ALREADY, _FOLLOW_NEEDS, _CANNOT_SEE),
            when=lambda ctx: bool(FOLLOW_UPS),
        ),
        record_action(
            "in_touch",
            T("sales.lead.in_touch", "Spoke with them"),
            "sales.lead.change",
            _in_touch,
            confirm=T("sales.lead.in_touch.effect", "Keeps today as the last contact"),
            refusals=(_NOT_NOW,),
        ),
        record_action(
            "give",
            T("sales.lead.give", "Give to"),
            "sales.lead.give",
            _give,
            ask=(
                ActionField(
                    "owner",
                    T("sales.lead.give.owner", "Who"),
                    kind="record",
                    record="party",
                    required=True,
                ),
            ),
            refusals=(_NOT_NOW,),
            bulk=True,
            confirm=T("sales.lead.give.effect", "These leads become this person's"),
        ),
    ),
    saved_filters=(among("unowned", _unowned), among("customer", _leads_of)),
    filter_words=(
        _BY_CUSTOMER,
        FilterSpec(
            "unowned",
            T("sales.filter.unowned", "Without owner"),
            options=(("yes", T("sales.filter.unowned.yes", "New, without owner")),),
            kind="choice",
            common=False,
        ),
    ),
    tabs=(
        TabSpec(
            "unowned",
            T("sales.tab.unowned", "New, without owner"),
            {"unowned": "yes"},
        ),
    ),
)
PIPELINE: Final = resource(
    cast(Any, Pipeline), lines=(resource(cast(Any, PipelineStage)),)
)


def _people_of(scope: Any, customer: str) -> Any:
    seen = accounts_seen(scope.tenant_id).subquery()
    return select(seen.c.party_id).where(seen.c.id == UUID(customer))


def _quotes_of(scope: Any, customer: str) -> Any:
    """Quotes made for the customer, or for a lead of their person or company."""
    return (
        select(Quote.id)
        .outerjoin(
            Lead, (Lead.tenant_id == Quote.tenant_id) & (Lead.id == Quote.lead_id)
        )
        .where(
            Quote.tenant_id == scope.tenant_id,
            or_(
                Quote.customer_id == UUID(customer),
                Lead.party_id.in_(_people_of(scope, customer)),
            ),
        )
    )


def _orders_of(scope: Any, customer: str) -> Any:
    return select(SalesOrder.id).where(
        SalesOrder.tenant_id == scope.tenant_id,
        SalesOrder.customer_ref == UUID(customer),
    )


_NO_DISCOUNT: Final = T(
    "sales.no_discount",
    "Give a discount the draft quote allows: at most 100 percent or its subtotal",
)


def _discount(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The module's own command, so each change is kept with who and why."""
    quote = _own(ctx, Quote, record_id)
    chosen = str(values.get("how") or "")
    reason = str(values.get("why") or "").strip()
    try:
        if not reason:
            raise ValueError("a discount says why")
        given = (
            None
            if chosen == "none"
            else DiscountInput(
                DiscountType(chosen), Decimal(str(values.get("worth"))), reason
            )
        )
        service.change_quote_discount(
            ctx.db,
            ChangeQuoteDiscountCommand(
                ctx.tenant_id,
                uuid4(),
                record_id,
                SalesActorRef("staff", str(ctx.actor.id)),
                quote.discount_revision,
                given,
            ),
            actor_port=_People(ctx),
            clock=_Now(),
        )
    except (InvalidSalesTransition, SalesConflict, ValueError, InvalidOperation):
        raise ActionRefused(_NO_DISCOUNT) from None
    _totals(ctx, quote)  # the command works VAT out by the quote's own rate
    ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="sales.quote.discount",
        entity_type="sales.quote",
        entity_id=str(record_id),
        details={"discount_type": chosen, "reason": reason},
    )


#: Filled by the composition that sends quotes; empty without it.
DELIVERY_SAID: Final[list[Callable[[Any, UUID, Any], dict[Any, str]]]] = []


#: Filled with `papers`: where each open quote goes, and whether it's confirmed.
GOES_TO: Final[list[Callable[[Any, UUID, Any], dict[Any, str]]]] = []


def _goes_to(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """For who sends quotes: seen before "Send" is pressed."""
    if not GOES_TO or not viewer.holds("sales.quote.send"):
        return {}
    return GOES_TO[0](db, scope.tenant_id, ids)


def _notes_of(db: Any, tenant_id: UUID, quote: Quote) -> list[str]:
    return handover.line_notes(
        db,
        tenant_id,
        quote.lines,
        quote.currency,
        quote.customer_id,
        quote.place_id,
    )


def _plan_check(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """For staff, before they send a quote or record that it was agreed."""
    staff = ("sales.quote.send", "sales.quote.accept")
    if not handover.sells_plans() or not any(viewer.holds(right) for right in staff):
        return {}
    said = {}
    for quote in db.scalars(
        select(Quote).where(
            Quote.tenant_id == scope.tenant_id,
            Quote.id.in_(list(ids)),
            Quote.status.in_((QuoteStatus.DRAFT.value, QuoteStatus.SENT.value)),
        )
    ):
        if notes := _notes_of(db, scope.tenant_id, quote):
            said[quote.id] = ". ".join(notes)
    return said


def _delivery(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return DELIVERY_SAID[0](db, scope.tenant_id, ids) if DELIVERY_SAID else {}


def _quotes_closed(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return QUOTES_CLOSED[0](db, scope.tenant_id, ids) if QUOTES_CLOSED else {}


def _reopen_account(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _own(ctx, Quote, record_id)
    REOPEN_ACCOUNT[0](ctx, record_id)


_NOT_REVISABLE: Final = T(
    "sales.quote.revise.no", "Only a rejected or expired quote is offered again"
)


def _revise(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A new draft with the old one's lines. A discount and a typed VAT are not
    carried: each has its own right. The old quote stays as it ended."""
    old = _own(ctx, Quote, record_id)
    if old.status not in (QuoteStatus.REJECTED, QuoteStatus.EXPIRED):
        raise ActionRefused(_NOT_REVISABLE)
    new_id = uuid4()
    _make_quote(
        ctx,
        new_id,
        {
            "lead_id": old.lead_id,
            "customer_id": None if old.lead_id else old.customer_id,
            "currency": old.currency,
            "tax_rate": old.tax_rate,
            "discount_periods": old.discount_periods,
            "place_id": old.place_id,
            "notes": old.notes,
        },
    )
    if old.lead_id:  # whom staff chose, or left open, stays
        _own(ctx, Quote, new_id).customer_id = old.customer_id
    for line in sorted(old.lines, key=lambda one: one.position):
        _make_line(
            ctx,
            uuid4(),
            {
                "quote_id": new_id,
                "line_kind": line.line_kind,
                "position": line.position,
                "for_line": line.for_line,
                "description": line.description,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "catalogue_ref": line.catalogue_ref,
            },
        )


QUOTE: Final = resource(
    cast(Any, Quote),
    # billing's right, looked up only where the button can be offered
    asks_rights=lambda: ("billing.account.reopen",) if REOPEN_ACCOUNT else (),
    sections=(
        EntriesSection(
            "doubles",
            T("sales.quote.doubles", "May already be a customer"),
            doubles.section,
            read="sales.quote.read",
        ),
    ),
    saved_filters=(among("customer", _quotes_of),),
    computed=(
        computed("goes_to", "Goes to", _goes_to),
        computed("plan_check", "Check before sending", _plan_check),
        computed("delivery", "Sent message", _delivery),
        computed("account", "Billing account", _quotes_closed),
        computed("accepting", "To accept", _how_to_accept),
    ),
    actions=(
        # billing's own right, asked here: plain sales declares none of billing's
        record_action(
            "reopen_account",
            T("sales.quote.reopen_account", "Reopen"),
            "sales.quote.read",
            _reopen_account,
            confirm=T(
                "sales.quote.reopen_account.effect",
                "The customer's closed billing account is opened again and the "
                "accepted quote goes on",
            ),
            applies_to=lambda row: bool(row.get("account")),
            when=lambda ctx: bool(REOPEN_ACCOUNT) and ctx.can("billing.account.reopen"),
        ),
        record_action(
            "accept_link",
            T("sales.quote.accept_link", "Make a link to accept"),
            "sales.quote.send",
            _accept_link,
            confirm=T(
                "sales.quote.accept_link.effect",
                "A link the customer accepts this quote with; it is shown once",
            ),
            refusals=(_NOT_NOW, NO_APP_ADDRESS, NO_ACCEPT_LINK),
            when=lambda ctx: bool(MAKE_ACCEPT_LINK),
        ),
        record_action(
            "send_link_again",
            T("sales.quote.send_link_again", "Send the accept link again"),
            "sales.quote.send",
            _send_link_again,
            confirm=T(
                "sales.quote.send_link_again.effect",
                "A new link to accept is e-mailed to the customer. It is not shown "
                "here, and the links sent earlier stop working",
            ),
            refusals=(_NOT_NOW, LINK_NOT_YET, LINK_TOO_OFTEN, LINK_NOT_SENT),
            applies_to=_quote_sent,
            when=lambda ctx: bool(SEND_LINK_AGAIN) and SEND_LINK_AGAIN[0][0](ctx),
        ),
        record_action(
            "add_plan",
            T("sales.quote.add_plan", "Add a plan"),
            "sales.quote_line.change",
            _add_plan,
            ask=(
                ActionField(
                    "plan",
                    T("sales.quote.add_plan.plan", "Plan"),
                    kind="select",
                    options=_plan_choices,
                    required=True,
                ),
                ActionField(
                    "quantity",
                    T("sales.quote.add_plan.quantity", "Quantity"),
                    kind="number",
                    value_type="integer",
                    min_value=1,
                    default="1",
                    required=True,
                ),
            ),
            refusals=(_PLAN_NOT_SOLD, _LOCKED, _VAT),
            applies_to=_quote_draft,
            when=lambda ctx: handover.sells_plans(),
        ),
        record_action(
            "add_item",
            T("sales.quote.add_item", "Add an item"),
            "sales.quote_line.change",
            _add_item,
            ask=(
                ActionField(
                    "item",
                    T("sales.quote.add_item.item", "Item"),
                    kind="select",
                    options=_goods_choices,
                    required=True,
                ),
                ActionField(
                    "quantity",
                    T("sales.quote.add_item.quantity", "Quantity"),
                    kind="number",
                    value_type="integer",
                    min_value=1,
                    default="1",
                    required=True,
                ),
                ActionField(
                    "price",
                    T("sales.quote.add_item.price", "Price each"),
                    kind="number",
                    min_value=0,
                    required=True,
                ),
            ),
            refusals=(_ITEM_NOT_SOLD, _LOCKED, _VAT),
            applies_to=_quote_draft,
            when=lambda ctx: handover.sells_goods(),
        ),
        record_action(
            "discount",
            T("sales.quote.discount", "Discount"),
            "sales.quote.discount",
            _discount,
            ask=(
                ActionField(
                    "how",
                    T("sales.discount.type", "Kind of discount"),
                    kind="select",
                    required=True,
                    options=(
                        ("percentage", T("sales.discount.percentage", "Percent")),
                        ("fixed_amount", T("sales.discount.fixed", "Amount")),
                        ("none", T("sales.discount.none", "No discount")),
                    ),
                ),
                ActionField("worth", T("sales.discount.value", "Value"), kind="number"),
                ActionField(
                    "why",
                    T("sales.discount.reason", "Why"),
                    kind="textarea",
                    required=True,
                    max_length=500,
                ),
            ),
            refusals=(_NO_DISCOUNT,),
        ),
        record_action(
            "revise",
            T("sales.quote.revise", "Offer again"),
            "sales.quote.change",
            _revise,
            confirm=T(
                "sales.quote.revise.effect",
                "A new draft quote with the same lines is made. No discount or "
                "typed VAT is carried over",
            ),
            refusals=(_NOT_REVISABLE, _KIND, _FOR_WHOM, _CURRENCY),
        ),
    ),
    filter_words=(
        _BY_CUSTOMER,
        # the lead's page lists and starts quotes by this
        FilterSpec(
            "lead_id",
            T("sales.filter.lead", "Lead"),
            common=False,
            record="lead",
        ),
    ),
    lines=(resource(cast(Any, QuoteLine), create=_make_line, change=_change_line),),
    create=_make_quote,
    change=_change_quote,
    refusals=_REFUSALS,
)
#: Filled by the composition with billing; empty without it.
MONEY_SAID: Final[list[Callable[[Any, UUID, SalesOrder], str]]] = []


def _orders(db: Any, scope: Any, ids: Any) -> list[SalesOrder]:
    return list(
        db.scalars(
            select(SalesOrder).where(
                SalesOrder.tenant_id == scope.tenant_id, SalesOrder.id.in_(ids)
            )
        )
    )


def _waits_for(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {order.id: paid.waits_said(db, order) for order in _orders(db, scope, ids)}


def _how_to_pay(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The company's words, unless a pay link is being sent."""
    if link_on(db, scope.tenant_id, "sales_pay_link"):
        return {}
    words = resolve(db, ORDER_HOW_TO_PAY, tenant_id=scope.tenant_id)
    return {
        order.id: words if order.status == "waiting_payment" else ""
        for order in _orders(db, scope, ids)
    }


#: ``(db, tenant_id, order, day) -> ((line, VAT of that day), ...)`` for the lines
#: still to be invoiced whose VAT differs from what was agreed.
TAX_CHANGES: Final[list[Callable[..., list[tuple[SalesOrderLine, Decimal]]]]] = []


def _tax_state(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What the hourly check kept; a list asks tax nothing."""
    words = {"raised": str(TAX_CHANGED), "treatment": str(TAX_TREATMENT)}
    return {
        order.id: words[order.tax_waits]
        for order in _orders(db, scope, ids)
        if order.tax_waits in words and order.status in ("waiting_payment", "confirmed")
    }


def write_tax(
    order: SalesOrder, changes: Sequence[tuple[SalesOrderLine, Decimal]]
) -> None:
    """Only the VAT and the totals that hold it move, never a price."""
    for line, tax in changes:
        more = tax - line.tax_amount
        line.tax_amount = tax
        line.amount += more
        order.tax_total += more
        order.total += more
    order.tax_waits = None


#: ``(db, tenant_id, order)``: tells the customer a total that changed.
TOTAL_CHANGED: Final[list[Callable[..., None]]] = []


def _tax_says(ctx: Any, record_id: Any, _values: Any) -> Worked:
    """Old and new VAT and total, before anybody presses."""
    order = ctx.db.get(SalesOrder, UUID(str(record_id)))
    if order is None or order.tenant_id != ctx.tenant_id or not TAX_CHANGES:
        return Worked()
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    changes = TAX_CHANGES[0](ctx.db, ctx.tenant_id, order, day)
    if not changes:
        return Worked()
    more = sum((tax - line.tax_amount for line, tax in changes), Decimal("0.00"))
    return Worked(
        columns=("", "Now", "New"),
        rows=(
            ("VAT", str(order.tax_total), str(order.tax_total + more)),
            ("Total", str(order.total), str(order.total + more)),
        ),
    )


def _agree_tax(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A person agrees the new total: only the VAT and the totals that hold it
    move, never a price."""
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == record_id)
        .with_for_update()
    )
    why = str(values.get("why") or "").strip()
    if (
        order is None
        or order.status not in ("waiting_payment", "confirmed")
        or not why
        or not TAX_CHANGES
    ):
        raise ActionRefused(_NOT_NOW)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    confirm_worked("agree_tax", str(record_id))
    changes = TAX_CHANGES[0](ctx.db, ctx.tenant_id, order, day)
    if not changes:
        raise ActionRefused(_NOT_NOW)
    rises = sum((tax - line.tax_amount for line, tax in changes), Decimal("0")) > 0
    agreed = str(values.get("agreed_how") or "").strip()
    if rises and not agreed:
        raise ActionRefused(_TAX_ASK)
    before = {"vat": str(order.tax_total), "total": str(order.total)}
    write_tax(order, changes)
    ctx.db.flush()
    for tell in TOTAL_CHANGED:
        tell(ctx.db, ctx.tenant_id, order)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="sales.order.agree_tax",
        entity_type="sales.order",
        entity_id=str(record_id),
        details={
            "why": why,
            **({"agreed_how": agreed} if rises else {}),
            "old": before,
            "new": {"vat": str(order.tax_total), "total": str(order.total)},
        },
    )


def _money_state(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    if not MONEY_SAID:
        return {}
    return {
        order.id: MONEY_SAID[0](db, scope.tenant_id, order)
        for order in _orders(db, scope, ids)
    }


def _work_state(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        order.id: f"Delivered, {company_day(db, scope.tenant_id, order.fulfilled_at)}"
        if order.fulfilled_at
        else work_said(db, scope.tenant_id, order.lines)
        for order in _orders(db, scope, ids)
    }


def _cancelled_total(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        order.id: f"{cancelled_total(order.lines)} {order.currency}"
        for order in _orders(db, scope, ids)
    }


def _left_total(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        order.id: f"{left_total(order)} {order.currency}"
        for order in _orders(db, scope, ids)
    }


def with_sign_in(db: Any, tenant_id: UUID, party_ids: list[UUID]) -> set[UUID]:
    """Those who can sign in as customers: nobody else can sign anything."""
    return set(
        db.scalars(
            select(PortalAccess.party_id).where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.audience == CUSTOMER,
                PortalAccess.is_active.is_(True),
                PortalAccess.party_id.in_(party_ids),
            )
        )
    )


def _signed(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    if not SIGNED:
        return {}
    found = SIGNED[0](db, scope.tenant_id, list(ids))
    seen = accounts_seen(scope.tenant_id).subquery()
    accounts = dict(
        db.execute(
            select(SalesOrder.id, seen.c.party_id)
            .join(seen, seen.c.id == SalesOrder.customer_ref)
            .where(SalesOrder.tenant_id == scope.tenant_id, SalesOrder.id.in_(ids))
        ).all()
    )
    signing = with_sign_in(db, scope.tenant_id, [p for p in accounts.values() if p])
    said: dict[Any, str] = {}
    for order_id in ids:
        if order_id in found:
            said[order_id] = f"Signed {found[order_id]:%d %B %Y}"
        elif accounts.get(order_id) in signing:
            said[order_id] = "Not signed"
        else:
            said[order_id] = "Not signed: the customer has no sign-in"
    return said


def _line_running(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {
        line_id: running_shown(db, scope.tenant_id, line_id, viewer.holds)
        for line_id in ids
    }


def _line_billing(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    lines = db.scalars(
        select(SalesOrderLine).where(
            SalesOrderLine.tenant_id == scope.tenant_id, SalesOrderLine.id.in_(ids)
        )
    )
    return {line.id: billed_said(db, scope.tenant_id, line) for line in lines}


#: An order that is still somebody's business.
_LIVE: Final = ("waiting_payment", "confirmed")


def _waiting(db: Any, tenant_id: UUID) -> Any:
    """Confirmed orders with no account yet."""
    return (
        select(SalesOrder.id)
        .join(
            Lead,
            (Lead.tenant_id == SalesOrder.tenant_id) & (Lead.id == SalesOrder.lead_id),
        )
        .where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.customer_ref.is_(None),
            SalesOrder.status.in_(_LIVE),
        )
    )


def _who_said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    found = db.scalars(_waiting(db, scope.tenant_id).where(SalesOrder.id.in_(ids)))
    words = "Who is this?"
    if link_on(db, scope.tenant_id, "sales_pay_link"):
        words += " The pay link goes to whoever you name."
    return dict.fromkeys(found, words)


def _who_filter(scope: Any, value: str) -> Any:
    if value != "yes":
        raise ValueError(value)
    return _waiting(None, scope.tenant_id)


def _taken_back_filter(scope: Any, value: str) -> Any:
    if value != "yes":
        raise ValueError(value)
    return select(SalesOrder.id).where(
        SalesOrder.tenant_id == scope.tenant_id,
        SalesOrder.status == "waiting_payment",
        SalesOrder.held_by.is_not(None),
    )


def _reseller(point: str) -> Any:
    """What the reseller link gives to one of its points; None where none runs."""
    try:
        return partner(point)
    except (ContributionError, NothingInstalled, ModuleSwitchedOff):
        return None


def _unlinked(tenant_id: UUID, ours: bool | None = None) -> Any:
    if unlinked := _reseller(RESELLER_UNLINKED_POINT):
        return unlinked(tenant_id, ours)
    return select(SalesOrder.id).where(false())


def _unlinked_filter(scope: Any, value: str) -> Any:
    if value not in ("yes", "ours"):
        raise ValueError(value)
    return _unlinked(scope.tenant_id, value == "ours")


def _unlinked_said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    out: dict[Any, str] = {}
    for ours, words in ((False, "Not linked"), (True, "Was ours before the lead")):
        found = _unlinked(scope.tenant_id, ours).where(SalesOrder.id.in_(ids))
        out.update({order_id: words for order_id in db.scalars(found)})
    return out


def _would_see(ctx: Any, record_id: Any, _values: Any) -> Worked:
    would_see = _reseller(RESELLER_WOULD_SEE_POINT)
    if would_see is None:
        return Worked()
    return would_see(ctx, UUID(str(record_id)))


def _link_reseller(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _own(ctx, SalesOrder, record_id)
    confirm_worked("link_reseller", str(record_id))
    partner(RESELLER_LINK_POINT)(ctx, record_id)  # no link: refused


def _tax_filter(scope: Any, value: str) -> Any:
    if value != "yes":
        raise ValueError(value)
    return select(SalesOrder.id).where(
        SalesOrder.tenant_id == scope.tenant_id,
        SalesOrder.status.in_(("waiting_payment", "confirmed")),
        SalesOrder.tax_waits.in_(("raised", "treatment")),
    )


_KNOWN: Final = T("sales.order.who.known", "This order has its customer")
_CHOOSE: Final = T(
    "sales.order.who.choose",
    "Choose the customer. A new one is added under Customers first",
)


def _deliver_anyway(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A confirmed order held for coverage is handed over on a person's word,
    kept with their name."""
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == record_id)
        .with_for_update()
    )
    why = str(values.get("why") or "").strip()
    if (
        order is None
        or order.status != "confirmed"
        or not order.lines_pending
        or order.customer_ref is None
        or not why
        or not (paid.not_served(ctx.db, order) or paid.coverage_unknown(ctx.db, order))
    ):
        raise ActionRefused(_NOT_NOW)
    service.deliver(
        ctx.db,
        order,
        _own(ctx, Quote, order.quote_id),
        now=ctx.now,
        overruled=True,
    )
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="sales.order.deliver_anyway",
        entity_type="sales.order",
        entity_id=str(record_id),
        details={"despite_coverage": why},
    )


def _say_who(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == record_id)
        .with_for_update()
    )
    if order is None or not ctx.db.scalar(
        _waiting(ctx.db, ctx.tenant_id).where(SalesOrder.id == record_id)
    ):
        raise ActionRefused(_KNOWN)
    chosen = values.get("customer")
    if chosen:
        account = _own_account(ctx, UUID(str(chosen)))
    else:
        lead = _own(ctx, Lead, order.lead_id)
        if lead.party_id is None:  # nobody to open an account for
            raise ActionRefused(_CHOOSE)
        account = service.KernelCustomers().customer_for(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=lead.party_id,
            actor=ctx.actor.id,
        )
    order.customer_ref = account
    if OPEN_ACCOUNT:  # before the lines go on: what delivers them looks for it
        if why := OPEN_ACCOUNT[0](ctx, account, order.currency):
            for said in ACCOUNT_CLOSED:
                said(ctx.db, ctx.tenant_id, order.quote_id, why)
    lead = _own(ctx, Lead, order.lead_id)
    service.keep_source(ctx.db, lead, account, ctx.actor.id)
    service.carry_address(ctx.db, lead, account, ctx.actor.id)
    ctx.db.flush()
    for tell in (*CUSTOMER_NAMED, *_sold_to()):
        tell(ctx.db, ctx.tenant_id, order)
    # what was sold goes to whoever delivers it, now that there is a customer
    if order.status != "confirmed":
        return  # still waiting for its payment
    service.deliver(ctx.db, order, _own(ctx, Quote, order.quote_id), now=ctx.now)


ORDER: Final = resource(
    cast(Any, SalesOrder),
    # reseller management's right, looked up only where the link is loaded
    # and billing's reopen, which a customer who is back asks (billed._come_back)
    asks_rights=lambda: (
        *(
            ("reseller_management.customer.change",)
            if _reseller(RESELLER_LINK_POINT)
            else ()
        ),
        *rights_where_installed("billing.account.reopen")(),
        # whose words the lines' "Running" shows
        *rights_where_installed("subscriptions.subscription.read")(),
    ),
    lines=(
        resource(
            cast(Any, SalesOrderLine),
            # its own list and its export look the right up too
            asks_rights=rights_where_installed("subscriptions.subscription.read"),
            computed=(
                computed("billing", "Billing", _line_billing),
                computed("running", "Running", _line_running),
            ),
        ),
    ),
    saved_filters=(
        among("customer", _orders_of),
        among("who", _who_filter),
        among("unlinked", _unlinked_filter),
        among("taken_back", _taken_back_filter),
        among("tax_changed", _tax_filter),
    ),
    actions=(
        # the reseller's own right, asked here: plain sales declares none of it
        record_action(
            "link_reseller",
            T("sales.order.link_reseller", "Link to reseller"),
            "sales.order.read",
            _link_reseller,
            works_out=_would_see,
            confirm=T(
                "sales.order.link_reseller.effect",
                "Link this customer to the reseller on the lead? What they will "
                "see is above",
            ),
            applies_to=lambda row: bool(row.get("reseller_link")),
            when=lambda ctx: (
                _reseller(RESELLER_LINK_POINT) is not None
                and ctx.can("reseller_management.customer.change")
            ),
        ),
        record_action(
            "who",
            T("sales.order.who", "Say who this is"),
            ("sales.order.change", "customers.manage"),
            _say_who,
            ask=(
                ActionField(
                    "customer",
                    T("sales.order.who.customer", "A customer we have (else new)"),
                    kind="record",
                    record="customer",
                ),
            ),
            refusals=(_KNOWN, _CHOOSE),
        ),
        record_action(
            "deliver_anyway",
            T("sales.order.deliver_anyway", "Deliver without a yes from coverage"),
            "sales.order.confirm",
            _deliver_anyway,
            ask=(
                ActionField(
                    "why",
                    T("sales.order.deliver_anyway.why", "Why"),
                    required=True,
                    max_length=300,
                ),
            ),
            # "Waits for" says something of a confirmed order only where
            # coverage holds it (`paid.waits_said`)
            applies_to=lambda row: str(row.get("status")) == "confirmed"
            and bool(row.get("to_pay")),
            refusals=(_NOT_NOW,),
        ),
        record_action(
            "agree_tax",
            T("sales.order.agree_tax", "Agree the new total"),
            "sales.order.confirm",
            _agree_tax,
            works_out=_tax_says,
            ask=(
                ActionField(
                    "why",
                    T("sales.order.agree_tax.why", "Why"),
                    required=True,
                    max_length=300,
                ),
                ActionField(
                    "agreed_how",
                    T(
                        "sales.order.agree_tax.agreed",
                        "If it rises: how the customer agreed",
                    ),
                    max_length=300,
                ),
            ),
            refusals=(_NOT_NOW, TAX_TREATMENT, _TAX_ASK),
            when=lambda ctx: bool(TAX_CHANGES),
        ),
    ),
    tabs=(
        TabSpec("who", T("sales.tab.who", "Who is this?"), {"who": "yes"}),
        TabSpec(
            "unlinked",
            T("sales.tab.unlinked", "Reseller not linked"),
            {"unlinked": "yes"},
            always=False,
        ),
        TabSpec(
            "ours",
            T("sales.tab.unlinked_ours", "Ours before the reseller"),
            {"unlinked": "ours"},
            always=False,
        ),
        TabSpec(
            "taken_back",
            T("sales.tab.taken_back", "Payment taken back"),
            {"taken_back": "yes"},
        ),
        TabSpec(
            "tax_changed",
            T("sales.tab.tax_changed", "The tax changed"),
            {"tax_changed": "yes"},
        ),
    ),
    computed=(
        computed("who_said", "Customer to be said", _who_said),
        computed("reseller_link", "Reseller", _unlinked_said),
        computed("cancelled_total", "Cancelled", _cancelled_total),
        computed("left_total", "Left of the order", _left_total),
        computed("to_pay", "Waits for", _waits_for),
        computed("tax_state", "Tax", _tax_state),
        computed("how_to_pay", "How to pay", _how_to_pay),
        computed("money_state", "Invoiced and paid", _money_state),
        computed("work_state", "Delivery", _work_state),
        computed("signed_state", "Signed", _signed),
    ),
    filter_words=(
        _BY_CUSTOMER,
        FilterSpec(
            "quote_id",
            T("sales.filter.quote", "Quote"),
            common=False,
            record="quote",
        ),
        FilterSpec(
            "who",
            T("sales.filter.who", "Who is this?"),
            options=(("yes", T("sales.filter.who.yes", "Accepted, no account yet")),),
            kind="choice",
            common=False,
        ),
        FilterSpec(
            "unlinked",
            T("sales.filter.unlinked", "Reseller not linked"),
            options=(
                ("yes", T("sales.filter.unlinked.yes", "New with the reseller")),
                ("ours", T("sales.filter.unlinked.ours", "Ours before the lead")),
            ),
            kind="choice",
            common=False,
        ),
        FilterSpec(
            "taken_back",
            T("sales.filter.taken_back", "Payment taken back"),
            options=(("yes", T("sales.filter.taken_back.yes", "Waits again")),),
            kind="choice",
            common=False,
        ),
        FilterSpec(
            "tax_changed",
            T("sales.filter.tax_changed", "The tax changed"),
            options=(("yes", T("sales.filter.tax_changed.yes", "Waits for a yes")),),
            kind="choice",
            common=False,
        ),
    ),
    refusals=(
        _NOT_NOW,
        _NO_CHARGE,
        _NOTHING_RUNS,
        _KNOWN,
        _NOT_SERVED_NOW,
        _NOT_KNOWN_NOW,
        TAX_CHANGED,
        TAX_TREATMENT,
        _TAX_ASK,
    ),
)
LEAD_SOURCE: Final = resource(cast(Any, LeadSource))
RESOURCES: Final = (PIPELINE, LEAD_SOURCE, LEAD, QUOTE, ORDER)


# ── the steps that are more than a change of status ─────────────────────────


class _People:
    """The signed-in person and the lead's person, as Party names them."""

    def __init__(self, ctx: ListContext) -> None:
        self.ctx = ctx

    def require_actor(
        self, *, tenant_id: UUID, actor: SalesActorRef
    ) -> SalesActorSnapshot:
        return SalesActorSnapshot(actor, _name(self.ctx, UUID(actor.opaque_id)))

    def require_subject(
        self, *, tenant_id: UUID, subject: SalesSubjectRef
    ) -> SalesSubjectSnapshot:
        return SalesSubjectSnapshot(subject, _name(self.ctx, UUID(subject.opaque_id)))


class _Now:
    def now(self) -> datetime:
        return datetime.now(UTC)


def _carried(
    model: Any,
    code: str,
    do: Callable[[ListContext, UUID, str, Mapping[str, Any]], object],
) -> None:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Any,
        reason: str = "",
        day: Any = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        # another audience's right and record are proven before this runs
        if ctx.audience == STAFF and not ctx.can(
            f"sales.{model.__kind__.read.split('.')[1]}.{code}"
        ):
            raise ActionRefused(_NOT_NOW)
        try:
            said = do(ctx, record_id, reason, {**(values or {}), "key": key})
        except (InvalidSalesTransition, ValueError):
            raise ActionRefused(_NOT_NOW) from None
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=str(ctx.actor.id),
            action=f"sales.{model.__kind__.code}.{code}",
            entity_type=model.__kind__.code,
            entity_id=str(record_id),
            details={
                **({"reason": reason} if reason else {}),
                **(said if isinstance(said, dict) else {}),
            },
        )
        row = _own(ctx, model, record_id)
        return Answer(DONE, record_id, ctx.actor_id, _Now().now(), str(row.status))

    # the function writes the status itself, under the action's own command
    moves = any(a.code == code and a.to for a in model.__kind__.lifecycle.actions)
    record_actions.carried_by(
        model,
        code,
        run,
        inside=moves,
        moves_value=False,
        audiences=tuple(
            said.audience for said in model.__kind__.shown if code in said.actions
        ),
    )


def _rejected(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    _to(QuoteStatus.REJECTED)(ctx, record_id, reason, values)
    for tell in REJECTED:
        tell(ctx.db, ctx.tenant_id, record_id, reason)


def _take(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """Only a lead nobody has; "Give to" moves one that has an owner."""
    if not ctx.can("sales.lead.take"):
        raise ActionRefused(_NOT_NOW)
    lead = _own(ctx, Lead, record_id)
    if lead.owner_id is not None:
        raise ActionRefused(_HAS_OWNER)
    lead.owner_id = ctx.actor.id
    ctx.db.flush()
    _moment(ctx, lead.id, moments.TAKEN, person_id=lead.owner_id)


_HAS_OWNER: Final = T("sales.lead.has_owner", "Somebody has this lead already")


def _to(
    status: QuoteStatus,
) -> Callable[[ListContext, UUID, str, Mapping[str, Any]], None]:
    def do(
        ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
    ) -> None:
        quote = _own(ctx, Quote, record_id)
        if status is QuoteStatus.SENT and not quote.lines:
            raise ActionRefused(_NOT_NOW)
        service.transition_quote(
            ctx.db,
            tenant_id=ctx.tenant_id,
            quote_id=record_id,
            to_status=status,
            clock=_Now(),
        )
        if status in (QuoteStatus.DRAFT, QuoteStatus.REJECTED):
            # a draft may be changed, so nobody accepts by an old link what
            # they never saw; a rejected or withdrawn one is over
            for purpose in ("sales.quote_accept", "sales.quote_mailed"):
                end_links(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    purpose=purpose,
                    record_id=record_id,
                )
        if status is QuoteStatus.SENT:
            # what a rule did, nobody did
            quote.sent_by_id = (
                None if under_a_rule() or ctx.actor is None else ctx.actor.id
            )
            ctx.db.flush()

    return do


def _accept(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    how = str(values.get("how_agreed") or "")
    if how not in {item.value for item in HowAgreed} - {HowAgreed.ONLINE.value}:
        raise ActionRefused(_AGREED)
    agreed = values.get("agreed_on") or company_day(
        ctx.db, ctx.tenant_id, datetime.now(UTC)
    )
    quote = _own(ctx, Quote, record_id)
    confirm_worked("accept", str(record_id))
    if not values.get("somebody_else") and doubles.lookalikes(ctx, quote):
        raise ActionRefused(_DOUBLE)
    quote.how_agreed = how
    quote.agreed_on = date.fromisoformat(agreed) if isinstance(agreed, str) else agreed
    ctx.db.flush()
    people = _People(ctx)
    service.accept_quote(
        ctx.db,
        AcceptQuoteCommand(
            ctx.tenant_id,
            uuid4(),
            record_id,
            SalesActorRef("staff", str(ctx.actor.id)),
        ),
        actor_port=people,
        subject_port=people,
        clock=_Now(),
    )
    _accepted(ctx, record_id)


def accept_online(
    ctx: ListContext, quote: Quote, person_id: UUID, *, from_draft: bool = False
) -> None:
    """The customer's own acceptance, from their portal or a link; with
    ``from_draft``, their choice of a plan, made of the draft it saved."""
    quote.how_agreed = HowAgreed.ONLINE.value
    quote.agreed_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    ctx.db.flush()
    people = _People(ctx)
    # the acceptance counts either way; who looks alike is never said to them
    unsure = bool(doubles.lookalikes(ctx, quote))
    service.accept_quote(
        ctx.db,
        AcceptQuoteCommand(
            ctx.tenant_id,
            uuid4(),
            quote.id,
            SalesActorRef("customer", str(person_id)),
        ),
        actor_port=people,
        subject_port=people,
        customers=_AskStaff() if unsure else None,
        clock=_Now(),
        from_draft=from_draft,
    )
    _accepted(ctx, quote.id)
    if unsure:
        for tell in ASKED_WHO:
            tell(ctx.db, ctx.tenant_id, quote.id)


def _agree(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """The customer accepts their own quote; the page was sealed to what it
    showed, and the accepted figures are kept with the quote."""
    if ctx.audience != CUSTOMER:
        raise ActionRefused(_NOT_NOW)
    accept_online(ctx, _own(ctx, Quote, record_id), ctx.actor.id)


class _AskStaff:
    """No account is opened: staff say who this is."""

    def customer_for(self, db: Any, **_: Any) -> None:
        return None


#: Filled by the composition that tells people: ``tell(db, tenant_id, quote_id)``.
ASKED_WHO: list[Callable[[Any, UUID, UUID], None]] = []


def _cannot(words: T) -> Callable[[ListContext, UUID, str, Mapping[str, Any]], None]:
    def do(
        ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
    ) -> None:
        raise ActionRefused(words)

    return do


def _lose(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    lead: Lead = _own(ctx, Lead, record_id)
    if lead.status not in _OPEN:
        raise ActionRefused(_NOT_NOW)
    if not reason.strip():
        raise ActionRefused(_NOT_NOW)
    # imported here: the manifest stands on this file
    from dotmac_sales.manifest import module

    with acting(ctx.db, module, Lead, "lost"):
        lead.status = LeadStatus.LOST.value
        lead.lost_at = _Now().now()
        lead.reason_lost = reason.strip()[:500]
    asked = values.get("withdraw_quotes")
    if asked is None:
        asked = resolve(ctx.db, LOST_WITHDRAWS_QUOTES, tenant_id=ctx.tenant_id)
    if asked in (True, "1"):
        _withdraw_quotes(ctx, lead)


_MAY_NOT_WITHDRAW: Final = T(
    "sales.lead.lost.no_withdraw",
    "This lead has a sent quote and you may not reject quotes. Untick 'Withdraw "
    "the sent quotes too?', or ask somebody who may",
)


def _withdraw_quotes(ctx: ListContext, lead: Lead) -> None:
    """Each sent quote of a lost lead is rejected by the quote's own step, so its
    links end and the owner hears of it. A draft was never shown to anybody."""
    sent = ctx.db.scalars(
        select(Quote.id)
        .where(
            Quote.tenant_id == ctx.tenant_id,
            Quote.lead_id == lead.id,
            Quote.status == QuoteStatus.SENT.value,
        )
        .order_by(Quote.id)
        .with_for_update()
    ).all()
    if not sent:
        return
    if not ctx.can("sales.quote.reject"):
        raise ActionRefused(_MAY_NOT_WITHDRAW)
    why = f"Lead lost: {lead.reason_lost}"[:500]
    reject = _supplied("quote", "reject", _rejected)
    for quote_id in sent:
        reject(ctx, quote_id, why, {})
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=str(ctx.actor_id),
            action="sales.quote.reject",
            entity_type="quote",
            entity_id=str(quote_id),
            details={"reason": why},
        )


def _quotes_of_lead(db: Any, tenant_id: UUID, lead_id: UUID) -> dict[type, Any]:
    """Losing a lead may reject its sent quotes: locked and written with it."""
    return {
        Quote: db.scalars(
            select(Quote.id).where(
                Quote.tenant_id == tenant_id,
                Quote.lead_id == lead_id,
                Quote.status == QuoteStatus.SENT.value,
            )
        ).all()
    }


def _reopen(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    lead: Lead = _own(ctx, Lead, record_id)
    if lead.status != LeadStatus.LOST.value:
        raise ActionRefused(_NOT_NOW)
    # imported here: the manifest stands on this file
    from dotmac_sales.manifest import module

    with acting(ctx.db, module, Lead, "reopen"):
        lead.status = LeadStatus.NEW.value
        lead.lost_at = None
        lead.reason_lost = None


def _set_vat(ctx: ListContext, record_id: UUID, amount: Decimal | None) -> Any:
    """``None`` goes back to the rate. The history keeps what it was and is."""
    quote = _draft(ctx, record_id)
    before = {"vat": str(quote.tax_total), "total": str(quote.total)}
    quote.tax_by_hand = amount is not None
    if amount is not None:
        quote.tax_total = amount
    _totals(ctx, quote)
    ctx.db.flush()
    return {
        "old": before,
        "new": {"vat": str(quote.tax_total), "total": str(quote.total)},
    }


def _type_vat(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> Any:
    typed = values.get("tax_total")
    if not reason.strip() or typed in (None, ""):
        raise ActionRefused(_VAT)
    try:
        amount = Decimal(str(typed))
    except InvalidOperation:
        raise ActionRefused(_VAT) from None
    if not amount.is_finite() or amount < 0:
        raise ActionRefused(_VAT)
    return _set_vat(ctx, record_id, amount)


def _vat_from_lines(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> Any:
    if not reason.strip():
        raise ActionRefused(_VAT)
    return _set_vat(ctx, record_id, None)


def _cancel_right(model: Any) -> str:
    return f"sales.{model.__kind__.read.split('.')[1]}.cancel"


def _cancel(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """A change of status, said to whoever holds something for the order: the
    confirm words say what stays where it is."""
    order: SalesOrder = _own(ctx, SalesOrder, record_id)
    if order.status not in _LIVE or not reason.strip():
        raise ActionRefused(_NOT_NOW)
    # imported here: the manifest stands on this file
    from dotmac_sales.manifest import module

    with acting(ctx.db, module, SalesOrder, "cancel"):
        order.status = "cancelled"
    # what was asked per line: end what runs on it on a day; none: it runs on
    lines = {line.id: line for line in order.lines}
    for given in values.get("lines") or ():
        when = given.get("end_service_on")
        if when is None:
            continue
        line = lines.get(given.get("id"))
        if line is None or not end_on(ctx, line.id, when, reason):
            raise ActionRefused(_NOTHING_RUNS)
        line.end_service_on = when
    # what nobody has started on goes with the order; what runs is left as it is
    for held in order.lines:
        left: SalesOrderLine = held
        if (
            left.status != "open"
            or started(ctx.db, ctx.tenant_id, left.id)
            or any(charged(ctx.db, ctx.tenant_id, left) for charged in LINE_CHARGED)
        ):
            continue
        with acting(ctx.db, module, SalesOrderLine, "cancel"):
            left.status = "cancelled"
        let_go(ctx, left.id, _cancel_right(SalesOrder))
    note_cancelled(ctx.db, order)
    # once: an order is cancelled once, and the event's id is the order's
    service.KernelOutboxOutput().stage(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=ORDER_CANCELLED_EVENT,
        event_id=uuid5(order.id, ORDER_CANCELLED_EVENT),
        payload={"order_id": str(order.id)},
        correlation_id=None,
    )


def _lapse(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """Nobody paid: nothing was told as sold, so nothing is to be let go."""
    order = _own(ctx, SalesOrder, record_id)
    if order.status != "waiting_payment" or order.held_by is not None:
        raise ActionRefused(_NOT_NOW)
    order.status = "cancelled"
    for line in order.lines:
        if line.status == "open":
            line.status = "cancelled"
    note_cancelled(ctx.db, order)
    service.KernelOutboxOutput().stage(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=ORDER_CANCELLED_EVENT,
        event_id=uuid5(order.id, ORDER_CANCELLED_EVENT),
        payload={"order_id": str(order.id)},
        correlation_id=None,
    )


def _lapse_by_job(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """The command asks the job's right and writes the history line."""
    _lapse(ctx, record_id, reason, values or {})
    return Answer(DONE, record_id, ctx.actor_id, ctx.now, "cancelled")


_STARTED: Final = T(
    "sales.line_started", "This line cannot be cancelled: work on it has begun"
)
_CHARGED: Final = T(
    "sales.line_charged", "This line cannot be cancelled: it is already charged"
)
_LAST_LINE: Final = T("sales.last_line", "This is the last line: cancel the order")

#: Where the app can say which orders are signed: ``(db, tenant_id, order ids)
#: -> {order id: when}``.
SIGNED: Final[list[Callable[[Any, UUID, list[UUID]], Mapping[UUID, Any]]]] = []
#: Whether anything can be signed now: ``(db, tenant id)``.
SIGNABLE: Final[list[Callable[[Any, UUID], bool]]] = []
#: Told when a quote has been rejected: ``(db, tenant id, quote id, reason)``.
REJECTED: Final[list[Callable[[Any, UUID, UUID, str], None]]] = []
#: Told when a quote has been accepted: ``(db, tenant_id, quote id)``.
ACCEPTED: Final[list[Callable[[Any, UUID, UUID], None]]] = []


#: ``(db, tenant_id, order)``: an order has its customer, at acceptance or when
#: staff say who.
SOLD_TO_POINT: Final = "sales.sold_to"


def _sold_to() -> list[Callable[[Any, UUID, SalesOrder], None]]:
    try:
        entries = active_contributions(SOLD_TO_POINT)
    except ContributionError:
        return []
    return [one.target for one in entries]  # type: ignore[attr-defined]


def _accepted(ctx: ListContext, quote_id: UUID) -> None:
    for tell in ACCEPTED:
        tell(ctx.db, ctx.tenant_id, quote_id)
    sold_to = _sold_to()
    if not sold_to:
        return
    order = ctx.db.scalar(
        select(SalesOrder).where(
            SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.quote_id == quote_id
        )
    )
    if order is not None and order.customer_ref is not None:
        for tell in sold_to:
            tell(ctx.db, ctx.tenant_id, order)


#: Where billing is composed: whether it already holds a charge for a line.
LINE_CHARGED: Final[list[Callable[[Any, UUID, SalesOrderLine], bool]]] = []


def _cancel_line(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """One line nobody has started on. The accepted amounts stay as they were."""
    line: SalesOrderLine = _own(ctx, SalesOrderLine, record_id)
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == line.order_id)
        .with_for_update()
    )
    if order.status not in _LIVE or line.status != "open" or not reason.strip():
        raise ActionRefused(_NOT_NOW)
    if started(ctx.db, ctx.tenant_id, line.id):
        raise ActionRefused(_STARTED)
    if any(charged(ctx.db, ctx.tenant_id, line) for charged in LINE_CHARGED):
        raise ActionRefused(_CHARGED)
    if not any(other.id != line.id and other.status == "open" for other in order.lines):
        raise ActionRefused(_LAST_LINE)
    # imported here: the manifest stands on this file
    from dotmac_sales.manifest import module

    with acting(ctx.db, module, SalesOrderLine, "cancel"):
        line.status = "cancelled"
    note_cancelled(ctx.db, order)
    let_go(ctx, line.id, _cancel_right(SalesOrderLine))
    service.KernelOutboxOutput().stage(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=LINE_CANCELLED_EVENT,
        event_id=uuid5(line.id, LINE_CANCELLED_EVENT),
        payload={"order_id": str(order.id), "line_id": str(line.id)},
        correlation_id=None,
    )


def _choose_plan(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> dict[str, str]:
    """Staff say which plan an installation is for, where the order has several."""
    line = _own(ctx, SalesOrderLine, record_id)
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == line.order_id)
        .with_for_update()
    )
    chosen = values.get("for_line")
    if (
        order.status != "confirmed"
        or line.line_kind != LineKind.INSTALLATION.value
        or chosen is None
        or int(chosen) not in {plan.position for plan in plan_lines(order.lines)}
    ):
        raise ActionRefused(_NOT_NOW)
    line.for_line = int(chosen)
    service.KernelOutboxOutput().stage(
        ctx.db,
        tenant_id=ctx.tenant_id,
        event_type=PLAN_CHOSEN_EVENT,
        event_id=uuid5(line.id, f"{PLAN_CHOSEN_EVENT}:{line.for_line}"),
        payload={"order_id": str(order.id), "line_id": str(line.id)},
        correlation_id=None,
    )
    return {"for_line": str(line.for_line)}


#: What a composition variant does for a step (``supply``), in place of the
#: plain one: a command is carried once, so it looks here when it runs.
_SUPPLIED: Final[
    dict[tuple[str, str], Callable[[ListContext, UUID, str, Mapping[str, Any]], Any]]
] = {}


def supply(
    kind_code: str,
    code: str,
    do: Callable[[ListContext, UUID, str, Mapping[str, Any]], Any],
) -> None:
    _SUPPLIED[kind_code, code] = do


def _supplied(
    kind_code: str,
    code: str,
    plain: Callable[[ListContext, UUID, str, Mapping[str, Any]], Any],
) -> Callable[[ListContext, UUID, str, Mapping[str, Any]], Any]:
    def do(
        ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
    ) -> Any:
        return _SUPPLIED.get((kind_code, code), plain)(ctx, record_id, reason, values)

    return do


def _its_lead(db: Any, tenant_id: UUID, quote_id: UUID) -> dict[type, Any]:
    """Acceptance wins the lead: it is locked and written with the quote."""
    lead_id = db.scalar(
        select(Quote.lead_id).where(Quote.tenant_id == tenant_id, Quote.id == quote_id)
    )
    return {} if lead_id is None else {Lead: [lead_id]}


def _lead_of_order(db: Any, tenant_id: UUID, order_id: UUID) -> dict[type, Any]:
    """A cancelling is noted on the order's lead too."""
    lead_id = db.scalar(
        select(SalesOrder.lead_id).where(
            SalesOrder.tenant_id == tenant_id, SalesOrder.id == order_id
        )
    )
    return {} if lead_id is None else {Lead: [lead_id]}


def _order_of_line(db: Any, tenant_id: UUID, line_id: UUID) -> dict[type, Any]:
    order_id = db.scalar(
        select(SalesOrderLine.order_id).where(
            SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id == line_id
        )
    )
    if order_id is None:
        return {}
    return {SalesOrder: [order_id], **_lead_of_order(db, tenant_id, order_id)}


def _confirm_unpaid(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> dict[str, str] | None:
    """A person says nothing has to be paid first: postpaid, a business. Coverage
    is asked again; a no, or an answer not known where the company holds such an
    order, is overruled only with a reason for it."""
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == record_id)
        .with_for_update()
    )
    if order is None or order.status != "waiting_payment" or not reason.strip():
        raise ActionRefused(_NOT_NOW)
    despite = str(values.get("despite_coverage") or "").strip()
    refused = paid.not_served(ctx.db, order)
    if refused and not despite:
        raise ActionRefused(_NOT_SERVED_NOW)
    if not refused and paid.coverage_unknown(ctx.db, order):
        if not despite:
            raise ActionRefused(_NOT_KNOWN_NOW)
        refused = True
    # without a customer nothing goes on yet, and this word would be forgotten
    if refused and order.customer_ref is None:
        raise ActionRefused(_WHO_FIRST)
    order.status = "confirmed"
    asked = paid.required(ctx.db, order)
    enough = paid.in_hand(ctx.db, order) >= asked
    # only who hasn't paid is let off paying: money taken back holds the others again
    order.unpaid_by_choice = not enough
    if enough:
        order.asked_amount = asked
    ctx.db.flush()
    service.deliver(
        ctx.db,
        order,
        _own(ctx, Quote, order.quote_id),
        now=ctx.now,
        overruled=refused,
    )
    return {"despite_coverage": despite} if refused else None


def _only_by_link(_locked: Any, quote: Any) -> str | None:
    seen = visit()
    if seen is None or seen.record_id != quote.id:
        return "The customer does this, by their link."
    return None


def _loaded_again(quote: Any) -> Any:
    """The session of the rows a command locked, their relations loaded again:
    the road locks them shut."""
    db = object_session(quote)
    assert db is not None
    for model, ids in ((Quote, quote.id), (Lead, quote.lead_id)):
        db.scalars(
            select(model)
            .where(model.id == ids)
            .options(lazyload("*"))
            .execution_options(populate_existing=True)
        ).all()
    return db


def _accept_by_link(
    locked: Any, quote: Any, _value: Any, now: datetime
) -> list[SalesOrder]:
    """The customer's own acceptance, on the rows the command locked."""
    ctx = ListContext(
        _loaded_again(quote),
        quote.tenant_id,
        None,
        locked.actor_id,
        now,
        audience=CUSTOMER,
    )
    accept_online(ctx, quote, UUID(locked.actor_id))
    return []  # the acceptance has saved the order itself


def _accept_choice(
    _locked: Any, quote: Any, _value: Any, now: datetime
) -> list[SalesOrder]:
    """The visitor's choice of a plan, taken by the job: their acceptance."""
    db = _loaded_again(quote)
    person: UUID = db.get(Lead, quote.lead_id).party_id
    ctx = ListContext(db, quote.tenant_id, None, str(person), now, audience=CUSTOMER)
    accept_online(ctx, quote, person, from_draft=True)
    return []


def wire(module: ModuleManifest) -> None:
    """Page, API and bulk carry these steps out by the module's own commands."""
    accepting = Step(writes=(Lead,), also=_its_lead)
    cancelling = Step(writes=(SalesOrderLine, Lead), also=_lead_of_order)
    # no staff right opens it: it stands on the link, inside one command
    by_link = Step(
        writes=(Lead,),
        also=_its_lead,
        rule=_accept_by_link,
        blocked=_only_by_link,
        ground_only=True,
        grounds=(GROUND,),
        ground_content=lambda _locked, quote: str(quote.id),
    )
    record_actions.actions_of(
        Quote,
        module=module,
        steps={
            "accept": accepting,
            "agree": accepting,
            "accept_by_link": by_link,
            "accept_choice": Step(writes=(Lead,), also=_its_lead, rule=_accept_choice),
        },
    )
    record_actions.actions_of(
        SalesOrder,
        module=module,
        steps={
            "cancel": cancelling,
            "lapse": cancelling,
        },
    )
    record_actions.actions_of(
        SalesOrderLine,
        module=module,
        steps={"cancel": Step(writes=(SalesOrder, Lead), also=_order_of_line)},
    )
    record_actions.actions_of(
        Lead,
        module=module,
        steps={"lost": Step(writes=(Quote,), also=_quotes_of_lead)},
    )
    for code, status in (
        ("send", QuoteStatus.SENT),
        ("back_to_draft", QuoteStatus.DRAFT),
    ):
        _carried(Quote, code, _supplied("quote", code, _to(status)))
    _carried(Quote, "reject", _supplied("quote", "reject", _rejected))
    _carried(Lead, "take", _take)
    _carried(Quote, "accept", _accept)
    _carried(Quote, "agree", _agree)
    _carried(SalesOrder, "confirm", _confirm_unpaid)
    _carried(SalesOrder, "cancel", _cancel)
    # its own: the job is nobody, so no person's right or name is asked here
    record_actions.carried_by(
        SalesOrder, "lapse", _lapse_by_job, inside=True, moves_value=False
    )
    _carried(SalesOrderLine, "cancel", _cancel_line)
    _carried(SalesOrderLine, "for_plan", _choose_plan)
    _carried(Quote, "type_vat", _type_vat)
    _carried(Quote, "vat_from_lines", _vat_from_lines)
    _carried(Lead, "lost", _lose)
    _carried(Lead, "reopen", _reopen)
    for code, words in (("charge", _NO_CHARGE),):
        _carried(SalesOrder, code, _supplied("order", code, _cannot(words)))
