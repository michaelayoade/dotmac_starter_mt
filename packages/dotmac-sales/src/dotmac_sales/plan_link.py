"""A visitor who asked through a public form chooses a plan and pays.

The link goes to the address typed in that enquiry, and a code to the same
address opens it. It offers only the plans for sale to anybody at the place,
each with its price, VAT and currency. The press saves a draft quote and keeps
with the enquiry what was seen. A job then accepts exactly that, or refuses:
never another price. Where something needs a person, the draft waits for one.
The same link shows how it stands. Nobody is signed in, no right is given, and
nothing shown was held about them before they typed it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_customers import accounts_seen
from dotmac_customers.close_unused import close_unused
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    make_link,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job, set_audit_actor
from dotmac_kernel.branding import load_branding
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ActionRefused, ListContext
from dotmac_kernel.models import AccessLink
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import normalised, ways_seen
from dotmac_template_studio import NoticeType, raise_notice
from sqlalchemy import func, select
from sqlalchemy.orm import Session, lazyload

from dotmac_sales import (
    coverage,
    definitions,
    doubles,
    handover,
    messages,
    paid,
    service,
)
from dotmac_sales.contracts import (
    ChoiceOutcome,
    InvalidSalesTransition,
    LeadStatus,
    QuoteStatus,
    SalesConflict,
)
from dotmac_sales.handover import PRICE_VERSION
from dotmac_sales.models import Lead, LeadEnquiry, Quote, QuoteLine, SalesOrder
from dotmac_sales.settings import (
    PLAN_CHOICE,
    PLAN_CHOICE_CLOSE_DAYS,
    PLAN_CHOICE_LIMIT,
    PLAN_CHOICE_LINKS_A_DAY,
    PLAN_CHOICE_NOT_INCLUDED,
    PLAN_CHOICE_OPEN_ORDERS,
    PLAN_CHOICE_ORDERS_A_DAY,
    PLAN_CHOICE_UNPAID_DAYS,
)

logger = logging.getLogger(__name__)

PURPOSE: Final = "sales.plan_choice"
SOURCE: Final = "sales.plan_choice"
#: What the second architect asks for before this road may run (impact/
#: starter-plan-choice.md). While one is left, the setting does nothing. C7
#: and C9 are not built (D-791); C5 is, without closing the empty account.
#: Nothing is tested.
NOT_READY: Final = ("C1", "C2", "C3", "C4", "C5", "C7", "C9", "C10", "C11")


def _still(db: Any, tenant_id: UUID, key: str) -> str | None:
    enquiry_id = UUID(key.rpartition(":")[2])
    return None if _open_lead(db, tenant_id, enquiry_id) else "no_longer_open"


NOTICE: Final = NoticeType(
    code="sales.choose_plan",
    label="Choose your plan",
    variables=("link",),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    sample={"link": "https://example.test/link#1"},
    must_check=True,
    still_valid=_still,
)
TEXT: Final = "Choose your plan here: {link}"

_GONE: Final = T("sales.plan_choice.gone", "This choice is no longer open.")
_CHANGED: Final = T(
    "sales.plan_choice.changed", "The plan or its price changed. Look again."
)
#: The same words whether it waits for the job or for a person, so that they
#: say nothing of whether we know a telephone number.
_CONFIRMING: Final = T(
    "sales.plan_choice.confirming", "We have your order and are confirming it."
)
_TO_PAY: Final = T(
    "sales.plan_choice.to_pay", "Your order is made and waits for your payment."
)
_CONFIRMED: Final = T("sales.plan_choice.confirmed", "Your order is confirmed.")
_ENDED: Final = T("sales.plan_choice.ended", "Your order has ended.")
_REFUSED: Final = T(
    "sales.plan_choice.refused",
    "We could not confirm your order at the price you saw. Nothing is to be "
    "paid. We will contact you.",
)
_CLOSED: Final = T(
    "sales.plan_choice.closed", "We can't take this order. Nothing is to be paid."
)
#: A choice the job keeps failing on goes to a person after this long.
_STUCK: Final = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Offer:
    #: Plan, currency, price and VAT: what is pressed is what was shown.
    value: str
    label: str
    reference: str
    name: str
    currency: str
    net: Decimal
    vat: Decimal
    #: The published version of the price and its terms.
    version: str = ""


def _on(db: Session, tenant_id: UUID) -> bool:
    return not NOT_READY and bool(resolve(db, PLAN_CHOICE, tenant_id=tenant_id))


def _enquiry(db: Session, tenant_id: UUID, enquiry_id: UUID) -> LeadEnquiry | None:
    found = db.get(LeadEnquiry, enquiry_id)
    return found if found is not None and found.tenant_id == tenant_id else None


def _holds(db: Session, tenant_id: UUID, party_id: UUID, email: str) -> bool:
    """Whether the lead's person has the address the enquiry typed: a lead
    joined by a telephone number must not let another address choose for them."""
    ways = ways_seen(tenant_id).subquery()
    return (
        db.scalar(
            select(ways.c.id)
            .where(
                ways.c.party_id == party_id,
                ways.c.channel == "email",
                ways.c.value == normalised("email", email),
            )
            .limit(1)
        )
        is not None
    )


def _address(db: Session, tenant_id: UUID, enquiry_id: UUID) -> str | None:
    """The kernel ends the link when this changes, so it says nothing of whether
    anything is for sale."""
    enquiry = _enquiry(db, tenant_id, enquiry_id)
    if enquiry is None or not enquiry.email:
        return None
    lead = db.get(Lead, enquiry.lead_id)
    if (
        lead is None
        or lead.party_id is None
        or not _holds(db, tenant_id, lead.party_id, enquiry.email)
    ):
        return None
    return enquiry.email


def _place_says(db: Session, tenant_id: UUID, lead: Lead) -> str | None:
    """What coverage answers for the place; None: no place, or nobody says."""
    if lead.installation_place_id is None:
        return None
    found = coverage.ask(db, tenant_id, lead.installation_place_id)
    return None if found is None else found.reachable


def offers(db: Session, tenant_id: UUID, lead: Lead) -> list[Offer]:
    """A plan whose VAT can't be said is not offered."""
    if not definitions.TAX_OF or _place_says(db, tenant_id, lead) == coverage.NO:
        return []
    day = company_day(db, tenant_id, datetime.now(UTC))
    found = []
    for plan in handover.offered(db, tenant_id, lead.installation_place_id):
        vat = definitions.TAX_OF[0](db, tenant_id, plan.price, plan.currency, day, None)
        if vat is None:
            continue
        value = f"{plan.reference}|{plan.currency}|{plan.price}|{vat}"
        name = plan.name
        if plan.quantity != 1:
            name = f"{name} (quantity {plan.quantity.normalize():f})"
        found.append(
            Offer(
                f"{value}|{plan.version}" if plan.version else value,
                f"{name}: {plan.currency} {plan.price + vat:,.2f} {plan.every}, "
                f"VAT {vat:,.2f} included",
                plan.reference,
                plan.name,
                plan.currency,
                plan.price,
                vat,
                plan.version,
            )
        )
    return found


