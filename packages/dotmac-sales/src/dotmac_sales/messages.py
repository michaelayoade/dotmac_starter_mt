"""What the enquirer, the customer and the lead's owner are told, and when.

Part of the sales with papers: the words and who gets them are message rules,
changed on screen like any other.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_customers import accounts_seen, party_of
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.role_rights import roles_with
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import NoticeType, get_rule, raise_notice
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_sales import definitions, paid
from dotmac_sales.handover import heard_on, left_total, why_untaken
from dotmac_sales.models import Lead, Quote, SalesOrder, SalesOrderLine
from dotmac_sales.settings import (
    LEAD_QUIET_DAYS,
    ORDER_PAY_LINK,
    SIGN_REMINDER_DAYS,
    UNTAKEN_TELL_DAYS,
)

logger = logging.getLogger(__name__)

_PER_RUN: Final = 500


def _notice(
    code: str,
    label: str,
    variable: str,
    sample: str,
    audience: str = "recipient",
    else_right: str | None = None,
) -> NoticeType:
    """One message and one reader: the customer's words never go to staff."""
    return NoticeType(
        code=code,
        label=label,
        variables=(variable,),
        audiences=(audience,),
        outside=(audience,) if audience == "recipient" else (),
        else_right=else_right,
        channels=("email",),
        stale_after_hours=0,
        sample={variable: sample},
    )


