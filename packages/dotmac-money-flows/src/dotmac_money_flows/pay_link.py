"""The pay link on one invoice: a purpose on the kernel's link to one record.

No sign-in and no mailed code: the invoice's number, what is still to pay, and
"Pay". The payer types their own e-mail address; the customer's is neither sent
to the provider nor shown. Nothing is asked of a provider until somebody presses.

Compose ``module_with_pay_link`` in place of ``module_with_providers``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_billing import (
    NO_PAYING,
    bind_pay_link,
    invoice_facts,
    offered_accounts,
    settlements_that_paid,
)
from dotmac_integration import (
    payment_started,
)
from dotmac_kernel.access_links import (
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    make_link,
)
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.field_cleaning import clean_email
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.money import Money
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, outside_address
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import SettingsField
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_payments import (
    GAVE_NOTHING,
    confirmations_for,
    open_asks,
    open_asks_many,
    received_for,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows.chosen import CHECKING, INVOICE_TARGET, UNDER_WAY
from dotmac_money_flows.models import SettleInstance
from dotmac_money_flows.order_pay import (
    CUSTOMERS_PAY_IN_PORTAL,
    NOT_MADE,
    ORDER_PAGE,
    RIGHT,
    order_pay_purpose,
    word,
)
from dotmac_money_flows.order_port import ORDER_TARGET, OrderOwed, order_owed
from dotmac_money_flows.provider_money import (
    UNKNOWN_ASK_DAYS,
    UNKNOWN_CONTACT,
    MoneyRefused,
    _exposure,
    in_doubt,
    module_with_providers,
    open_ask_for,
    start_ask,
    usable_connection,
)

PURPOSE: Final = "money_flows.pay"
_PAGE: Final = "money_flows.payments"

WAIT = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="pay_link_wait_minutes",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=5,
    max_value=1440,
    label="Minutes a payment started from a pay link holds off a second one",
)
register_specs([WAIT])


_BAD_ADDRESS: Final = word("email", "Type your e-mail address")
_NOT_NOW: Final = word("not_now", "This can't be paid online now")
_OFF_HERE: Final = word("off_here", "Paying here is switched off. Pay by bank.")
_UNDER_WAY: Final = word("under_way", "A payment is under way. Try again later.")
_PREPARING: Final = word("preparing", "Being prepared. Press Pay again in a moment.")
_READY: Final = word("ready", "Ready. Go on to pay.")
_PAUSED: Final = word(
    "paused", "This isn't possible at the moment. Please try again later."
)
_CHECKING: Final = word(
    "checking",
    "We're checking this payment. Please don't pay again until we know.",
)
_BEING_PAID: Final = word(
    "being_paid", "This is already being paid. Try again in a moment."
)


def _checking(db: Session, tenant_id: UUID, asks: Sequence[Any]) -> LocalizedText:
    """What the payer reads of an unconfirmed payment: that it is checked, and
    once it has stood the setting's days, whom to contact."""
    doubtful = [a for a in asks if a.provider_state == "unknown"] or list(asks)
    days = int(resolve(db, UNKNOWN_ASK_DAYS, tenant_id=tenant_id))
    if not doubtful or datetime.now(UTC) - min(
        a.opened_at for a in doubtful
    ) < timedelta(days=days):
        return _CHECKING
    contact = str(resolve(db, UNKNOWN_CONTACT, tenant_id=tenant_id)).strip()
    return word(
        "checking_call",
        f"We couldn't confirm your payment. Please contact {contact or 'us'} "
        "before paying again.",
    )


def _standing_of(db: Session, tenant_id: UUID, asks: Sequence[Any]) -> str:
    found = ""
    for ask in asks:
        if ask.provider_state == "unknown" or (
            ask.provider_state not in (*GAVE_NOTHING, "paid")
            and in_doubt(db, tenant_id, ask.reference)
        ):
            return CHECKING
        if ask.provider_state in ("under_way", "paid"):
            found = UNDER_WAY
    return found