def _open_lead(
    db: Session, tenant_id: UUID, enquiry_id: UUID, *, lock: bool = False
) -> tuple[LeadEnquiry, Lead] | None:
    enquiry = _enquiry(db, tenant_id, enquiry_id)
    if (
        enquiry is None
        or not _on(db, tenant_id)
        or _address(db, tenant_id, enquiry_id) is None
    ):
        return None
    query = select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == enquiry.lead_id)
    lead = db.scalar(query.with_for_update() if lock else query)
    if lead is None or lead.status in (LeadStatus.WON.value, LeadStatus.LOST.value):
        return None
    return enquiry, lead


def _chosen(db: Session, tenant_id: UUID, enquiry_id: UUID) -> LeadEnquiry | None:
    """The enquiry, where a plan was chosen through its link."""
    enquiry = _enquiry(db, tenant_id, enquiry_id)
    return None if enquiry is None or enquiry.choice_outcome is None else enquiry


def stands(db: Session, enquiry: LeadEnquiry) -> T:
    """What the visitor reads: from the order and the quote as they are now."""
    status = db.scalar(
        select(SalesOrder.status).where(
            SalesOrder.tenant_id == enquiry.tenant_id,
            SalesOrder.quote_id == enquiry.choice_quote_id,
        )
    )
    if status is not None:
        return {"waiting_payment": _TO_PAY, "confirmed": _CONFIRMED}.get(
            str(status), _ENDED
        )
    closed = db.scalar(
        select(Quote.status).where(
            Quote.tenant_id == enquiry.tenant_id, Quote.id == enquiry.choice_quote_id
        )
    )
    if closed is None or closed in (QuoteStatus.REJECTED, QuoteStatus.EXPIRED):
        return _CLOSED
    return _REFUSED if enquiry.choice_outcome == ChoiceOutcome.REFUSED else _CONFIRMING