ENQUIRY_TAKEN: Final = _notice(
    "sales.enquiry_taken", "We have your enquiry", "name", "Ada"
)
ENQUIRY_NEW: Final = _notice(
    "sales.enquiry_new", "A new enquiry", "name", "Ada", "owner", "sales.lead.give"
)
QUOTE_ACCEPTED: Final = _notice(
    "sales.quote_accepted", "Your quote is accepted", "number", "Q-1"
)
QUOTE_WON: Final = NoticeType(
    code="sales.quote_won",
    label="A quote was accepted",
    #: ``name``: what was typed by the link, else who the quote is for.
    variables=("number", "name"),
    audiences=("owner",),
    outside=(),
    else_right="sales.order.change",
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "Q-1", "name": "Ada Obi"},
)
ORDER_TO_SIGN: Final = _notice(
    "sales.order_to_sign", "Please sign your order", "number", "SO-1"
)
QUOTE_LOST: Final = NoticeType(
    code="sales.quote_rejected",
    label="A quote was rejected",
    variables=("number", "reason"),
    audiences=("owner",),
    outside=(),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "Q-1", "reason": "Too dear"},
)
#: To staff only: the customer agreed, and a line of the order was not taken.
LINE_NOT_TAKEN: Final = NoticeType(
    code="sales.line_not_taken",
    label="An agreed line was not taken",
    variables=("number", "line", "reason"),
    audiences=("owner",),
    outside=(),
    else_right="sales.order.change",
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "SO-1", "line": "Home 50", "reason": "No VAT category"},
)
LEAD_QUIET: Final = _notice(
    "sales.lead_quiet",
    "A lead has gone quiet",
    "name",
    "Ada",
    "owner",
    "sales.lead.give",
)
ORDER_WHO: Final = _notice(
    "sales.order_who",
    "Who is this customer?",
    "number",
    "SO-1",
    "owner",
    "sales.order.change",
)
ORDER_HELD: Final = _notice(
    "sales.order_held",
    "A payment was taken back",
    "number",
    "SO-1",
    "owner",
    "sales.order.change",
)
ORDER_NOT_SERVED: Final = _notice(
    "sales.order_not_served",
    "A paid order is at a place we don't serve",
    "number",
    "SO-1",
    "owner",
    "sales.order.change",
)
ORDER_NOT_KNOWN: Final = _notice(
    "sales.order_coverage_not_known",
    "A paid order waits: coverage not known",
    "number",
    "SO-1",
    "owner",
    "sales.order.change",
)
#: To the customer who has paid for it.
ORDER_NOT_SERVED_CUSTOMER: Final = _notice(
    "sales.order_not_served_customer",
    "We can't serve your place at the moment",
    "number",
    "SO-1",
)
ORDER_ENDED: Final = _notice(
    "sales.order_ended", "An order ended unpaid", "number", "SO-1", "owner"
)
PAY_LINK_NOTICE: Final = _notice(
    "sales.pay_order", "Pay for your order", "link", "https://example.test/pay#1"
)
MONEY_BACK: Final = _notice(
    "sales.order_money_back",
    "Money taken back on an order",
    "number",
    "SO-1",
    "owner",
    "sales.order.change",
)
NEW_TOTAL: Final = NoticeType(
    code="sales.order_new_total",
    label="An order's total changed",
    variables=("number", "total", "currency"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "SO-1", "total": "10750.00", "currency": "NGN"},
)
CHOICE_TO_CONFIRM: Final = _notice(
    "sales.choice_to_confirm",
    "A chosen plan waits for a person",
    "number",
    "Q-1",
    "owner",
    else_right="sales.lead.give",
)
CHOICE_REFUSED: Final = _notice(
    "sales.choice_refused", "A chosen plan was not confirmed", "name", "Ada"
)
ACCOUNT_CLOSED: Final = NoticeType(
    code="sales.account_closed",
    label="A customer is back and their account is closed",
    variables=("number", "reason"),
    audiences=("owner",),
    outside=(),
    else_right="sales.order.change",
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "Q-1", "reason": "unused money of 100.00"},
)
ACCOUNT_CLOSED_CUSTOMER: Final = _notice(
    "sales.account_closed_customer", "We will contact you", "number", "Q-1"
)
NOT_LINKED: Final = NoticeType(
    code="sales.reseller_not_linked",
    label="An order's customer was not made the reseller's",
    variables=("number", "reason"),
    audiences=("owner",),
    outside=(),
    else_right="sales.order.change",
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "SO-1", "reason": "the reseller is suspended"},
)
NOTICES: Final = (
    CHOICE_TO_CONFIRM,
    CHOICE_REFUSED,
    NOT_LINKED,
    ACCOUNT_CLOSED,
    ACCOUNT_CLOSED_CUSTOMER,
    NEW_TOTAL,
    MONEY_BACK,
    ORDER_ENDED,
    PAY_LINK_NOTICE,
    ORDER_NOT_SERVED,
    ORDER_NOT_KNOWN,
    ORDER_NOT_SERVED_CUSTOMER,
    ORDER_HELD,
    ORDER_WHO,
    LEAD_QUIET,
    QUOTE_LOST,
    ENQUIRY_TAKEN,
    ENQUIRY_NEW,
    QUOTE_ACCEPTED,
    QUOTE_WON,
    ORDER_TO_SIGN,
    LINE_NOT_TAKEN,
)
#: What is sent until the organisation writes its own.
TEXTS: Final = (
    MessageText(
        CHOICE_TO_CONFIRM.code,
        "Quote {number}: a chosen plan waits for you",
        "A visitor chose a plan and it could not be confirmed by itself. Quote "
        "{number} is a draft: confirm it with them or tell them why not.",
    ),
    MessageText(
        CHOICE_REFUSED.code,
        "We could not confirm your order",
        "{name}, we could not confirm your order at the price you saw. Nothing "
        "is to be paid. We will contact you.",
    ),
    MessageText(
        NOT_LINKED.code,
        "Order {number}: not linked to the reseller",
        "The customer of order {number} was not made the reseller's: {reason}. "
        "If they are, link them on the reseller's page.",
    ),
    MessageText(
        ACCOUNT_CLOSED.code,
        "Quote {number}: the billing account is closed",
        "Quote {number} is accepted and the customer's billing account is closed: "
        "{reason}. Reopen it on the account's page.",
    ),
    MessageText(
        ACCOUNT_CLOSED_CUSTOMER.code,
        "Quote {number}: we will contact you",
        "Thank you for accepting quote {number}. We will contact you about your "
        "account before anything starts.",
    ),
    MessageText(
        NEW_TOTAL.code,
        "Order {number}: the total changed",
        "The tax on order {number} changed. Its total is now {currency} {total}.",
    ),
    MessageText(
        MONEY_BACK.code,
        "Order {number}: a payment was taken back",
        "A payment for order {number} was taken back. The order was not put back "
        "to waiting.",
    ),
    MessageText(
        ORDER_ENDED.code,
        "Order {number} ended unpaid",
        "Order {number} ended: nothing was paid in the time allowed.",
    ),
    MessageText(
        PAY_LINK_NOTICE.code,
        "Pay for your order",
        "Your order is ready to be paid: {link}",
    ),
    MessageText(
        ORDER_NOT_SERVED.code,
        "Order {number}: not sold at this place",
        "Coverage now says order {number} can't be served at its place. Nothing "
        "more is handed over; the price stands and nothing is cancelled.",
    ),
    MessageText(
        ORDER_NOT_KNOWN.code,
        "Order {number}: check the coverage",
        "Coverage of the place of order {number} is not known, so the order waits "
        "for a person. Nothing is cancelled.",
    ),
    MessageText(
        ORDER_NOT_SERVED_CUSTOMER.code,
        "Order {number}: we can't serve your place at the moment",
        "We have your payment for order {number}, but we can't serve the place it "
        "is for at the moment. Your order is not cancelled. We will contact you.",
    ),
    MessageText(
        ORDER_HELD.code,
        "Order {number}: the payment was taken back",
        "The payment for order {number} was taken back. The order waits again. "
        "Nothing already made or running was stopped.",
    ),
    MessageText(
        ORDER_WHO.code,
        "Order {number}: who is this?",
        "Order {number} was accepted by somebody who may be a customer already. "
        "Say who it is on the order; nothing is delivered until you do.",
    ),
    MessageText(
        LEAD_QUIET.code,
        "No contact with {name} lately",
        "Your lead {name} has had no contact for a while.",
    ),
    MessageText(
        QUOTE_LOST.code,
        "Quote {number} was rejected",
        "Quote {number} was rejected. The reason given: {reason}",
    ),
    MessageText(
        ENQUIRY_TAKEN.code,
        "We have your enquiry",
        "Thank you, {name}. We have your enquiry and will come back to you.",
    ),
    MessageText(ENQUIRY_NEW.code, "New enquiry: {name}", "{name} sent an enquiry."),
    MessageText(
        QUOTE_ACCEPTED.code,
        "Quote {number} is accepted",
        "Quote {number} is accepted. We will take it from here.",
    ),
    MessageText(
        QUOTE_WON.code,
        "Quote {number} was accepted",
        "Quote {number} was accepted. Name: {name}.",
    ),
    MessageText(
        LINE_NOT_TAKEN.code,
        "Order {number}: a line was not taken",
        "The customer agreed order {number} and the line '{line}' was not taken: "
        "{reason}. Nothing runs or is charged for it until that is put right.",
    ),
    MessageText(
        ORDER_TO_SIGN.code,
        "Please sign order {number}",
        "Sign in to your account and open Sign to sign order {number}.",
    ),
)