def standing(
    db: Session, tenant_id: UUID, target: str, invoice_id: UUID | None = None
) -> str:
    """``checking`` where an ask under ``target`` (and, with ``invoice_id``, of a
    choice holding it) went out and nobody knows the outcome, ``under_way`` where
    the provider has the money; else empty."""
    asks = open_asks(
        db,
        scope=TenantScope(tenant_id),
        target_reference=target,
        document_id=invoice_id,
    )
    return _standing_of(db, tenant_id, asks)


def invoice_standing(db: Session, tenant_id: UUID, invoice_id: UUID) -> str:
    """`standing` of one invoice, alone or among chosen ones."""
    return standing(db, tenant_id, f"{INVOICE_TARGET}{invoice_id}", invoice_id)


def _of_invoices(
    invoice_ids: Sequence[UUID],
) -> tuple[tuple[str, UUID | None], ...]:
    return tuple((f"{INVOICE_TARGET}{each}", each) for each in invoice_ids)


def invoice_standings(
    db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
) -> dict[UUID, str]:
    """`invoice_standing` of many, their asks read once; only those not empty."""
    found = open_asks_many(
        db, scope=TenantScope(tenant_id), wanted=_of_invoices(invoice_ids)
    )
    said = (
        (each, _standing_of(db, tenant_id, asks))
        for each, asks in zip(invoice_ids, found, strict=True)
    )
    return {each: word for each, word in said if word}


def started_lately(
    db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
) -> frozenset[UUID]:
    """Those a payment was started for within the waiting time: the payer may
    still be on the provider's page."""
    since = datetime.now(UTC) - timedelta(
        minutes=int(resolve(db, WAIT, tenant_id=tenant_id))
    )
    found = open_asks_many(
        db, scope=TenantScope(tenant_id), wanted=_of_invoices(invoice_ids)
    )
    return frozenset(
        each
        for each, asks in zip(invoice_ids, found, strict=True)
        if any(
            a.provider_state not in GAVE_NOTHING and a.opened_at >= since for a in asks
        )
    )


def received_on_invoices(
    db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
) -> dict[UUID, list[tuple[Money, Money, tuple[UUID, ...]]]]:
    """``(received, asked, chosen)`` of the confirmed payments of each invoice."""
    found = received_for(
        db, scope=TenantScope(tenant_id), wanted=_of_invoices(invoice_ids)
    )
    return {
        each: pairs for each, pairs in zip(invoice_ids, found, strict=True) if pairs
    }