def _show(db: Session, tenant_id: UUID, enquiry_id: UUID) -> Mapping[str, Any] | None:
    """How the choice stands, also after the lead is won; else the name, where
    there is something to choose."""
    if chosen := _chosen(db, tenant_id, enquiry_id):
        if _address(db, tenant_id, enquiry_id) is None:
            return None
        return {"name": chosen.name, "choice_outcome": stands(db, chosen).default}
    found = _open_lead(db, tenant_id, enquiry_id)
    if found is None or not offers(db, tenant_id, found[1]):
        return None
    return {"name": found[0].name}


def _choices(db: Session, tenant_id: UUID, enquiry_id: UUID) -> list[tuple[str, str]]:
    # what was chosen stays accepted, so that a second press of the same form
    # is answered with the same words; no form is shown (`_over`)
    if chosen := _chosen(db, tenant_id, enquiry_id):
        value = str(chosen.choice_value)
        return [(value, value)]
    found = _open_lead(db, tenant_id, enquiry_id)
    if found is None:
        return []
    return [(offer.value, offer.label) for offer in offers(db, tenant_id, found[1])]


def _over(db: Session, tenant_id: UUID, enquiry_id: UUID) -> bool:
    return _chosen(db, tenant_id, enquiry_id) is not None


def _note(db: Session, tenant_id: UUID, enquiry_id: UUID) -> str:
    """What the price leaves out, in the company's words."""
    return str(resolve(db, PLAN_CHOICE_NOT_INCLUDED, tenant_id=tenant_id) or "")


def _waiting(db: Session, tenant_id: UUID, party_id: UUID) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(SalesOrder)
            .join(
                Lead,
                (Lead.tenant_id == SalesOrder.tenant_id)
                & (Lead.id == SalesOrder.lead_id),
            )
            .where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status == "waiting_payment",
                Lead.party_id == party_id,
            )
        )
        or 0
    )


def needs_a_person(
    db: Session, ctx: ListContext, lead: Lead, total: Decimal
) -> str | None:
    """Why a salesperson decides; None: the choice makes the order by itself."""
    seen = accounts_seen(ctx.tenant_id).subquery()
    if db.scalar(
        select(seen.c.id)
        .where(
            seen.c.party_id == lead.party_id,
            # closed because it never had anything: a new road
            seen.c.closed_unused.is_(False),
        )
        .limit(1)
    ):
        return "customer_already"
    if definitions._reached_elsewhere(ctx, lead.party_id, unused_too=False):
        return "somebody_else_has_the_address"
    if _place_says(db, ctx.tenant_id, lead) != coverage.YES:
        return "coverage_not_sure"
    limit = int(resolve(db, PLAN_CHOICE_LIMIT, tenant_id=ctx.tenant_id))
    if total > limit:
        return "above_the_limit"
    return None


def _snapshot(offer: Offer) -> str | None:
    """What the sold line says of the price it was agreed at."""
    return f"{PRICE_VERSION}{offer.version}" if offer.version else None


def _quote_of(
    ctx: ListContext, enquiry: LeadEnquiry, lead: Lead, offer: Offer
) -> Quote:
    """At the published price, by the visitor's own act."""
    quote = Quote(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        lead_id=lead.id,
        status=QuoteStatus.DRAFT,
        currency=offer.currency,
        subtotal=Decimal("0.00"),
        discount_amount=Decimal("0.00"),
        discount_revision=0,
        tax_rate=Decimal("0"),
        tax_total=Decimal("0.00"),
        total=Decimal("0.00"),
        owner_id=lead.owner_id,
        place_id=lead.installation_place_id,
        authored_by_kind="customer",
        authored_by_opaque_id=str(lead.party_id),
        authored_by_label=enquiry.name[:240],
    )
    ctx.db.add(quote)
    quote.number = give_numbers(ctx.db, ctx.tenant_id, Quote.__table__, quote.id)[
        "number"
    ]
    ctx.db.add(
        QuoteLine(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            quote=quote,
            position=1,
            line_kind="running_service",
            catalogue_ref=offer.reference,
            pricing_snapshot_ref=_snapshot(offer),
            description=offer.name[:500],
            quantity=Decimal("1"),
            unit_price=offer.net,
            gross_amount=Decimal("0.00"),
            discount_amount=Decimal("0.00"),
            tax_amount=Decimal("0.00"),
            amount=Decimal("0.00"),
        )
    )
    definitions._totals(ctx, quote)
    ctx.db.flush()
    return quote


