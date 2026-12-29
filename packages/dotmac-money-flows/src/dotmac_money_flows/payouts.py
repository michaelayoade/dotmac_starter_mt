"""Record what a provider paid out, offer it to the bank matching and book it.

Called by Payments' "Record a payout". The payout is saved by Payments. Where the
application has banking and the bank account is named, its net sum becomes one
entry the bank line can be matched with; that asks the person's banking right.
Billing books it (D-607): the bank gets the net, the fee is a cost and the
provider's account falls. A payout that can't be booked is saved all the same,
says why, and is on the exceptions page until it is.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_billing import (
    BillingPorts,
    BillingRuleViolation,
    BookPayout,
    UnbookPayout,
    billing_commands,
    payout_booking_standing,
)
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.booking import bound_ledger, has_books
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, lock_together
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_payments import (
    Payout,
    account_question_open,
    also_on_another_account,
    hold_payout,
    hold_provider_payouts,
    may_be_taken_off,
    note_not_booked,
    payout_of,
    record_provider_payout,
    withdraw_provider_payout,
)

from dotmac_money_flows._billing_road import answer_billing, run_billing
from dotmac_money_flows.documents import BANK_ENTRIES_POINT
from dotmac_money_flows.provider_money import MoneyRefused

RECORD: Final = "payments.payout.record"  # payments declares it
BOOK: Final = "billing.payout.book"
UNBOOK: Final = "billing.payout.unbook"


class PayoutRefused(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _has(ctx: ListContext, code: str) -> bool:
    try:
        _require(ctx, code)
    except PayoutRefused:
        return False
    return True


def _require(ctx: ListContext, code: str) -> None:
    """The signed-in person's own right; what the caller says it holds is not
    read."""
    person: Any = signed_in_person(ctx.db)
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if person is None or tenant is None or str(person.id) != ctx.actor_id:
        raise PayoutRefused("not_allowed")
    if not authorize_party(ctx.db, tenant=tenant, party=person, code=code):
        raise PayoutRefused("not_allowed")


def record_payout(
    ctx: ListContext, payout: Payout, *, bank_account_id: UUID | None = None
) -> UUID:
    """The same payout again changes nothing. The caller commits."""
    _require(ctx, RECORD)
    hold_provider_payouts(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        provider_type=payout.provider_type,
        currency=payout.currency,
    )
    payout_id = record_provider_payout(
        ctx.db, scope=TenantScope(ctx.tenant_id), payout=payout
    )
    if bank_account_id is not None:
        _note(ctx, payout_id, payout, bank_account_id)
    _book(ctx, payout_id, bank_account_id)
    return payout_id


def _note(
    ctx: ListContext, payout_id: UUID, payout: Payout, bank_account_id: UUID
) -> None:
    """The entry the bank line is matched with."""
    bank = _bank_entries()
    if bank is None:
        raise MoneyRefused("no_bank")
    bank.record_in(
        ctx,
        bank_account_id,
        day=payout.paid_on,
        amount=Money(payout.net, currency(payout.currency)),
        source_ref=f"payments.payout:{payout_id}",
        description=f"{payout.provider_type} payout",
        reference=payout.payout_reference,
    )


def book_payout(
    ctx: ListContext, payout_id: UUID, *, bank_account_id: UUID | None = None
) -> None:
    """Book a payout recorded earlier, on the day the bank was paid. The caller
    commits."""
    _require(ctx, BOOK)
    scope = TenantScope(ctx.tenant_id)
    hold_payout(ctx.db, scope=scope, payout_id=payout_id)
    payout = payout_of(ctx.db, scope=scope, payout_id=payout_id)
    bank = _bank_entries()
    source = f"payments.payout:{payout_id}"
    if (
        bank is not None
        and bank_account_id is not None
        and not bank.has_entry(ctx, source)
    ):
        _note(ctx, payout_id, payout, bank_account_id)
    _book(ctx, payout_id, bank_account_id)


def _book(ctx: ListContext, payout_id: UUID, bank_account_id: UUID | None) -> None:
    """Book it, or keep why not."""
    scope = TenantScope(ctx.tenant_id)
    standing = payout_booking_standing(ctx.db, ctx.tenant_id, payout_id)
    if standing is not None:
        # booked by billing and not yet in the books: the reason stays
        if not has_books() or bound_ledger().booked(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner="billing",
            kind="payout",
            document_id=standing,
        ):
            note_not_booked(ctx.db, scope=scope, payout_id=payout_id, why="")
        return
    why = _why_not(ctx, payout_id, bank_account_id)
    note_not_booked(ctx.db, scope=scope, payout_id=payout_id, why=why)


def _why_not(ctx: ListContext, payout_id: UUID, bank_account_id: UUID | None) -> str:
    """Books the payout and answers ""; or says why it waits."""
    if not _has(ctx, BOOK):
        return "waits for somebody who may book a payout"
    scope = TenantScope(ctx.tenant_id)
    payout = payout_of(ctx.db, scope=scope, payout_id=payout_id)
    if payout.taken_off > max(
        may_be_taken_off(ctx.db, scope=scope, payout_id=payout_id), Decimal(0)
    ):
        return "more is taken off than Payments knows was given back"
    if account_question_open(ctx.db, scope=scope, provider=payout.provider_type):
        return "first say whether the provider's connection is the same account"
    # its own payment may be the other account's: a person says first
    if also_on_another_account(
        ctx.db,
        scope=scope,
        provider_type=payout.provider_type,
        references=[line.external_reference for line in payout.lines],
    ):
        return "a payment in it was also reported by another merchant account"
    bank = _bank_entries()
    bank_ref, account = f"payout:{payout.provider_type}", ""
    if bank is not None:
        if bank_account_id is None:
            return "say the bank account"
        on = bank.account_of_entry(ctx, f"payments.payout:{payout_id}")
        if on is not None and on != bank_account_id:
            return "its bank entry is on another bank account"
        bank_ref, account = bank.named(ctx, bank_account_id)
        if bank.taken_otherwise(
            ctx,
            bank_account_id,
            day=payout.paid_on,
            amount=Money(payout.net, currency(payout.currency)),
            source_ref=f"payments.payout:{payout_id}",
        ):
            return (
                "its line on the bank statement is already accounted for: match "
                "this payout with its own line, then book it"
            )
    command = BookPayout(
        payout_id=payout_id,
        provider_type=payout.provider_type,
        reference=payout.payout_reference,
        currency=payout.currency,
        paid_on=payout.paid_on,
        net=payout.net,
        lines=tuple((line.external_reference, line.gross) for line in payout.lines),
        taken_off=payout.taken_off,
        brought_back=payout.brought_back,
        bank_ref=bank_ref,
        actor_ref=ctx.actor_id,
        bank_account_id=_as_id(account),
    )
    try:
        with conflict_savepoint(ctx.db):
            answer = answer_billing(
                ctx.db,
                scope,
                BOOK,
                command,
                key=f"payout:{uuid4()}",
                at=ctx.now,
            )
    except BillingRuleViolation as refusal:
        return str(refusal)
    # without books nothing refused it: the day's total takes it
    if has_books() and answer.in_books is False:
        return "the books could not take it: see what is not booked"
    return ""


def _as_id(said: str) -> UUID | None:
    try:
        return UUID(said)
    except ValueError:
        return None


def _bank_entries() -> Any:
    """Banking's part, where the application has it."""
    found = active_contributions(BANK_ENTRIES_POINT)
    if not found:
        return None
    partner: Any = found[0]
    return partner.target