def _to(name: str, party_id: UUID | None) -> dict[str, Sequence[UUID]]:
    return {name: () if party_id is None else (party_id,)}


#: Whoever may give out leads hears of one nobody has.
_GIVE_LEADS: Final = "sales.lead.give"


def _unowned_roles(db: Session, tenant_id: UUID, owner: UUID | None) -> tuple[str, ...]:
    """Until the organisation names a role in the message rules."""
    if owner is not None or get_rule(db, tenant_id, ENQUIRY_NEW).roles:
        return ()
    return roles_with(db, tenant_id, _GIVE_LEADS)


def choice_to_confirm(db: Session, tenant_id: UUID, quote: Quote) -> None:
    """The lead's owner, else whoever gives out leads."""
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    owner = None if lead is None else lead.owner_id
    roles: tuple[str, ...] = ()
    if owner is None and not get_rule(db, tenant_id, CHOICE_TO_CONFIRM).roles:
        roles = roles_with(db, tenant_id, _GIVE_LEADS)
    raise_notice(
        db,
        tenant_id,
        CHOICE_TO_CONFIRM,
        key=f"{CHOICE_TO_CONFIRM.code}:{quote.id}",
        values={"number": quote.number},
        audiences=_to("owner", owner),
        roles=roles,
        about=("sales.quote", quote.id),
    )