def _choose(
    db: Session, tenant_id: UUID, enquiry_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    """The press: a draft quote and what was seen, for the job to accept."""
    enquiry = db.scalar(
        select(LeadEnquiry)
        .where(LeadEnquiry.tenant_id == tenant_id, LeadEnquiry.id == enquiry_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if enquiry is None:
        raise LinkRefused(_GONE)
    if enquiry.choice_outcome is not None:  # pressed twice
        return LinkDone(_CONFIRMING)
    found = _open_lead(db, tenant_id, enquiry_id, lock=True)
    if found is None:
        raise LinkRefused(_GONE)
    lead = found[1]
    offer = next(
        (o for o in offers(db, tenant_id, lead) if o.value == given.get("plan")), None
    )
    if offer is None:
        raise LinkRefused(_CHANGED)
    set_audit_actor(
        db, actor_type="system", actor_label="Plan choice link", tenant_id=tenant_id
    )
    now = datetime.now(UTC)
    ctx = ListContext(db, tenant_id, None, str(lead.party_id), now, audience=CUSTOMER)
    try:
        quote = _quote_of(ctx, enquiry, lead, offer)
    except (InvalidSalesTransition, SalesConflict, ActionRefused):
        raise LinkRefused(_GONE) from None
    if quote.total != offer.net + offer.vat:
        raise LinkRefused(_CHANGED)
    enquiry.choice_value = offer.value
    enquiry.choice_version_id = UUID(offer.version) if offer.version else None
    enquiry.choice_at = now
    enquiry.choice_quote_id = quote.id
    enquiry.choice_outcome = ChoiceOutcome.WAITING
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id=PURPOSE,
        action="sales.lead.plan_chosen",
        entity_type="sales.lead",
        entity_id=str(lead.id),
        details={"quote": str(quote.id), "plan": offer.reference},
    )
    return LinkDone(_CONFIRMING)


class _Left(Exception):
    """Raised after accepting: the whole save is undone and a person decides."""


def _ordered_today(db: Session, tenant_id: UUID, now: datetime) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(LeadEnquiry)
            .where(
                LeadEnquiry.tenant_id == tenant_id,
                LeadEnquiry.choice_outcome == ChoiceOutcome.ORDERED.value,
                LeadEnquiry.choice_at > now - timedelta(days=1),
            )
        )
        or 0
    )


def _same_offer(db: Session, enquiry: LeadEnquiry, lead: Lead, quote: Quote) -> bool:
    """Whether what was seen is still on sale as it was, and the draft is still
    what was made of it: never another price, tax or version of the terms."""
    offer = next(
        (
            one
            for one in offers(db, enquiry.tenant_id, lead)
            if one.value == enquiry.choice_value
        ),
        None,
    )
    if offer is None:
        return False
    lines = db.execute(
        select(QuoteLine.catalogue_ref, QuoteLine.pricing_snapshot_ref).where(
            QuoteLine.tenant_id == enquiry.tenant_id, QuoteLine.quote_id == quote.id
        )
    ).all()
    return (
        quote.total == offer.net + offer.vat
        and quote.currency == offer.currency
        and [tuple(line) for line in lines] == [(offer.reference, _snapshot(offer))]
    )