def withdraw_payout(ctx: ListContext, payout_id: UUID, why: str) -> None:
    """Take back a payout typed wrongly: first its bank entry, which banking
    refuses while something is matched with it. The caller commits."""
    _require(ctx, RECORD)
    # locked before the booking is looked for: nobody books it meanwhile
    hold_payout(ctx.db, scope=TenantScope(ctx.tenant_id), payout_id=payout_id)
    booked = payout_booking_standing(ctx.db, ctx.tenant_id, payout_id)
    bank = _bank_entries()
    source = f"payments.payout:{payout_id}"
    if booked is not None:
        # the books first: whoever may not undo the booking may not take it back
        unbook = UnbookPayout(booked, company_day(ctx.db, ctx.tenant_id, ctx.now), why)
        if bank is not None:
            # the booking and the bank entry locked together, before either runs
            lock_together(
                ctx,
                [
                    (
                        billing_commands(BillingPorts())[UNBOOK],
                        unbook,
                        Key("form", "locks"),
                    ),
                    *bank.locks_to_take_back(ctx, source),
                ],
            )
        run_billing(
            ctx.db,
            TenantScope(ctx.tenant_id),
            UNBOOK,
            unbook,
            key=f"payout-back:{booked}",
            at=ctx.now,
        )
    if bank is not None:
        bank.take_back(ctx, source, why)
    withdraw_provider_payout(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        payout_id=payout_id,
        actor_id=UUID(str(ctx.actor_id)),
        why=why,
    )