def came_beside(db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
    """A booked payment for this invoice none of whose money went on it: a page
    left open was paid after the invoice had been paid another way."""
    scope = TenantScope(tenant_id)
    ((target, _),) = _of_invoices((invoice_id,))
    confirmed = confirmations_for(
        db, scope=scope, target=target, document_id=invoice_id
    )
    if not confirmed:
        return False
    booked = tuple(
        db.scalars(
            select(SettleInstance.settlement_id).where(
                SettleInstance.tenant_id == tenant_id,
                SettleInstance.confirmation_id.in_(confirmed),
                SettleInstance.settlement_id.is_not(None),
            )
        )
    )
    paid = settlements_that_paid(
        db, scope=scope, document_id=invoice_id, settlement_ids=booked
    )
    return bool(set(booked) - paid)


def transfer_waiting_note(
    db: Session, tenant_id: UUID, targets: Sequence[tuple[str, UUID | None]]
) -> LocalizedText | None:
    """A proof sent for one of ``(target, invoice)`` still waits: its first
    day. The payer is warned, not stopped."""
    sent = [
        ask.slip_since
        for asks in open_asks_many(db, scope=TenantScope(tenant_id), wanted=targets)
        for ask in asks
        if ask.slip_since is not None
    ]
    if not sent:
        return None
    day = company_day(db, tenant_id, min(sent))
    return word(
        "transfer_waiting",
        f"You sent proof of a transfer on {day.day} {day:%B %Y} that we are still "
        "looking at. Send another only if you have paid again.",
    )


def checking_note(
    db: Session, tenant_id: UUID, targets: Sequence[tuple[str, UUID | None]]
) -> LocalizedText | None:
    """What the payer reads where one of ``(target, invoice)`` is being
    checked; None where none is."""
    doubtful = [
        ask
        for asks in open_asks_many(db, scope=TenantScope(tenant_id), wanted=targets)
        if _standing_of(db, tenant_id, asks) == CHECKING
        for ask in asks
    ]
    return _checking(db, tenant_id, doubtful) if doubtful else None


def _payable(db: Session, tenant_id: UUID, invoice_id: UUID) -> Any:
    """The invoice's exposure while there is something to pay and a provider to
    pay it by; else None."""
    try:
        usable_connection(db, tenant_id)
        return _exposure(db, tenant_id, invoice_id)
    except MoneyRefused:
        return None


def _show(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> Mapping[str, object] | None:
    found = _payable(db, tenant_id, invoice_id)
    if found is None and not link_open(db, tenant_id, purpose):
        # paying here is off: what is owed is still read, without a provider
        try:
            found = _exposure(db, tenant_id, invoice_id)
        except MoneyRefused:
            return None
    facts = None if found is None else invoice_facts(db, tenant_id, invoice_id)
    if facts is None:
        return None
    number, _ = facts
    owing = found.collectible_receivable
    return {
        "document_number": number,
        "owing": f"{owing.currency.code} "
        f"{owing.amount:,.{owing.currency.minor_units}f}",
    }


def _address_of(values: Mapping[str, str]) -> str:
    address = str(values.get("email", "")).strip().lower()
    if len(address) > 254:
        raise LinkRefused(_BAD_ADDRESS)
    try:
        return clean_email(address)
    except ValueError:
        raise LinkRefused(_BAD_ADDRESS) from None


def _ask_payer(
    db: Session,
    tenant_id: UUID,
    *,
    account_id: UUID,
    target: str,
    amount: Money,
    pays_document: bool,
    address: str,
    theirs: tuple[str, ...],
    documents: Sequence[UUID] = (),
) -> LinkDone:
    """One open payment for ``target``: a second press gets the same one back
    while it is under way, and money the provider already has is never asked
    twice."""
    if outside_paused(db):  # no page is made or shown again (D-1558)
        raise LinkRefused(_PAUSED)
    mark = hashlib.sha256(f"{tenant_id}:{address}".encode()).hexdigest()
    home = outside_address(db, tenant_id, "/")
    back = home if home.startswith("http") else ""
    since = datetime.now(UTC) - timedelta(
        minutes=int(resolve(db, WAIT, tenant_id=tenant_id))
    )
    asks = open_asks(db, scope=TenantScope(tenant_id), target_reference=target)
    if any(ask.provider_state in ("under_way", "paid") for ask in asks):
        raise LinkRefused(_UNDER_WAY)
    try:
        for ask in asks:
            if ask.opened_at < since or ask.provider_state in GAVE_NOTHING:
                continue
            # the provider's page shows the address it was started with, so only
            # the one who typed it is taken there again
            if ask.payer_mark != mark or ask.requested != amount:
                raise LinkRefused(_UNDER_WAY)
            delivery = start_ask(
                db, tenant_id, ask.reference, ask.requested, address, back
            )
            started = payment_started(db, tenant_id=tenant_id, delivery_id=delivery)
            if started["state"] == "failed":
                continue
            if started["state"] == "unknown":
                raise LinkRefused(_checking(db, tenant_id, asks))
            url = started["checkout_url"]
            if url:
                return LinkDone(_READY, go_to=url, delivery_id=delivery)
            return LinkDone(_PREPARING, again=True)
        open_ask_for(
            db,
            tenant_id,
            account_id=account_id,
            target=target,
            amount=amount,
            pays_document=pays_document,
            payer_contact=address,
            payer_mark=mark,
            another_payer=address not in theirs,
            return_url=back,
            documents=documents,
            since=since,
            seen=tuple(ask.reference for ask in asks),
        )
    except ValueError as error:
        # an earlier payment whose outcome nobody knows yet
        if getattr(error, "code", "") == "checking":
            raise LinkRefused(_checking(db, tenant_id, asks)) from None
        if getattr(error, "code", "") == "being_paid":
            raise LinkRefused(_BEING_PAID) from None
        if getattr(error, "code", "") == "under_way":
            raise LinkRefused(_UNDER_WAY) from None
        if isinstance(error, MoneyRefused):
            raise LinkRefused(_NOT_NOW) from None
        raise
    return LinkDone(_PREPARING, again=True)


def _pay(
    db: Session, tenant_id: UUID, invoice_id: UUID, values: Mapping[str, str]
) -> LinkDone:
    if not link_open(db, tenant_id, purpose):
        raise LinkRefused(_OFF_HERE)
    address = _address_of(values)
    found = _payable(db, tenant_id, invoice_id)
    facts = None if found is None else invoice_facts(db, tenant_id, invoice_id)
    if facts is None:
        raise LinkRefused(_NOT_NOW)
    _, theirs = facts
    return _ask_payer(
        db,
        tenant_id,
        account_id=found.billing_account_id,
        target=f"{INVOICE_TARGET}{invoice_id}",
        amount=found.collectible_receivable,
        pays_document=True,
        address=address,
        theirs=tuple(theirs),
    )


def _order_payable(db: Session, tenant_id: UUID, order_id: UUID) -> OrderOwed | None:
    try:
        usable_connection(db, tenant_id)
    except MoneyRefused:
        return None
    owed = order_owed(db, tenant_id, order_id)
    if owed is None or not owed.waiting or not owed.owing.is_positive:
        return None
    return owed


def show_order(
    db: Session, tenant_id: UUID, order_id: UUID
) -> Mapping[str, object] | None:
    """The order's number and the amount; no name, address or telephone."""
    owed = _order_payable(db, tenant_id, order_id)
    if owed is None and not resolve(db, CUSTOMERS_PAY_IN_PORTAL, tenant_id=tenant_id):
        found = order_owed(db, tenant_id, order_id)
        if found is not None and found.waiting and found.owing.is_positive:
            owed = found
    if owed is None:
        return None
    owing = owed.owing
    return {
        "number": owed.number,
        "to_pay": f"{owing.currency.code} {owing.amount:,.{owing.currency.minor_units}f}",
    }


def pay_order(
    db: Session, tenant_id: UUID, order_id: UUID, values: Mapping[str, str]
) -> LinkDone:
    if not resolve(db, CUSTOMERS_PAY_IN_PORTAL, tenant_id=tenant_id):
        raise LinkRefused(_OFF_HERE)
    address = _address_of(values)
    owed = _order_payable(db, tenant_id, order_id)
    if owed is None:
        raise LinkRefused(_NOT_NOW)
    return _ask_payer(
        db,
        tenant_id,
        account_id=owed.billing_account_id,
        target=f"{ORDER_TARGET}{order_id}",
        amount=owed.owing,
        pays_document=False,
        address=address,
        theirs=owed.payer_addresses,
    )


def _by_bank(db: Session, tenant_id: UUID, currency: str) -> str:
    """What a pay link says while paying here is switched off."""
    keys = ("bank_name", "account_name", "account_reference", "routing_code")
    said = "; ".join(
        ", ".join(str(found[key]) for key in keys if found.get(key))
        for found in offered_accounts(db, tenant_id, currency)
    )
    if not said:
        return "Paying here is switched off. Ask us how to pay by bank."
    return f"Paying here is switched off. Pay by bank transfer to: {said}."


def _held(
    db: Session, tenant_id: UUID, target: str, invoice_id: UUID | None = None
) -> str:
    """What a link says in place of the bank details while a payment for this may
    still arrive, so that nobody pays twice; else empty."""
    if note := checking_note(db, tenant_id, [(target, invoice_id)]):
        return note.default
    since = datetime.now(UTC) - timedelta(
        minutes=int(resolve(db, WAIT, tenant_id=tenant_id))
    )
    if standing(db, tenant_id, target, invoice_id) == UNDER_WAY or any(
        ask.opened_at >= since and ask.provider_state not in GAVE_NOTHING
        for ask in open_asks(
            db,
            scope=TenantScope(tenant_id),
            target_reference=target,
            document_id=invoice_id,
        )
    ):
        return _UNDER_WAY.default
    return ""


def _invoice_by_bank(db: Session, tenant_id: UUID, invoice_id: UUID) -> str:
    if held := _held(db, tenant_id, f"{INVOICE_TARGET}{invoice_id}", invoice_id):
        return held
    owing = _exposure(db, tenant_id, invoice_id).collectible_receivable
    return _by_bank(db, tenant_id, owing.currency.code)


def _order_by_bank(db: Session, tenant_id: UUID, order_id: UUID) -> str:
    if held := _held(db, tenant_id, f"{ORDER_TARGET}{order_id}"):
        return held
    owed = order_owed(db, tenant_id, order_id)
    return _by_bank(db, tenant_id, "" if owed is None else owed.owing.currency.code)


purpose: Final = LinkPurpose(
    code=PURPOSE,
    title=word("title", "Pay an invoice"),
    right=RIGHT,
    kind="billing_invoice",
    fields=("document_number", "owing"),
    show=_show,
    code_asked=False,
    follows=CUSTOMERS_PAY_IN_PORTAL,
    closed_reason=NOT_MADE,
    when_closed=_invoice_by_bank,
    act=LinkAct(
        word("pay", "Pay"),
        _pay,
        fields=(("email", word("your_email", "Your e-mail address"), "email"),),
    ),
    days=30,
)


def _make(ctx: ListContext, invoice_id: UUID) -> str:
    """A new link, as a whole address; an earlier one ends."""
    if not link_open(ctx.db, ctx.tenant_id, purpose):
        raise ActionRefused(word("not_made", NOT_MADE))
    if _payable(ctx.db, ctx.tenant_id, invoice_id) is None:
        raise ActionRefused(NO_PAYING)
    _withdraw(ctx, invoice_id)
    try:
        path = make_link(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=PURPOSE,
            record_id=invoice_id,
            by=UUID(str(ctx.actor_id)),
        )
    except LinkError:
        raise ActionRefused(NO_PAYING) from None
    address = outside_address(ctx.db, ctx.tenant_id, path)
    if not address.startswith("http"):
        raise ActionRefused(ADDRESS_NOT_SET)
    return address


def _withdraw(ctx: ListContext, invoice_id: UUID) -> None:
    end_links(ctx.db, tenant_id=ctx.tenant_id, purpose=PURPOSE, record_id=invoice_id)


def _can_pay(db: Session, tenant_id: UUID) -> bool:
    """The link is open and a provider would take a payment now. Reading only:
    billing asks while it shows what an invoice would say."""
    if not link_open(db, tenant_id, purpose):
        return False
    try:
        usable_connection(db, tenant_id, keep=False)
    except MoneyRefused:
        return False
    return True


bind_pay_link(_make, _withdraw, _can_pay)
ORDER_PAGE[:] = [(show_order, pay_order, _order_by_bank)]


def _fields() -> tuple[SettingsField, ...]:
    return tuple(
        SettingsField(
            spec.domain.value,
            spec.key,
            "number",
            section="money",
            checks=(),
        )
        for spec in (WAIT, *purpose.settings())
    )


module_with_pay_link: Final = replace(
    module_with_providers,
    dependencies=tuple(
        dict.fromkeys((*module_with_providers.dependencies, "integration"))
    ),
    link_purposes=(*module_with_providers.link_purposes, purpose),
    settings_pages=tuple(
        replace(page, fields=(*page.fields, *_fields())) if page.code == _PAGE else page
        for page in module_with_providers.settings_pages
    ),
)

__all__ = [
    "PURPOSE",
    "RIGHT",
    "WAIT",
    "module_with_pay_link",
    "order_pay_purpose",
    "purpose",
]