def _why_not(
    db: Session, ctx: ListContext, enquiry: LeadEnquiry, quote: Quote
) -> tuple[ChoiceOutcome, str] | None:
    """Before accepting: why not, and whether it is refused or a person's."""
    tenant_id = ctx.tenant_id
    if quote.status != QuoteStatus.DRAFT:
        return ChoiceOutcome.PERSON, "quote_changed_by_staff"
    if not _on(db, tenant_id):
        return ChoiceOutcome.PERSON, "switched_off"
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    if lead is None or lead.status in (LeadStatus.WON.value, LeadStatus.LOST.value):
        return ChoiceOutcome.PERSON, "lead_closed"
    if _address(db, tenant_id, enquiry.id) is None:
        return ChoiceOutcome.PERSON, "address_changed"
    if why := needs_a_person(db, ctx, lead, quote.total):
        return ChoiceOutcome.PERSON, why
    if doubles.lookalikes(ctx, quote, unused_too=False):
        return ChoiceOutcome.PERSON, "looks_like_a_customer"
    most = int(resolve(db, PLAN_CHOICE_OPEN_ORDERS, tenant_id=tenant_id))
    if _waiting(db, tenant_id, lead.party_id) >= most:
        return ChoiceOutcome.PERSON, "order_waiting"
    a_day = int(resolve(db, PLAN_CHOICE_ORDERS_A_DAY, tenant_id=tenant_id))
    if _ordered_today(db, tenant_id, ctx.now) >= a_day:
        return ChoiceOutcome.PERSON, "too_many_today"
    if not _same_offer(db, enquiry, lead, quote):
        return ChoiceOutcome.REFUSED, "price_or_terms_changed"
    return None


def _not_paid_first(db: Session, quote_id: UUID, now: datetime) -> SalesOrder:
    """The order just made, where all of it is paid before anything starts and
    what delivers it would take it; else `_Left`."""
    order = db.scalar(
        select(SalesOrder)
        .where(SalesOrder.quote_id == quote_id)
        .options(lazyload("*"))
        .execution_options(populate_existing=True)
    )
    quote = db.scalar(
        select(Quote)
        .where(Quote.id == quote_id)
        .options(lazyload("*"))
        .execution_options(populate_existing=True)
    )
    if order is None or quote is None:
        raise _Left("no_order")
    if order.customer_ref is None or any(
        ask(db, order.tenant_id, order) for ask in paid.CANNOT_BE_PAID
    ):
        raise _Left("no_account")
    if paid.required(db, order) < order.total:
        raise _Left("not_paid_in_advance")
    for line in order.lines:
        payload = service.sold_payload(db, order, quote, line, now=now)
        if handover.would_refuse(db, order.tenant_id, payload):
            raise _Left("cannot_start")
    return order


def _hand_over(
    db: Session, enquiry: LeadEnquiry, outcome: ChoiceOutcome, why: str
) -> None:
    """The draft stands for a person, who is told; a refusal is told to the
    visitor too."""
    enquiry.choice_outcome = outcome
    enquiry.choice_reason = why
    write_audit_event(
        db,
        tenant_id=enquiry.tenant_id,
        actor_type="system",
        actor_id=None,
        action="sales.lead.plan_choice_left",
        entity_type="sales.lead",
        entity_id=str(enquiry.lead_id),
        details={"quote": str(enquiry.choice_quote_id), "why": why},
    )
    quote = db.get(Quote, enquiry.choice_quote_id)
    if quote is not None:
        messages.choice_to_confirm(db, enquiry.tenant_id, quote)
    if outcome == ChoiceOutcome.REFUSED:
        raise_notice(
            db,
            enquiry.tenant_id,
            messages.CHOICE_REFUSED,
            key=f"{messages.CHOICE_REFUSED.code}:{enquiry.id}",
            values={"name": enquiry.name},
            addresses=((SOURCE, enquiry.id, "email"),),
        )


def _still_waiting(db: Session, tenant_id: UUID, enquiry_id: UUID) -> Any:
    return db.scalar(
        select(LeadEnquiry)
        .where(
            LeadEnquiry.tenant_id == tenant_id,
            LeadEnquiry.id == enquiry_id,
            LeadEnquiry.choice_outcome == ChoiceOutcome.WAITING.value,
        )
        .with_for_update(skip_locked=True)
    )