def who_asked(db: Session, tenant_id: UUID, quote_id: UUID) -> None:
    """The lead's owner, else whoever may change orders."""
    order = db.scalar(
        select(SalesOrder).where(
            SalesOrder.tenant_id == tenant_id, SalesOrder.quote_id == quote_id
        )
    )
    if order is None:
        return
    lead = db.get(Lead, order.lead_id) if order.lead_id else None
    owner = lead.owner_id if lead is not None else None
    roles: tuple[str, ...] = ()
    if owner is None and not get_rule(db, tenant_id, ORDER_WHO).roles:
        roles = roles_with(db, tenant_id, "sales.order.change")
    raise_notice(
        db,
        tenant_id,
        ORDER_WHO,
        key=f"{ORDER_WHO.code}:{order.id}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=roles,
        about=("order", order.id),
    )


def line_not_taken(
    db: Session, tenant_id: UUID, order: SalesOrder, line: SalesOrderLine, why: str
) -> None:
    """Once per line, to the lead's owner, else whoever may change orders."""
    lead = db.get(Lead, order.lead_id) if order.lead_id else None
    owner = lead.owner_id if lead is not None else None
    roles: tuple[str, ...] = ()
    if owner is None and not get_rule(db, tenant_id, LINE_NOT_TAKEN).roles:
        roles = roles_with(db, tenant_id, "sales.order.change")
    raise_notice(
        db,
        tenant_id,
        LINE_NOT_TAKEN,
        key=f"{LINE_NOT_TAKEN.code}:{line.id}",
        values={
            "number": order.number,
            "line": line.description[:120],
            "reason": why.rstrip(".")[:200],
        },
        audiences=_to("owner", owner),
        roles=roles,
        about=("order", order.id),
    )


def _lately(
    db: Session,
    tenant_id: UUID,
    order: SalesOrder,
    line: SalesOrderLine,
    since: datetime,
) -> bool:
    """Counted from the later of the agreement and the day the seller heard of
    the line: a line is sold when its order is paid, which may be weeks after."""
    days = (
        None if order.quote is None else order.quote.accepted_at,
        heard_on(db, tenant_id, line),
    )
    return any(
        (day if day.tzinfo else day.replace(tzinfo=UTC)) >= since
        for day in days
        if day is not None
    )


def tell_untaken(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Agreed lines their seller has left, each order in a save of its own. A
    line taken late was never told of; one told of is not told again. Only of
    lines agreed or sold lately: not by the order's day, which is that of moving
    in."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    agreed = (
        SalesOrder.tenant_id == tenant_id,
        SalesOrder.status.in_(("waiting_payment", "confirmed")),
    )
    with sessions.transaction() as db:
        days = resolve(db, UNTAKEN_TELL_DAYS, tenant_id=tenant_id)
        since = datetime.now(UTC) - timedelta(days=days)
        found = db.scalars(
            select(SalesOrder.id).where(*agreed, SalesOrder.fulfilled_at.is_(None))
        ).all()
    told = 0
    for order_id in found:
        try:
            with sessions.transaction() as db:
                order = db.scalar(
                    select(SalesOrder).where(*agreed, SalesOrder.id == order_id)
                )
                if order is None:
                    continue
                for line in order.lines:
                    if line.status != "open":
                        continue
                    why = why_untaken(db, tenant_id, line)
                    if why and _lately(db, tenant_id, order, line, since):
                        line_not_taken(db, tenant_id, order, line, why)
                        told += 1
        except Exception:
            logger.exception("order %s: its untaken lines are not told", order_id)
    return JobOutcome(counters={"untaken": told})


def enquiry_taken(db: Session, tenant_id: UUID, enquiry_id: UUID, lead: Any) -> None:
    for notice, name, who, roles in (
        (ENQUIRY_TAKEN, "recipient", lead.party_id, ()),
        (
            ENQUIRY_NEW,
            "owner",
            lead.owner_id,
            _unowned_roles(db, tenant_id, lead.owner_id),
        ),
    ):
        raise_notice(
            db,
            tenant_id,
            notice,
            key=f"{notice.code}:{enquiry_id}",
            values={"name": lead.subject_label},
            audiences=_to(name, who),
            roles=roles,
            about=("sales.lead", lead.id),
        )