def _accept_one(db: Session, tenant_id: UUID, enquiry_id: UUID) -> str:
    """One choice, in this save: accepted as it was seen, or handed over."""
    enquiry = _still_waiting(db, tenant_id, enquiry_id)
    if enquiry is None:
        return ""
    now = datetime.now(UTC)
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    quote = db.scalar(
        select(Quote).where(
            Quote.tenant_id == tenant_id, Quote.id == enquiry.choice_quote_id
        )
    )
    if quote is None:
        _hand_over(db, enquiry, ChoiceOutcome.PERSON, "quote_gone")
        return ChoiceOutcome.PERSON.value
    if quote.status == QuoteStatus.ACCEPTED:  # a person got there first
        enquiry.choice_outcome = ChoiceOutcome.ORDERED
        return ChoiceOutcome.ORDERED.value
    if why := _why_not(db, ctx, enquiry, quote):
        _hand_over(db, enquiry, *why)
        return why[0].value
    # an account of theirs closed as never used is the one taken up again
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    unused = None
    if lead is not None and lead.party_id is not None:
        seen = accounts_seen(tenant_id).subquery()
        unused = db.scalar(
            select(seen.c.id)
            .where(seen.c.party_id == lead.party_id, seen.c.closed_unused.is_(True))
            .limit(1)
        )
    carry_out(
        ctx,
        Quote,
        "accept_choice",
        quote.id,
        key=Key("job", f"plan-choice:{enquiry.id}"),
    )
    order = _not_paid_first(db, quote.id, now)
    # from here the whole of it is asked, whatever is changed later
    order.choice_unpaid_days = int(
        resolve(db, PLAN_CHOICE_UNPAID_DAYS, tenant_id=tenant_id)
    )
    seen = accounts_seen(tenant_id).subquery()
    account = db.execute(
        select(seen.c.id, seen.c.created_at).where(seen.c.id == order.customer_ref)
    ).first()
    # opened by this save (both carry its time), or taken up again: only such
    # an account is ever closed by this road
    if account is not None and (
        account.id == unused or account.created_at == order.created_at
    ):
        order.choice_account_id = account.id
    enquiry.choice_outcome = ChoiceOutcome.ORDERED
    db.flush()
    return ChoiceOutcome.ORDERED.value


def _decide(sessions: Any, tenant_id: UUID, enquiry_id: UUID) -> str:
    """One choice in a save of its own. What accepting finds wrong undoes the
    whole save; a second save hands it to a person."""
    try:
        with sessions.transaction() as db:
            return _accept_one(db, tenant_id, enquiry_id)
    except _Left as left:
        why = str(left)
    except (
        InvalidSalesTransition,
        SalesConflict,
        ActionRefused,
        ConflictError,
        ForbiddenError,
    ):
        logger.warning("plan choice of %s not accepted", enquiry_id, exc_info=True)
        why = "not_possible"
    except Exception:
        logger.exception("plan choice of %s not decided", enquiry_id)
        with sessions.transaction() as db:
            enquiry = _still_waiting(db, tenant_id, enquiry_id)
            if enquiry is None or enquiry.choice_at is None:
                return "failed"
            at = enquiry.choice_at.replace(tzinfo=enquiry.choice_at.tzinfo or UTC)
            if at > datetime.now(UTC) - _STUCK:
                return "failed"  # tried again next run
        why = "fault"
    with sessions.transaction() as db:
        enquiry = _still_waiting(db, tenant_id, enquiry_id)
        if enquiry is None:
            return ""
        _hand_over(db, enquiry, ChoiceOutcome.PERSON, why)
    return ChoiceOutcome.PERSON.value


def _close_empty(sessions: Any, tenant_id: UUID, order_id: UUID) -> str:
    """The account of an ended order, closed if it never had anything, the set
    days after the job first saw the order ended. Looked at once; a fault (also
    a list of who is asked that can't be read) is tried again next run."""
    try:
        with sessions.transaction() as db:
            order = db.scalar(
                select(SalesOrder)
                .where(
                    SalesOrder.tenant_id == tenant_id,
                    SalesOrder.id == order_id,
                    SalesOrder.status == "cancelled",
                    SalesOrder.choice_account_looked_at.is_(None),
                )
                .options(lazyload("*"))
                .with_for_update(skip_locked=True)
            )
            if order is None or order.choice_account_id is None:
                return ""
            now = datetime.now(UTC)
            seen = order.choice_ended_seen_at
            if seen is None:
                order.choice_ended_seen_at = now
                return ""
            days = int(resolve(db, PLAN_CHOICE_CLOSE_DAYS, tenant_id=tenant_id))
            if seen.replace(tzinfo=seen.tzinfo or UTC) > now - timedelta(days=days):
                return ""
            kept = close_unused(
                db,
                scope=TenantScope(tenant_id),
                account_id=order.choice_account_id,
                reason=f"Order {order.number} by plan choice ended; "
                "nothing was ever on the account",
            )
            order.choice_account_looked_at = now
            return "kept" if kept else "closed"
    except Exception:
        logger.exception("account of order %s not looked at", order_id)
        return "failed"