def order_held(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        ORDER_HELD,
        key=f"{ORDER_HELD.code}:{order.held_by}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )


def order_coverage_not_known(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        ORDER_NOT_KNOWN,
        key=f"{ORDER_NOT_KNOWN.code}:{order.id}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )


def _account(db: Session, tenant_id: UUID, account_id: UUID | None) -> Any:
    """``(party_id, name)`` of a customer account, asked of customers."""
    seen = accounts_seen(tenant_id).subquery()
    return db.execute(
        select(seen.c.party_id, seen.c.name).where(seen.c.id == account_id)
    ).first()


def order_not_served(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        ORDER_NOT_SERVED,
        key=f"{ORDER_NOT_SERVED.code}:{order.id}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )
    if order.customer_ref is None or paid.in_hand(db, order) <= 0:
        return
    account = _account(db, tenant_id, order.customer_ref)
    if account is not None:
        raise_notice(
            db,
            tenant_id,
            ORDER_NOT_SERVED_CUSTOMER,
            key=f"{ORDER_NOT_SERVED_CUSTOMER.code}:{order.id}",
            values={"number": order.number},
            audiences=_to("recipient", account.party_id),
            about=("sales.order", order.id),
        )


def order_ended(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        ORDER_ENDED,
        key=f"{ORDER_ENDED.code}:{order.id}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )


def money_back(db: Session, tenant_id: UUID, order: SalesOrder, row: UUID) -> None:
    lead_id = order.quote.lead_id
    lead = None if lead_id is None else db.get(Lead, lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        MONEY_BACK,
        key=f"{MONEY_BACK.code}:{order.id}:{row}",
        values={"number": order.number},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )


def send_link(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    """To the order's customer; nothing where that account isn't found. Without
    the application's address it stays owed, and the minute job tries again."""
    if not app_address(db, tenant_id) and _links_to_pay(db, tenant_id, order):
        order.pay_link_unsent = True
        return
    # nothing to pay onto yet (a closed account): owed, the minute job looks again
    if (
        _links_to_pay(db, tenant_id, order)
        and paid.CANNOT_BE_PAID
        and paid.CANNOT_BE_PAID[0](db, tenant_id, order)
    ):
        order.pay_link_unsent = True
        return
    account = _account(db, tenant_id, order.customer_ref)
    if account is not None:
        _send_pay_link(db, tenant_id, order, account.party_id)
    order.pay_link_unsent = False


def customer_named(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    """The order's customer is known and has its account: the pay link goes. In a
    save of its own, so a fault in sending takes nothing else back; the minute
    job tries it again."""
    try:
        with db.begin_nested():
            send_link(db, tenant_id, order)
    except Exception:
        logger.exception("pay link of order %s not sent", order.id)
        order.pay_link_unsent = True


def total_changed(db: Session, tenant_id: UUID, order: SalesOrder) -> None:
    account = (
        None
        if order.customer_ref is None
        else _account(db, tenant_id, order.customer_ref)
    )
    if account is not None:
        raise_notice(
            db,
            tenant_id,
            NEW_TOTAL,
            # a total may come back: each change is told
            key=f"{NEW_TOTAL.code}:{order.id}:{datetime.now(UTC).isoformat()}",
            values={
                "number": order.number,
                # cancelled lines are still in the accepted total
                "total": f"{left_total(order):,.2f}",
                "currency": order.currency,
            },
            audiences=_to("recipient", account.party_id),
            about=("sales.order", order.id),
        )


definitions.TOTAL_CHANGED[:] = [total_changed]
definitions.CUSTOMER_NAMED[:] = [customer_named]
paid.SEND_LINK[:] = [send_link]
paid.TAKEN_BACK_TOLD[:] = [money_back]
paid.ENDED_TOLD[:] = [order_ended]
paid.HELD_TOLD[:] = [order_held]
paid.NOT_SERVED_TOLD[:] = [order_not_served]
paid.NOT_KNOWN_TOLD[:] = [order_coverage_not_known]


def quote_rejected(db: Session, tenant_id: UUID, quote_id: UUID, reason: str) -> None:
    quote = db.get(Quote, quote_id)
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    raise_notice(
        db,
        tenant_id,
        QUOTE_LOST,
        key=f"{QUOTE_LOST.code}:{quote.id}",
        values={"number": quote.number, "reason": reason or "none given"},
        audiences=_to("owner", None if lead is None else lead.owner_id),
        about=("sales.quote", quote.id),
    )


def _served_notice(code: str, label: str) -> NoticeType:
    return NoticeType(
        code=code,
        label=label,
        variables=("stop",),
        audiences=("recipient",),
        outside=("recipient",),
        channels=("email",),
        stale_after_hours=0,
        sample={"stop": "https://example.test/served-notice#1"},
    )


WILL_TELL: Final = _served_notice("sales.will_tell_served", "We will tell you")
NOW_SERVED: Final = _served_notice("sales.now_served", "We now serve your address")
SERVED_NOTICES: Final = (WILL_TELL, NOW_SERVED)
SERVED_TEXTS: Final = (
    MessageText(
        WILL_TELL.code,
        "We will tell you when we serve your address",
        "You asked to be told when we serve your address. To stop this: {stop}",
    ),
    MessageText(
        NOW_SERVED.code,
        "We now serve your address",
        "We can now serve the address you asked about. To stop these messages: {stop}",
    ),
)


def send_served(db: Session, lead: Lead, notice: NoticeType, stop: str) -> bool:
    assert lead.party_id is not None and lead.tell_when_served_at is not None
    return bool(
        raise_notice(
            db,
            lead.tenant_id,
            notice,
            key=f"{notice.code}:{lead.id}:"
            f"{company_day(db, lead.tenant_id, lead.tell_when_served_at)}",
            values={"stop": stop},
            audiences={"recipient": (lead.party_id,)},
            about=("sales.lead", lead.id),
        )
    )


def _links_to_pay(db: Session, tenant_id: UUID, order: SalesOrder) -> bool:
    # no pay link is composed: its switch isn't registered either
    return bool(
        order.status == "waiting_payment"
        and paid.PAY_LINK
        and resolve(db, ORDER_PAY_LINK, tenant_id=tenant_id)
    )


def _send_pay_link(db: Session, tenant_id: UUID, order: SalesOrder, to: UUID) -> None:
    """Once, when the order is made. Off unless switched on."""
    if not _links_to_pay(db, tenant_id, order):
        return
    for make in paid.PAY_LINK:
        link = make(db, tenant_id, order)
        if link is None:
            return
        raise_notice(
            db,
            tenant_id,
            PAY_LINK_NOTICE,
            key=f"{PAY_LINK_NOTICE.code}:{order.id}",
            values={"link": link},
            audiences=_to("recipient", to),
            about=("sales.order", order.id),
        )


def account_closed(db: Session, tenant_id: UUID, quote_id: UUID, why: str) -> None:
    quote = db.get(Quote, quote_id)
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    owner = None if lead is None else lead.owner_id
    person = (
        None
        if quote.customer_id is None
        else party_of(db, tenant_id, quote.customer_id)
    )
    raise_notice(
        db,
        tenant_id,
        ACCOUNT_CLOSED,
        key=f"{ACCOUNT_CLOSED.code}:{quote.id}",
        values={"number": quote.number, "reason": why},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.quote", quote.id),
    )
    raise_notice(
        db,
        tenant_id,
        ACCOUNT_CLOSED_CUSTOMER,
        key=f"{ACCOUNT_CLOSED_CUSTOMER.code}:{quote.id}",
        values={"number": quote.number},
        audiences=_to("recipient", person),
        about=("sales.quote", quote.id),
    )


def not_linked(db: Session, tenant_id: UUID, order: SalesOrder, why: str) -> None:
    """To the lead's owner: the reseller written on it did not get the customer."""
    quote = db.get(Quote, order.quote_id)
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    owner = None if lead is None else lead.owner_id
    raise_notice(
        db,
        tenant_id,
        NOT_LINKED,
        key=f"{NOT_LINKED.code}:{order.id}",
        values={"number": order.number, "reason": why},
        audiences=_to("owner", owner),
        roles=_unowned_roles(db, tenant_id, owner),
        about=("sales.order", order.id),
    )


def quote_accepted(db: Session, tenant_id: UUID, quote_id: UUID) -> None:
    quote = db.get(Quote, quote_id)
    account = (
        None
        if quote.customer_id is None
        else _account(db, tenant_id, quote.customer_id)
    )
    lead = None if quote.lead_id is None else db.get(Lead, quote.lead_id)
    recipient = None if account is None else account.party_id
    if recipient is None and lead is not None:
        recipient = lead.party_id
    by = quote.accepted_typed_name or (
        account.name
        if account is not None
        else ""
        if lead is None
        else lead.subject_label
    )
    for notice, name, who, said in (
        (QUOTE_ACCEPTED, "recipient", recipient, {}),
        (QUOTE_WON, "owner", None if lead is None else lead.owner_id, {"name": by}),
    ):
        raise_notice(
            db,
            tenant_id,
            notice,
            key=f"{notice.code}:{quote.id}",
            values={"number": quote.number, **said},
            audiences=_to(name, who),
            about=("sales.quote", quote.id),
        )


definitions.ACCOUNT_CLOSED[:] = [account_closed]


def ask_to_sign(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Each confirmed order nobody signed: asked, and again every so many days
    (0: once). Where the app cannot say what is signed, nobody is asked."""
    if not definitions.SIGNED or not all(
        can(db, tenant_id) for can in definitions.SIGNABLE
    ):
        return 0
    orders = db.scalars(
        select(SalesOrder)
        .where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.status == "confirmed",
            SalesOrder.customer_ref.is_not(None),
        )
        .order_by(SalesOrder.created_at.desc())
        .limit(_PER_RUN)
    ).all()
    signed = definitions.SIGNED[0](db, tenant_id, [order.id for order in orders])
    days = int(resolve(db, SIGN_REMINDER_DAYS, tenant_id=tenant_id))
    today = company_day(db, tenant_id, now)
    seen = accounts_seen(tenant_id).subquery()
    held = {
        row.id: row
        for row in db.execute(
            select(seen.c.id, seen.c.party_id).where(
                seen.c.id.in_({o.customer_ref for o in orders})
            )
        )
    }
    accounts = {o.id: held.get(o.customer_ref) for o in orders}
    can_sign = definitions.with_sign_in(
        db, tenant_id, [a.party_id for a in accounts.values() if a and a.party_id]
    )
    asked = 0
    for order in orders:
        account = accounts[order.id]
        if order.id in signed or account is None or account.party_id not in can_sign:
            continue
        made = company_day(db, tenant_id, order.created_at)
        turn = (today - made).days // days if days > 0 else 0
        asked += bool(
            raise_notice(
                db,
                tenant_id,
                ORDER_TO_SIGN,
                key=f"sales.sign:{order.id}:{turn}",
                values={"number": order.number},
                audiences=_to("recipient", account.party_id),
                about=("sales.order", order.id),
            )
        )
    return asked


def remind_quiet_leads(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Each open lead with an owner and no contact for the set days: its owner
    is told once for that silence. A follow-up not yet due is contact planned."""
    days = int(resolve(db, LEAD_QUIET_DAYS, tenant_id=tenant_id))
    if days <= 0:
        return 0
    today = company_day(db, tenant_id, now)
    leads = db.scalars(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.owner_id.is_not(None),
            Lead.status.notin_(("won", "lost")),
            func.coalesce(Lead.last_contact_at, Lead.created_at)
            <= now - timedelta(days=days),
        )
        .order_by(func.coalesce(Lead.last_contact_at, Lead.created_at))
        .limit(_PER_RUN)
    ).all()
    tasks = (
        definitions.FOLLOW_UPS[0].state(
            db,
            tenant_id,
            [x.follow_up_task_id for x in leads if x.follow_up_task_id],
        )
        if definitions.FOLLOW_UPS
        else {}
    )
    told = 0
    for lead in leads:
        last = lead.last_contact_at or lead.created_at
        task = tasks.get(lead.follow_up_task_id)
        if task is not None:
            _, open_, due, done_at = task
            if open_ and due is not None and due >= today:
                continue
            if done_at is not None:
                last = max(last, done_at, key=lambda x: x.replace(tzinfo=None))
        if (today - company_day(db, tenant_id, last)).days < days:
            continue
        raise_notice(
            db,
            tenant_id,
            LEAD_QUIET,
            key=f"{LEAD_QUIET.code}:{lead.id}:{company_day(db, tenant_id, last)}",
            values={"name": lead.subject_label},
            audiences=_to("owner", lead.owner_id),
            about=("lead", lead.id),
        )
        told += 1
    return told


def remind_quiet_leads_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        told = remind_quiet_leads(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"told": told})


def ask_to_sign_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        asked = ask_to_sign(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"asked": asked})