def accept_choices(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Every minute: each choice still waiting is accepted or handed over, and
    the empty account of an ended order is closed."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        found = db.scalars(
            select(LeadEnquiry.id)
            .where(
                LeadEnquiry.tenant_id == tenant_id,
                LeadEnquiry.choice_outcome == ChoiceOutcome.WAITING.value,
            )
            .order_by(LeadEnquiry.choice_at)
            .limit(100)
        ).all()
        days = int(resolve(db, PLAN_CHOICE_CLOSE_DAYS, tenant_id=tenant_id))
        due = datetime.now(UTC) - timedelta(days=days)
        # one not yet seen, or whose days are over: waiting ones fill no batch
        ended = db.scalars(
            select(SalesOrder.id)
            .where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status == "cancelled",
                SalesOrder.choice_account_id.is_not(None),
                SalesOrder.choice_account_looked_at.is_(None),
                SalesOrder.choice_ended_seen_at.is_(None)
                | (SalesOrder.choice_ended_seen_at <= due),
            )
            .order_by(SalesOrder.created_at)
            .limit(100)
        ).all()
    ran = [_decide(sessions, tenant_id, enquiry_id) for enquiry_id in found]
    ran += [_close_empty(sessions, tenant_id, order_id) for order_id in ended]
    return JobOutcome(
        counters={
            name: ran.count(name)
            for name in ("ordered", "person", "refused", "closed", "kept", "failed")
        }
    )


def _no_held_address(
    db: Session, tenant_id: UUID, enquiry_id: UUID
) -> HeldAddress | None:
    """Staff make no such link: only the enquiry itself does."""
    return None


CHOICE: Final = LinkPurpose(
    code=PURPOSE,
    title=T("sales.plan_choice.title", "Choose a plan"),
    right="sales.lead.change",
    kind="lead_enquiry",
    fields=("name", "choice_outcome"),
    show=_show,
    address_of=_no_held_address,
    enquiry_address=_address,
    act=LinkAct(
        T("sales.plan_choice.press", "Order this plan"),
        _choose,
        fields=(("plan", T("sales.plan_choice.plan", "Plan"), "choice"),),
        choices={"plan": _choices},
        over=_over,
        note=_note,
    ),
)


def address_to(
    db: Session, tenant_id: UUID, enquiry_id: UUID, slot: str, channel: str
) -> str | None:
    """Where the message with the link goes."""
    return _address(db, tenant_id, enquiry_id) if channel == "email" else None


def _links_today(db: Session, tenant_id: UUID, address: str) -> int:
    """Links of this kind sent to one address in the last day."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(AccessLink)
            .where(
                AccessLink.tenant_id == tenant_id,
                AccessLink.purpose == PURPOSE,
                func.lower(AccessLink.address) == address.strip().lower(),
                AccessLink.created_at > datetime.now(UTC) - timedelta(days=1),
            )
        )
        or 0
    )


def offer_link(db: Session, tenant_id: UUID, enquiry_id: UUID) -> None:
    """After a public form: the link, where there is anything to choose."""
    found = _open_lead(db, tenant_id, enquiry_id)
    base = str(load_branding(db, tenant_id).get("app_url") or "").rstrip("/")
    if found is None or not base or not offers(db, tenant_id, found[1]):
        return
    if _links_today(db, tenant_id, str(found[0].email)) >= int(
        resolve(db, PLAN_CHOICE_LINKS_A_DAY, tenant_id=tenant_id)
    ):
        return  # the enquiry itself is taken and told as any other
    try:
        path = make_link(
            db, tenant_id=tenant_id, purpose=PURPOSE, record_id=enquiry_id, by=None
        )
    except LinkError:  # switched off, or not composed
        return
    raise_notice(
        db,
        tenant_id,
        NOTICE,
        key=f"{NOTICE.code}:{enquiry_id}",
        values={"link": base + path},
        addresses=((SOURCE, enquiry_id, "email"),),
    )


__all__ = [
    "CHOICE",
    "NOTICE",
    "PURPOSE",
    "SOURCE",
    "TEXT",
    "Offer",
    "accept_choices",
    "address_to",
    "needs_a_person",
    "offer_link",
    "offers",
    "stands",
]
