"""Money moved by hand, as declared actions: record a payment, use unused money
on an invoice, void an invoice, take back a payment that bounced.

Each runs one of billing's commands, which books in the same save, under that
command's own right. What it comes to is shown before the press and worked out
again under the account's lock: if it changed, nothing is done.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.access_links import end_links
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.display import company_currency, company_day, company_zone
from dotmac_kernel.exceptions import DomainError, ForbiddenError
from dotmac_kernel.list_action import ActionForbidden, over_many
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.models import AccessLink
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_billing import (
    account_closing,
    account_gift,
    account_holder,
    approval,
    holds,
    models,
    money_back,
    passing,
    payment_banks,
    service,
)
from dotmac_billing.account_gift import obstacles, open_gift
from dotmac_billing.account_holder import (
    account_in_words,
    customer_name,
    customer_names,
)
from dotmac_billing.commands import (
    ApplyAvailableCreditCommand,
    DeallocationCommand,
    ReverseWithholdingDischarge,
)
from dotmac_billing.contracts import AcceptSettlementV2, SettlementFundingLane
from dotmac_billing.documents import Numbers
from dotmac_billing.errors import BillingError, BillingRuleViolation
from dotmac_billing.money_commands import (
    BillingPorts,
    ChangeGift,
    ClaimWithholding,
    CloseAccount,
    CorrectHolder,
    GiveCustomer,
    GiveMoneyBack,
    ReleaseWithholdingComponent,
    ReopenAccount,
    VoidDocument,
    _person_may,
    billing_commands,
)
from dotmac_billing.month import NOT_BILLED
from dotmac_billing.named_invoice import NO_SUCH_INVOICE, put_on_invoice
from dotmac_billing.paid_twice import reference_in_words, whose_account
from dotmac_billing.pay_back import asked_of, excess_rows, out_lines, stopping
from dotmac_billing.withholding_release import get_withholding_component_position

#: ``() -> the numbering provider``: billing's own, which asks the numbering
#: module. A prepaid customer's invoice gets a credit note when its money is
#: taken back.
NUMBERING: Final[list[Callable[[], Any]]] = [Numbers]

_SOURCE: Final = "by_hand"
_EVIDENCE: Final = "recorded_by_hand"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.money.{code}", english)


_NOT_POSSIBLE: Final = _word("not_possible", "This is not possible now")
_AMOUNT: Final = _word("amount_wrong", "That amount is not possible here")
_LATER: Final = _word("day_to_come", "The payment's day is still to come")
_NOTHING_UNUSED: Final = _word("nothing_unused", "There is no unused money to use")
_PAYER: Final = _word("payer", "Say who paid and their name, or neither")
_TWICE: Final = _word(
    "paid_twice", "This money seems to be in already. Say why it is another payment."
)
_BANK_NOT_SAID: Final = _word(
    "bank_not_said", "Say which bank it came into, or choose 'Not known yet'"
)
_BANK_UNKNOWN: Final = _word(
    "bank_unknown", "There is no such bank account for this currency"
)
_BANK_SAME: Final = _word("bank_same", "It names that bank already")
_BANK_PASSED: Final = _word(
    "bank_passed", "Say the bank on the payment it was passed from"
)
_BANK_NOT_BY_HAND: Final = _word(
    "bank_not_by_hand", "This money did not come into a bank by itself"
)
_BANK_GIVEN_BACK: Final = _word(
    "bank_given_back", "Money of this payment was given back: its bank stays"
)
_BANK_MATCHED: Final = _word(
    "bank_matched", "It is matched with a bank line: undo that match first"
)
_BANK_BOOKED: Final = _word(
    "bank_line_booked",
    "A bank line of this amount was already booked to this bank: take that "
    "booking back and match it, or say why this is other money",
)
_NO_REGISTER: Final = _word(
    "tax_register_absent",
    "The invoice's tax is in the tax register, which is not answering. Nothing "
    "was changed.",
)
_PAID_ON_IT: Final = _word(
    "void_paid", "Money is used on it. Take the money off the invoice first."
)
_CREDITED: Final = _word(
    "void_credited",
    "A credit note stands on this invoice. Make a credit note for the rest, or "
    "void the credit note first.",
)
_WITHHELD: Final = _word("void_withheld", "Reverse the withheld tax first")
_GOODWILL_ON_IT: Final = _word("void_goodwill", "Take the goodwill off it first")
_CREDIT_NOTE: Final = _word(
    "void_needs_credit_note", "Money is paid on it. Make a credit note instead."
)
_BY_HAND: Final = _word("void_by_hand", "Bill it by hand: choose no")
_CANT_HOLD: Final = _word(
    "void_cant_hold", "This period can't be kept off the next run yet"
)
_CREDIT_TAX: Final = _word(
    "credit_tax_over",
    "That takes off more tax than this invoice still carries. Credit all that "
    "is left on the whole invoice, without choosing a line.",
)
_SAY_AGAIN: Final = _word("void_say_again", "Say whether to bill the period again")
_REFERENCE_USED: Final = _word(
    "reference_used", "This reference is already used by another payment"
)
_PART: Final = _word(
    "part_of_anothers",
    "Someone else paid this: take it back from their payment for others",
)
_PART_USED: Final = _word("part_used", "The customer has used this money since")
_PART_CHANGED: Final = _word(
    "part_changed",
    "Part of this was freed or has gone back. Take the money off the invoice: what "
    "is freed goes back to who paid by itself.",
)
_PAID_BY_ANOTHER: Final = _word(
    "paid_by_another",
    "Another customer paid this, so it can't be billed again. Make a credit note "
    "instead: their money then goes back to them.",
)
#: The row a preview adds where freed money is another customer's.
GOES_BACK: Final = "Goes back to who paid for the customer"
_HELD: Final = _word("held", "Money is held for a charge that is already paid")
_AFTER_BOUNCED: Final = _word(
    "after_bounce",
    "A payment of this customer did not come in. Match it to its bank line, "
    "or say why.",
)
_TAKEN_BACK: Final = _word(
    "taken_back_already",
    "Money of this payment was taken back before. Look at what is listed and say "
    "whether this is another one.",
)
_PAID_BACK_TOO: Final = _word(
    "bounced.paid_back_too",
    "More would be taken than this payment still holds. Tick 'count it as our "
    "loss', or record nothing.",
)
_RETURNED_TAKEN: Final = _word(
    "bounced.returned_pay_back",
    "A pay-back of this payment was taken back as well, and the bank has since "
    "returned it. Take that entry back first, or record the pay-back as sent "
    "again.",
)
_LOSS_RIGHT: Final = _word(
    "bounced.loss_right",
    "Counting it as our loss needs the right to book a payment provider's payout.",
)
_LOSS_FOREIGN: Final = _word(
    "bounced.loss_foreign",
    "A loss in another currency is not recorded here. Take back only what the "
    "payment still holds, and give the rest to your accountant.",
)
_MANY_PART: Final = _word(
    "void_many_part",
    "Something is paid, credited or taken off it. Cancel it by itself.",
)
_MANY_DRAFT: Final = _word("void_many_draft", "It was not issued")
_MANY_OPENING: Final = _word("void_many_opening", "It was brought in at the start")
_MANY_PERIOD: Final = _word(
    "void_many_period", "It bills a service period. Cancel it by itself."
)
_MANY_MONTH: Final = _word(
    "void_many_month",
    "Its month is over. Cancel it by itself or make a credit note.",
)
_MANY_OFF: Final = _word("void_many_off", "Cancelling together is switched off")
_MANY_PAYING: Final = _word(
    "void_many_paying",
    "It is being paid online now. Cancel it by itself, or wait.",
)
_REFUSALS: Final = (
    _AFTER_BOUNCED,
    _TAKEN_BACK,
    _PAID_BACK_TOO,
    _LOSS_RIGHT,
    _LOSS_FOREIGN,
    _RETURNED_TAKEN,
    _BANK_UNKNOWN,
    _BANK_NOT_SAID,
    _BANK_SAME,
    _BANK_PASSED,
    _BANK_NOT_BY_HAND,
    _BANK_GIVEN_BACK,
    _BANK_MATCHED,
    _BANK_BOOKED,
    _MANY_OFF,
    _MANY_PAYING,
    _MANY_PART,
    _MANY_DRAFT,
    _MANY_OPENING,
    _MANY_PERIOD,
    _MANY_MONTH,
    *approval.WORDS,
    _HELD,
    _PART,
    _PART_USED,
    _PART_CHANGED,
    _PAID_BY_ANOTHER,
    _REFERENCE_USED,
    _NOT_POSSIBLE,
    _AMOUNT,
    _LATER,
    _NOTHING_UNUSED,
    _PAYER,
    _TWICE,
    _PAID_ON_IT,
    _CREDITED,
    _WITHHELD,
    _GOODWILL_ON_IT,
    _SAY_AGAIN,
    _BY_HAND,
    _CANT_HOLD,
    _CREDIT_NOTE,
    _CREDIT_TAX,
    _NO_REGISTER,
    _BANK_UNKNOWN,
    _BANK_NOT_SAID,
    _BANK_SAME,
    _BANK_PASSED,
    _BANK_NOT_BY_HAND,
    _BANK_GIVEN_BACK,
    _BANK_MATCHED,
    _BANK_BOOKED,
)
_SAID: Final = {
    "billing.money_held": _HELD,
    "billing.part_of_anothers": _PART,
    "billing.part_used": _PART_USED,
    "billing.part_changed": _PART_CHANGED,
    "billing.void_paid_by_another": _PAID_BY_ANOTHER,
    "billing.payer_unclear": _PAYER,
    "billing.paid_into_unknown": _BANK_UNKNOWN,
    "billing.paid_into_not_said": _BANK_NOT_SAID,
    "billing.paid_into_same": _BANK_SAME,
    "billing.paid_into_passed": _BANK_PASSED,
    "billing.paid_into_not_by_hand": _BANK_NOT_BY_HAND,
    "billing.paid_into_given_back": _BANK_GIVEN_BACK,
    "billing.paid_into_matched": _BANK_MATCHED,
    "billing.paid_into_booked": _BANK_BOOKED,
    "billing.paid_twice": _TWICE,
    "billing.after_bounce": _AFTER_BOUNCED,
    "billing.taken_back_already": _TAKEN_BACK,
    "billing.loss_not_said": _PAID_BACK_TOO,
    "billing.loss_not_yours": _LOSS_RIGHT,
    "billing.provider_loss_foreign": _LOSS_FOREIGN,
    "billing.pay_back_returned_taken_back": _RETURNED_TAKEN,
    "billing.taken_back_changed": _NOT_POSSIBLE,
    "billing.tax_register_absent": _NO_REGISTER,
    "billing.void_has_allocations": _PAID_ON_IT,
    "billing.void_has_credits": _CREDITED,
    "billing.void_has_withholding": _WITHHELD,
    "billing.void_has_non_cash_credit": _GOODWILL_ON_IT,
    "billing.void_needs_credit_note": _CREDIT_NOTE,
    "billing.credit_tax_exceeds_invoice": _CREDIT_TAX,
}


def _run(
    ctx: ListContext,
    name: str,
    value: Any,
    part: str = "",
    *,
    right: str = "",
    press: str = "",
    permissions: Any = None,
) -> None:
    """``part`` tells the runs of one press apart. ``right``: the command asks
    this one instead of staff's, for an owner's action of an outsider on their
    own record; ``press``: that press."""
    ports = BillingPorts(
        numbering=NUMBERING[0]() if NUMBERING else None,
        confirmation_evidence=frozenset({_EVIDENCE}),
        permissions=permissions,
    )
    try:
        press = press or ctx.key
        key = f"{press}:{part}" if part else press
        command = billing_commands(ports)[name]
        if right:
            command = replace(command, permission=right)
        run_command(ctx, command, value, Key("form", key))
    except ForbiddenError:
        raise ActionForbidden(name.replace(".", "_")) from None
    except BillingError as error:
        if error.code == "billing.reference_in":
            raise SaidRefusal(
                reference_in_words(
                    ctx.db, ctx.tenant_id, error.details["other"], UUID(ctx.actor_id)
                )
            ) from None
        raise ActionRefused(_SAID.get(error.code, _NOT_POSSIBLE)) from None
    except DomainError:
        raise ActionRefused(_NOT_POSSIBLE) from None


def _given(values: Mapping[str, Any], name: str) -> str:
    value = values.get(name)
    return "" if value is None else str(value).strip()


def _row(ctx: ListContext, model: Any, row_id: UUID) -> Any:
    return service._one(
        ctx.db, scope=TenantScope(ctx.tenant_id), model=model, row_id=row_id
    )


def _lock(ctx: ListContext, account_id: UUID) -> Any:
    """The account every money command locks, held from the look to the save."""
    account = models.BillingAccount
    return ctx.db.scalar(
        select(account)
        .where(account.tenant_id == ctx.tenant_id, account.id == account_id)
        .with_for_update()
    )


def _lane(ctx: ListContext, account_id: UUID, lane: str) -> Decimal:
    effect = models.PostingEffect
    return Decimal(
        ctx.db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == ctx.tenant_id,
                effect.billing_account_id == account_id,
                effect.lane == lane,
            )
        )
    )


def _unused_lane(ctx: ListContext, account_id: UUID) -> Decimal:
    """The unused money of the account that is its own to use."""
    return _lane(ctx, account_id, "available_credit") - passing.unused_on_parts(
        ctx.db, TenantScope(ctx.tenant_id), account_id
    )


def _said(amount: Decimal, places: int) -> str:
    return f"{amount.quantize(Decimal(1).scaleb(-places)):,}"


def _money(amount: Decimal, holder: Any) -> Money:
    """Refused where it has more decimals than the currency."""
    if amount != amount.quantize(Decimal(1).scaleb(-holder.minor_units)):
        raise ActionRefused(_AMOUNT)
    return Money.of(amount, currency(holder.currency))


# ── Pay credit back ─────────────────────────────────────────────────────────

#: ``(on(ctx) -> bool, works_out(ctx, account_id, values) -> Worked,
#: command(ctx, account_id, values))``, said by the module that keeps the
#: requests to pay back.
PAY_BACK: Final[list[tuple[Any, Any, Any]]] = []


@contextmanager
def _in_billings_words() -> Iterator[None]:
    """The other module's refusal, by its name, as billing's word for it."""
    try:
        yield
    except ActionRefused as refused:
        name = refused.reason.rsplit(".", 1)[-1]
        raise ActionRefused(PAY_BACK_SAID.get(name, _NOT_POSSIBLE)) from None


def _pay_back_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    with _in_billings_words():
        return PAY_BACK[0][1](ctx, UUID(str(record_id)), values)


def _ask_pay_back(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    if not PAY_BACK:
        raise ActionRefused(_NOT_POSSIBLE)
    with _in_billings_words():
        PAY_BACK[0][2](ctx, account_id, values)


def _sentence(key: str, english: str) -> LocalizedText:
    return _word(f"pay_back.{key}", english)


#: Why paying back is refused, in words; the module that keeps the requests
#: raises these, and billing's screens may show them.
PAY_BACK_SAID: Final = {
    "off": _sentence("off", "Paying credit back is switched off"),
    "not_now": _sentence("not_now", "This is not possible now"),
    "amount": _sentence("amount_more", "That is more than can be paid back"),
    "nothing": _sentence("nothing", "There is nothing that can be paid back"),
    "too_new": _sentence("too_new", "It was paid too recently to be paid back yet"),
    "opening": _sentence("opening", "Opening credit cannot be paid back yet"),
    "other_payer": _sentence(
        "other_payer", "Someone else paid this; it cannot be paid back yet"
    ),
    "no_customer": _sentence("no_customer", "The account belongs to no customer"),
    "unpriced": _sentence("unpriced", "It is not known yet what is still to pay"),
    "number": _sentence(
        "bad_number", "An account number has 4 to 34 letters or digits"
    ),
    "over": _sentence("over", "It is cancelled or sent already"),
    "not_sent": _sentence("not_sent", "It has not been sent"),
    "second": _sentence("second", "A second person has to approve it first"),
    "own": _sentence("own", "Another person has to be the second"),
    "no_number": _sentence("no_number", "Say which account it goes to first"),
    "unknown": _sentence("unknown", "The bank does not know this account"),
    "differs": _sentence("differs", "The account is in another name"),
    "unchecked": _sentence("unchecked", "The account's name is not checked"),
    "used": _sentence("used", "This reference is already used"),
    "day": _sentence("day", "That day is still to come"),
    "gone": _sentence("gone", "The payment was taken back"),
    "with_bank": _sentence("with_bank", "It is in a bank file"),
    "no_ledger": _sentence(
        "no_ledger", "Name the ledger account of the paying bank account first"
    ),
}


def pay_back_action() -> Any:
    return action(
        "pay_credit_back",
        _word("pay_back", "Pay credit back"),
        "billing.pay_back.ask",
        _ask_pay_back,
        ask=(
            ActionField(
                "amount",
                _word("pay_back.asked", "Amount (empty: all that can go back)"),
                value_type="decimal",
                decimals=6,
            ),
            ActionField(
                "bank_code", _word("pay_back.bank", "Bank code"), required=True
            ),
            ActionField(
                "account_number",
                _word("pay_back.number", "Account number"),
                "password",
                required=True,
            ),
            ActionField(
                "why", _word("pay_back.why", "Why"), required=True, max_length=200
            ),
        ),
        works_out=_pay_back_works,
        refusals=(*_REFUSALS, *PAY_BACK_SAID.values()),
        confirm=_word("pay_back.confirm", "Ask for this credit to be paid back?"),
        when=lambda ctx: bool(PAY_BACK) and PAY_BACK[0][0](ctx),
    )


# ── Record a payment ────────────────────────────────────────────────────────


def _payment_asked(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Money, date]:
    account = _row(ctx, models.BillingAccount, account_id)
    amount = Decimal(str(values["amount"]))
    if amount <= 0:
        raise ActionRefused(_AMOUNT)
    said = values["paid_on"]
    day = said if isinstance(said, date) else date.fromisoformat(str(said))
    if day > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(_LATER)
    _paid_into(ctx, account, values)
    return account, _money(amount, account), day


def _paid_into(ctx: ListContext, account: Any, values: Mapping[str, Any]) -> str:
    """The bank account chosen, of the account's currency; "" where none is."""
    try:
        return payment_banks.said_bank(
            ctx.db, ctx.tenant_id, account.currency, _given(values, "paid_into")
        )
    except BillingRuleViolation as error:
        raise ActionRefused(_SAID[error.code]) from None


def _used_by(ctx: ListContext, reference: str) -> str:
    """The payment by hand that already has this reference, or nothing."""
    seen, account = models.ConfirmedSettlement, models.BillingAccount
    found = ctx.db.execute(
        select(
            seen.amount,
            seen.currency,
            seen.minor_units,
            seen.occurred_at,
            account.id.label("account_id"),
        )
        .join(account, account.id == seen.billing_account_id)
        .where(
            seen.tenant_id == ctx.tenant_id,
            account.tenant_id == ctx.tenant_id,
            seen.source_system == _SOURCE,
            seen.source_settlement_key == reference,
        )
    ).first()
    if found is None:
        return ""
    viewer = UUID(ctx.actor_id)
    whose = whose_account(ctx.db, ctx.tenant_id, found.account_id, viewer)
    return (
        f"{_said(found.amount, found.minor_units)} {found.currency}, "
        f"{company_day(ctx.db, ctx.tenant_id, found.occurred_at).isoformat()}, "
        f"{whose}"
    )


def _after_bounce(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    if not _given(values, "why") and money_back.needs_reason_after_bounce(
        ctx.db, ctx.tenant_id, account_id, ctx.now
    ):
        raise ActionRefused(_AFTER_BOUNCED)


def _payment_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    account, money, _ = _payment_asked(ctx, UUID(str(record_id)), values)
    _after_bounce(ctx, account.id, values)
    places = account.minor_units
    unused = _unused_lane(ctx, account.id)
    used = _used_by(ctx, _given(values, "reference"))
    return Worked(
        columns=("", account.currency),
        rows=(
            *((("Reference already used", used),) if used else ()),
            ("Received", _said(money.amount, places)),
            ("Unused money now", _said(unused, places)),
            ("Unused money after", _said(unused + money.amount, places)),
            ("Still owed now", _said(_lane(ctx, account.id, "receivable"), places)),
            *(
                (("On invoice first", _given(values, "invoice_number")),)
                if _given(values, "invoice_number")
                else (("Open invoices", "May be paid from it"),)
                if _lane(ctx, account.id, "receivable") > 0
                else ()
            ),
        ),
        totals=((f"Payment {account.currency}", money.amount),),
    )


def _record_payment(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    _lock(ctx, account_id)
    _payment_asked(ctx, account_id, values)
    confirm_worked()
    receive_by_hand(ctx, account_id, values)


def receive_by_hand(
    ctx: ListContext,
    account_id: UUID,
    values: Mapping[str, Any],
    *,
    part: str = "",
    press: str = "",
) -> None:
    """Take a payment somebody typed: the caller holds the account's lock."""
    account, money, day = _payment_asked(ctx, account_id, values)
    # the same reference would be answered with the first payment: nothing
    # would be booked. A second press of this form is caught by its key.
    if _used_by(ctx, _given(values, "reference")):
        raise ActionRefused(_REFERENCE_USED)
    at = datetime.combine(day, time(12), UTC)
    _run(
        ctx,
        "billing.payment.receive",
        AcceptSettlementV2(
            scope=TenantScope(ctx.tenant_id),
            billing_account_id=account.id,
            source_system=_SOURCE,
            source_settlement_key=_given(values, "reference"),
            source_version="1",
            amount=money,
            occurred_at=min(at, ctx.now),
            observed_at=ctx.now,
            confirmation_evidence=_EVIDENCE,
            funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
            another_payment=_given(values, "another_payment"),
            other_money=_given(values, "other_money"),
            why_after_bounce=_given(values, "why"),
            paid_by=_given(values, "paid_by"),
            paid_by_name=_given(values, "paid_by_name"),
            cash_destination_ref=_paid_into(ctx, account, values) or None,
        ),
        part=part,
        press=press,
    )
    if number := _given(values, "invoice_number"):
        _on_named_invoice(ctx, account.id, number, money, min(at, ctx.now), values)


def _on_named_invoice(
    ctx: ListContext,
    account_id: UUID,
    number: str,
    money: Money,
    paid_at: datetime,
    values: Mapping[str, Any],
) -> None:
    """In the same save, before anything else is paid from the money."""
    ports = BillingPorts(confirmation_evidence=frozenset({_EVIDENCE}))
    reference = _given(values, "reference")
    try:
        put = put_on_invoice(
            ctx,
            billing_commands(ports)["billing.payment.spread"],
            account_id=account_id,
            number=number,
            amount=money,
            paid_at=paid_at,
            source_ref=f"billing.named:{account_id}:{reference}",
        )
    except ForbiddenError:
        raise ActionForbidden("billing_payment_spread") from None
    except BillingError as error:
        raise ActionRefused(_SAID.get(error.code, _NOT_POSSIBLE)) from None
    except DomainError:
        raise ActionRefused(_NOT_POSSIBLE) from None
    if put is None:
        raise SaidRefusal(f"{NO_SUCH_INVOICE}.")


_DAY_AHEAD: Final = _word("close_day", "That day is still to come")


def _close_account(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    account = _lock(ctx, account_id)
    day = date.fromisoformat(_given(values, "last_day"))
    if day > account_closing.today(ctx.db, ctx.tenant_id):
        raise ActionRefused(_DAY_AHEAD)
    last = account_closing.last_invoice_day(ctx.db, ctx.tenant_id, account.id)
    if last is not None and day < last:
        raise SaidRefusal(f"It was invoiced on {last.isoformat()}: close it from then.")
    if found := account_closing.obstacles(ctx.db, ctx.tenant_id, account):
        raise SaidRefusal(f"It can't be closed: {'; '.join(found)}.")
    _run(
        ctx,
        "billing.account.close",
        CloseAccount(account_id, day, _given(values, "why")),
    )


def _reopen_account(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    _run(
        ctx,
        "billing.account.reopen",
        ReopenAccount(account_id, _given(values, "why")),
    )


def _give_customer_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    account = _row(ctx, models.BillingAccount, UUID(str(record_id)))
    customer = _given(values, "customer")
    if not customer:
        raise ActionRefused(_NOT_POSSIBLE)
    if said := account_holder.refusal(ctx.db, ctx.tenant_id, account, UUID(customer)):
        raise SaidRefusal(said)
    name, number = customer_names(ctx.db, ctx.tenant_id, {UUID(customer)})[
        UUID(customer)
    ]
    document = models.BillingDocument
    snapshots = ctx.db.scalars(
        select(document.customer_snapshot).where(
            document.tenant_id == ctx.tenant_id,
            document.billing_account_id == account.id,
        )
    ).all()
    made_out = sorted({str(s.get("legal_name") or "") for s in snapshots} - {""})
    effect = models.PostingEffect
    unit = Decimal(1).scaleb(-account.minor_units)

    def held(*lanes: str) -> str:
        total = ctx.db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == ctx.tenant_id,
                effect.billing_account_id == account.id,
                effect.lane.in_(lanes),
            )
        )
        return f"{account.currency} {Decimal(total or 0).quantize(unit):,}"

    return Worked(
        columns=("", ""),
        rows=(
            ("Account", account_in_words(ctx.db, ctx.tenant_id, account.id)),
            ("Named on it now", account.holder_name or "Nobody"),
            ("Customer", f"{name} ({number})"),
            ("Documents on it, kept as issued", str(len(snapshots))),
            ("Made out to", ", ".join(made_out[:5]) or "Nobody"),
            ("Still owed", held("receivable")),
            ("Unused money", held("available_credit", "prepaid_funding")),
            (
                "In the portal",
                "The customer and their contacts see all of this"
                if _given(values, "sees_earlier")
                else "The customer sees the account, its unused money, and only the "
                "invoices and payments added from now on",
            ),
            (
                "Undo",
                "Possible while nothing is added to the account; what the "
                "customer saw or downloaded stays seen",
            ),
        ),
    )


def _give_customer(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    account = _lock(ctx, account_id)
    customer = UUID(_given(values, "customer"))
    if said := account_holder.refusal(ctx.db, ctx.tenant_id, account, customer):
        raise SaidRefusal(said)
    confirm_worked()
    _run(
        ctx,
        "billing.account.give_customer",
        GiveCustomer(
            account_id,
            customer,
            _given(values, "why"),
            sees_earlier=bool(_given(values, "sees_earlier")),
            by=UUID(ctx.actor_id),
        ),
    )


def _give_now(ctx: ListContext, record_id: Any) -> Mapping[str, Any]:
    on = resolve(ctx.db, account_gift.SEES_EARLIER, tenant_id=ctx.tenant_id)
    # no customer yet (the button is only for such accounts), no reason yet
    return {"customer": "", "sees_earlier": "1" if on else "", "why": ""}


def _take_back_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    account = _row(ctx, models.BillingAccount, UUID(str(record_id)))
    if found := obstacles(ctx.db, ctx.tenant_id, account.id):
        raise SaidRefusal(f"It can't be taken back: {'; '.join(found)}.")
    gift = open_gift(ctx.db, ctx.tenant_id, account.id)
    assert gift is not None
    names = customer_names(ctx.db, ctx.tenant_id, {gift.customer_id})
    name, number = names.get(gift.customer_id, ("", ""))
    return Worked(
        columns=("", ""),
        rows=(
            ("Account", account_in_words(ctx.db, ctx.tenant_id, account.id)),
            ("Taken off", f"{name} ({number})"),
            ("Named on it again", gift.holder_name or "Nobody"),
            ("Links to its documents", "End"),
            (
                "Already seen",
                "What the customer or their contacts saw or downloaded stays seen",
            ),
        ),
    )


def _take_back_customer(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    _lock(ctx, account_id)
    if found := obstacles(ctx.db, ctx.tenant_id, account_id):
        raise SaidRefusal(f"It can't be taken back: {'; '.join(found)}.")
    confirm_worked()
    _run(
        ctx,
        "billing.account.take_back_customer",
        ChangeGift(account_id, _given(values, "why"), by=UUID(ctx.actor_id)),
    )
    _end_document_links(ctx, account_id)


def _end_document_links(
    ctx: ListContext, account_id: UUID, *, before: datetime | None = None
) -> None:
    """Links to the account's invoices, whatever their purpose, end; with
    ``before``, those of the invoices made before then."""
    document = models.BillingDocument
    ids = select(document.id).where(
        document.tenant_id == ctx.tenant_id,
        document.billing_account_id == account_id,
    )
    if before is not None:
        ids = ids.where(document.created_at < before)
    for purpose, record_id in ctx.db.execute(
        select(AccessLink.purpose, AccessLink.record_id)
        .where(AccessLink.tenant_id == ctx.tenant_id, AccessLink.record_id.in_(ids))
        .distinct()
    ).all():
        end_links(ctx.db, tenant_id=ctx.tenant_id, purpose=purpose, record_id=record_id)


def _show_from_gift(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    _lock(ctx, account_id)
    gift = open_gift(ctx.db, ctx.tenant_id, account_id)
    if gift is None or not gift.sees_earlier:
        raise SaidRefusal("Nothing from before a gift is shown on this account.")
    _run(
        ctx,
        "billing.account.show_from_gift",
        ChangeGift(account_id, _given(values, "why"), by=UUID(ctx.actor_id)),
    )
    _end_document_links(ctx, account_id, before=gift.given_at)


def _correct_holder(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    _lock(ctx, account_id)
    _run(
        ctx,
        "billing.account.correct_holder",
        CorrectHolder(
            account_id,
            _given(values, "new_name"),
            _given(values, "new_address") or None,
            _given(values, "why"),
        ),
    )


def _holder_now(ctx: ListContext, record_id: Any) -> Mapping[str, Any]:
    account = _row(ctx, models.BillingAccount, UUID(str(record_id)))
    return {
        "new_name": account.holder_name or "",
        "new_address": account.holder_address or "",
        "why": "",
    }


def _why_field() -> ActionField:
    return ActionField("why", _word("close.why", "Why"), required=True, max_length=500)


CLOSE_ACCOUNT: Final = action(
    "close_account",
    _word("close", "Close"),
    "billing.account.close",
    _close_account,
    ask=(
        ActionField(
            "last_day",
            _word("close.day", "Closed on"),
            "date",
            required=True,
            value_type="date",
        ),
        _why_field(),
    ),
    applies_to=lambda row: not row.get("closed_on"),
)
GIVE_CUSTOMER: Final = action(
    "give_customer",
    _word("holder.customer", "Give a customer"),
    "billing.account.give_customer",
    _give_customer,
    ask=(
        ActionField(
            "customer",
            _word("holder.which", "Customer"),
            "record",
            required=True,
            record="customer",
        ),
        ActionField(
            "sees_earlier",
            _word("holder.sees_earlier", "Customer also sees what was on it before"),
            "checkbox",
        ),
        _why_field(),
    ),
    now=_give_now,
    works_out=_give_customer_works,
    applies_to=lambda row: not row.get("customer_id"),
    when=lambda _ctx: account_holder.composed(),
    confirm=_word("holder.give", "Make this account the customer's?"),
)
TAKE_BACK_CUSTOMER: Final = action(
    "take_back_customer",
    _word("holder.take_back", "Take the customer off again"),
    "billing.account.take_back_customer",
    _take_back_customer,
    ask=(_why_field(),),
    works_out=_take_back_works,
    applies_to=lambda row: bool(row.get("customer_id")),
    when=lambda _ctx: account_holder.composed(),
    confirm=_word("holder.take_back_ask", "Take the customer off this account?"),
)
SHOW_FROM_GIFT: Final = action(
    "show_from_gift",
    _word("holder.from_gift", "Hide what was before the gift"),
    "billing.account.show_from_gift",
    _show_from_gift,
    ask=(_why_field(),),
    applies_to=lambda row: bool(row.get("customer_id")),
    when=lambda _ctx: account_holder.composed(),
    confirm=_word("holder.hide_ask", "Hide earlier records from the customer?"),
)
CORRECT_HOLDER: Final = action(
    "correct_holder",
    _word("holder.correct", "Correct name and address"),
    "billing.account.correct_holder",
    _correct_holder,
    ask=(
        ActionField(
            "new_name",
            _word("holder.name", "Name"),
            required=True,
            max_length=255,
        ),
        ActionField("new_address", _word("holder.address", "Address"), max_length=500),
        _why_field(),
    ),
    now=_holder_now,
    applies_to=lambda row: not row.get("customer_id"),
)
REOPEN_ACCOUNT: Final = action(
    "reopen_account",
    _word("reopen", "Reopen"),
    "billing.account.reopen",
    _reopen_account,
    ask=(_why_field(),),
    applies_to=lambda row: bool(row.get("closed_on")),
)


def _bank_options(ctx: ListContext) -> Sequence[tuple[str, str]]:
    return [
        (code, label) for code, label, _ in payment_banks.offered(ctx.db, ctx.tenant_id)
    ]


def _received_into(ctx: ListContext) -> Sequence[tuple[str, str]]:
    """Where no bank accounts are kept, the one choice says where the statement
    is loaded and its line matched; recording stays as it was."""
    where = payment_banks.statements_elsewhere(ctx.db, ctx.tenant_id)
    said = "Not known yet" if where is None else f"Not known here. {where}"
    return [*_bank_options(ctx), (payment_banks.NOT_KNOWN, said)]


def _name_bank(ctx: ListContext, payment_id: UUID, values: Mapping[str, Any]) -> None:
    paid = _row(ctx, models.ConfirmedSettlement, payment_id)
    account = _lock(ctx, paid.billing_account_id)
    code = _paid_into(ctx, account, values)
    if not code:
        raise ActionRefused(_NOT_POSSIBLE)
    _run(
        ctx,
        "billing.payment.name_bank",
        payment_banks.NameBank(
            billing_account_id=account.id,
            settlement_id=payment_id,
            bank_ref=code,
            reason=_given(values, "why"),
            actor_ref=str(ctx.actor_id),
            another_payment=_given(values, "other_money"),
        ),
    )


#: A wrong or missing bank is put right by a correction of the books, never by
#: changing what was recorded.
NAME_BANK: Final = action(
    "name_bank",
    _word("name_bank", "Say which bank"),
    "billing.payment.receive",
    _name_bank,
    ask=(
        ActionField(
            "paid_into",
            _word("paid_into", "Paid into"),
            "select",
            required=True,
            options=_bank_options,
        ),
        ActionField(
            "why", _word("why", "Reason"), "textarea", required=True, max_length=200
        ),
        ActionField(
            "other_money",
            _word("another", "Why it is another payment (if it looks like one)"),
            max_length=200,
        ),
    ),
    when=lambda ctx: bool(payment_banks.offered(ctx.db, ctx.tenant_id)),
    refusals=_REFUSALS,
    confirm=_word("name_bank.confirm", "Move this money to that bank in the books?"),
)


RECORD_PAYMENT: Final = action(
    "record_payment",
    _word("record", "Record a payment"),
    "billing.payment.receive",
    _record_payment,
    ask=(
        ActionField(
            "amount",
            _word("amount", "Amount"),
            required=True,
            value_type="decimal",
            decimals=6,
        ),
        ActionField("paid_on", _word("paid_on", "Paid on"), "date", required=True),
        ActionField(
            "paid_into",
            _word("paid_into", "Paid into"),
            "select",
            options=_received_into,
        ),
        ActionField(
            "invoice_number",
            _word("for_invoice", "For invoice (number)"),
            max_length=80,
        ),
        ActionField(
            "reference",
            _word("reference", "Reference"),
            required=True,
            max_length=120,
        ),
        ActionField(
            "paid_by",
            _word("paid_by", "Paid by another than the customer"),
            "select",
            options=(
                ("reseller", _word("reseller", "A reseller")),
                ("contact", _word("contact", "A contact")),
            ),
        ),
        ActionField(
            "paid_by_name", _word("paid_by_name", "Payer's name"), max_length=255
        ),
        ActionField(
            "another_payment",
            _word("another", "Why it is another payment (if it looks like one)"),
            max_length=200,
        ),
        ActionField(
            "other_money",
            _word("other_money", "Why it is other money than the booked bank line"),
            max_length=200,
        ),
        ActionField(
            "why",
            _word("after_bounce_why", "Why, without a bank line (after a bounce)"),
            max_length=200,
        ),
    ),
    works_out=_payment_works,
    refusals=_REFUSALS,
    confirm=_word("record.confirm", "Record this payment?"),
)


# ── Use unused money on an invoice ──────────────────────────────────────────


def _use_asked(
    ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Money, Decimal, Decimal]:
    invoice = _row(ctx, models.BillingDocument, invoice_id)
    scope = TenantScope(ctx.tenant_id)
    # a credit note waiting to be written is left out: the save takes it off
    open_now = service._document_outstanding(
        ctx.db, scope=scope, document=invoice
    ) - service._awaiting_credit(ctx.db, scope, invoice.id)
    unused = _unused_lane(ctx, invoice.billing_account_id)
    if holds.held_total(ctx.db, scope, invoice.billing_account_id):
        # what is held for a paid charge is not offered
        unused = holds.free_money(
            ctx.db, scope=scope, account_id=invoice.billing_account_id
        )
    if unused <= 0:
        raise ActionRefused(_NOTHING_UNUSED)
    # what is expected to be withheld is not taken from unused money
    room = open_now - service._undischarged_frozen_withholding(
        ctx.db, scope=scope, document_id=invoice.id
    )
    asked = _given(values, "amount")
    amount = Decimal(asked) if asked else min(room, unused)
    # a typed amount names the invoice, so it may take all that is open
    if not 0 < amount <= min(open_now if asked else room, unused):
        raise ActionRefused(_AMOUNT)
    return invoice, _money(amount, invoice), open_now, unused


def _waiting_credit(ctx: ListContext, invoice: Any) -> tuple[tuple[str, str], ...]:
    """A row said where part of the invoice waits for its credit note."""
    waiting = service._awaiting_credit(ctx.db, TenantScope(ctx.tenant_id), invoice.id)
    if waiting <= 0:
        return ()
    said = _said(waiting, invoice.minor_units)
    return (("Waiting for a credit note, left out", said),)


def _nothing_withheld(
    ctx: ListContext, invoice: Any, amount: Decimal, open_now: Decimal
) -> tuple[tuple[str, str], ...]:
    """A row said where paying this much ends what was expected to be withheld."""
    held = service._undischarged_frozen_withholding(
        ctx.db, scope=TenantScope(ctx.tenant_id), document_id=invoice.id
    )
    if held > 0 and amount == open_now:
        return (("Tax expected to be withheld", "Nothing withheld"),)
    return ()


def _use_works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    invoice, money, open_now, unused = _use_asked(ctx, UUID(str(record_id)), values)
    places = invoice.minor_units
    return Worked(
        columns=("", invoice.currency),
        rows=(
            *_waiting_credit(ctx, invoice),
            *_nothing_withheld(ctx, invoice, money.amount, open_now),
            ("Put on the invoice", _said(money.amount, places)),
            ("Left open on it", _said(open_now - money.amount, places)),
            ("Unused money left", _said(unused - money.amount, places)),
        ),
        totals=((f"Used {invoice.currency}", money.amount),),
    )


def _use_money(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    _lock(ctx, _row(ctx, models.BillingDocument, invoice_id).billing_account_id)
    invoice, money, _, _ = _use_asked(ctx, invoice_id, values)
    confirm_worked()
    _run(
        ctx,
        "billing.payment.spread",
        ApplyAvailableCreditCommand(
            billing_account_id=invoice.billing_account_id,
            document_id=invoice.id,
            amount=money,
            occurred_at=ctx.now,
            source_ref=f"form:{ctx.key}",
            named_payment=bool(_given(values, "amount")),
        ),
    )


def use_money(applies_to: Callable[[Mapping[str, Any]], bool]) -> Any:
    return action(
        "use_money",
        _word("use", "Use unused money"),
        "billing.payment.spread",
        _use_money,
        ask=(
            ActionField(
                "amount",
                _word("use.amount", "Amount (empty: all that fits)"),
                value_type="decimal",
                decimals=6,
            ),
        ),
        works_out=_use_works,
        applies_to=applies_to,
        unavailable=_NOT_POSSIBLE,
        refusals=_REFUSALS,
        confirm=_word("use.confirm", "Put this money on the invoice?"),
    )


# ── Void ────────────────────────────────────────────────────────────────────


def _void_asked(ctx: ListContext, invoice_id: UUID) -> tuple[Any, Decimal]:
    invoice = _row(ctx, models.BillingDocument, invoice_id)
    event = models.DocumentEvent
    voided = select(event.id).where(
        event.tenant_id == ctx.tenant_id,
        event.document_id == invoice_id,
        event.event_kind == "voided",
    )
    if ctx.db.scalar(voided.limit(1)) is not None:
        raise ActionRefused(_NOT_POSSIBLE)
    # only an invoice has backing to be open on; a credit note stands whole
    open_now = (
        invoice.grand_total
        if invoice.document_kind == "credit_note"
        else service._document_outstanding(
            ctx.db, scope=TenantScope(ctx.tenant_id), document=invoice
        )
    )
    return invoice, open_now


def _many_allowed(ctx: ListContext, invoice: Any, open_now: Decimal) -> None:
    """What may be cancelled with others: issued this month, nothing on it, no
    service period. Whether an earlier month is closed in the books cannot be
    asked from here, so only this month's."""
    scope = TenantScope(ctx.tenant_id)
    if not money_back.cancels_together(ctx.db, ctx.tenant_id):
        raise ActionRefused(_MANY_OFF)
    if money_back.being_paid(ctx.db, ctx.tenant_id, invoice.id):
        raise ActionRefused(_MANY_PAYING)
    if invoice.issued_at is None:
        raise ActionRefused(_MANY_DRAFT)
    if invoice.authoring_mode in ("imported_open_item", "opening_late_item"):
        raise ActionRefused(_MANY_OPENING)
    if open_now != invoice.grand_total or money_back._paying(
        ctx.db, scope, document_id=invoice.id
    ):
        raise ActionRefused(_MANY_PART)
    if service.period_lines(ctx.db, scope=scope, document_id=invoice.id):
        raise ActionRefused(_MANY_PERIOD)
    zone = company_zone(ctx.db, ctx.tenant_id)
    issued = invoice.issued_at
    issued = issued if issued.tzinfo else issued.replace(tzinfo=UTC)
    then, today = issued.astimezone(zone), ctx.now.astimezone(zone)
    if (then.year, then.month) != (today.year, today.month):
        raise ActionRefused(_MANY_MONTH)


def _periods_answered(
    ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]
) -> tuple[list[tuple[Any, Any]], bool]:
    """The invoice's periods and the answer for them; there is no default."""
    periods = service.period_lines(
        ctx.db, scope=TenantScope(ctx.tenant_id), document_id=invoice_id
    )
    again = _given(values, "again")
    if periods and again not in ("yes", "no"):
        raise ActionRefused(_SAY_AGAIN)
    return periods, again == "yes"


def _money_on_it(ctx: ListContext, invoice: Any, again: bool) -> Decimal:
    """What a void would free: only of a prepaid invoice billed again."""
    scope = TenantScope(ctx.tenant_id)
    paying = money_back._paying(ctx.db, scope, document_id=invoice.id)
    if not paying:
        return Decimal(0)
    if not money_back._is_prepaid(
        ctx.db, scope=scope, account_id=invoice.billing_account_id, at=ctx.now
    ):
        raise ActionRefused(_PAID_ON_IT)
    if again and money_back._paid_by_a_part(ctx.db, scope, paying):
        raise ActionRefused(_PAID_BY_ANOTHER)
    if not (again and money_back.only_periods(ctx.db, scope, invoice.id)):
        raise ActionRefused(_CREDIT_NOTE)
    return sum((left for _, left in paying), Decimal(0))


def _void_works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    invoice, open_now = _void_asked(ctx, UUID(str(record_id)))
    if over_many():
        _many_allowed(ctx, invoice, open_now)
    periods, again = _periods_answered(ctx, invoice.id, values)
    places = invoice.minor_units
    zone = company_zone(ctx.db, ctx.tenant_id)
    said = "Billed again" if again else "Not billed"
    freed = _money_on_it(ctx, invoice, bool(periods) and again)
    return Worked(
        columns=("", invoice.currency),
        rows=(
            (f"{invoice.document_number} is cancelled", ""),
            ("Its total", _said(invoice.grand_total, places)),
            ("Open on it now", _said(open_now, places)),
            *(
                (
                    f"{said}: {charge.period_start.astimezone(zone):%Y-%m-%d} to "
                    f"{charge.period_end.astimezone(zone):%Y-%m-%d}",
                    _said(line.total_amount, places),
                )
                for line, charge in periods
            ),
            # only a prepaid invoice billed again is voided with money on it
            *(
                (
                    (
                        "Paid money becomes unused and stays the customer's",
                        _said(freed, places),
                    ),
                    ("The service of that period is not taken back by this", ""),
                )
                if freed
                else ()
            ),
        ),
        totals=((f"Voided {invoice.currency}", invoice.grand_total),),
    )


def _answer_periods(
    ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]
) -> tuple[bool, bool]:
    """Each period's answer goes to whoever asked its charge. Before the account
    is locked: an owner locks its service first, money after."""
    periods, again = _periods_answered(ctx, invoice_id, values)
    try:
        actor = UUID(str(ctx.actor_id))
    except ValueError:
        actor = None
    why = _given(values, "why")
    for _, charge in periods:
        key = (
            charge.source_system,
            charge.source_kind,
            charge.source_fact_id,
            charge.source_fact_version,
        )
        kept = [
            tell(ctx.db, ctx.tenant_id, key, again, actor, why)
            for tell in money_back.VOID_ANSWERS
        ]
        if None in kept and not again:
            raise ActionRefused(_CANT_HOLD)
        # nothing but the run of the owner bills it again; without one a yes
        # would be a promise nobody keeps
        if again and True not in kept:
            raise ActionRefused(_BY_HAND)
    return bool(periods), again


def _void(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    billed, again = _answer_periods(ctx, invoice_id, values)
    _lock(ctx, _row(ctx, models.BillingDocument, invoice_id).billing_account_id)
    invoice, open_now = _void_asked(ctx, invoice_id)
    if over_many():  # again, under the account's lock
        _many_allowed(ctx, invoice, open_now)
    _money_on_it(ctx, invoice, billed and again)
    confirm_worked()
    approval.gate(ctx, "void", invoice, invoice.grand_total, _given(values, "why"))
    _run(
        ctx,
        "billing.invoice.void",
        VoidDocument(
            invoice_id,
            str(ctx.actor_id),
            ctx.now,
            # kept as the reason of the voiding; unique by the key
            (
                f"{NOT_BILLED if billed and not again else ''}"
                f"{_given(values, 'why')} [form:{ctx.key}]"
            )[:255],
            billed_again=billed and again,
        ),
    )


def void(applies_to: Callable[[Mapping[str, Any]], bool]) -> Any:
    return action(
        "void",
        _word("void", "Void"),
        "billing.invoice.void",
        _void,
        ask=(
            ActionField(
                "why",
                _word("void.why", "Reason"),
                "textarea",
                required=True,
                max_length=150,
            ),
            # asked wherever the invoice bills a period
            ActionField(
                "again",
                _word("void.again", "Bill this period again"),
                "select",
                options=(
                    ("yes", _word("void.again_yes", "Yes")),
                    ("no", _word("void.again_no", "No")),
                ),
            ),
        ),
        works_out=_void_works,
        # one save for each ticked row, up to lists/bulk_each_cap (25; 0 off)
        bulk="each",
        applies_to=applies_to,
        unavailable=_NOT_POSSIBLE,
        refusals=_REFUSALS,
        tone="negative",
        confirm=_word("void.confirm", "Void this document?"),
    )


# ── A payment that bounced ──────────────────────────────────────────────────


def _bounce_asked(
    ctx: ListContext, payment_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Money, Decimal, list[tuple[Any, Decimal]]]:
    """The payment, what is taken back, what of it is unused, and what each
    invoice loses, newest first."""
    scope = TenantScope(ctx.tenant_id)
    payment = _row(ctx, models.ConfirmedSettlement, payment_id)
    unused = payment.amount - service._settlement_used(
        ctx.db, scope=scope, settlement_id=payment.id
    )
    paying = money_back._paying(ctx.db, scope, settlement_id=payment.id)
    # what was asked back of it comes back first, so it counts as unused; so
    # does what was passed on for others, which every bounce takes back
    unused += asked_of(ctx.db, scope, payment.id)
    unused += sum(
        (
            passing.stands_for(ctx.db, scope, part)
            for part in passing.standing_parts(ctx.db, scope, payment.id)
        ),
        Decimal(0),
    )
    # what was sent back is never undone: it is not the customer's unused money,
    # though more than their own may still be said to have been taken
    out = out_lines(ctx.db, scope, payment.id)
    sent = sum((Decimal(row.amount) for row in out), Decimal(0))
    unused -= sent
    answered = sum(
        (
            Decimal(row.amount)
            for row in excess_rows(
                ctx.db, scope, models.PayBackPosting.settlement_id == payment.id
            )
            if row.asked_group_id is not None
        ),
        Decimal(0),
    )
    most = (
        unused
        + sum((left for _, left in paying), Decimal(0))
        + max(sent - answered, Decimal(0))
    )
    asked = _given(values, "back")
    amount = Decimal(asked) if asked else most
    if not 0 < amount <= most:
        raise ActionRefused(_AMOUNT)
    split = money_back.split_return(ctx.db, scope, payment, amount, out)
    short = max(split.customer - unused, Decimal(0))
    losses: list[tuple[Any, Decimal]] = []
    for row, left in paying:
        if short <= 0:
            break
        part = min(short, left)
        losses.append((row.document_id, part))
        short -= part
    return payment, _money(amount, payment), unused, losses


def _stops(ctx: ListContext, payment: Any, amount: Decimal) -> list[tuple[Any, ...]]:
    """The requests to pay back that stop when this much is taken: only where
    the payment's unused money is not enough. Refused here as the press would
    be, where one of them can't stop."""
    scope = TenantScope(ctx.tenant_id)
    free = payment.amount - service._settlement_used(
        ctx.db, scope=scope, settlement_id=payment.id
    )
    free += sum(
        (
            passing.stands_for(ctx.db, scope, part)
            for part in passing.standing_parts(ctx.db, scope, payment.id)
        ),
        Decimal(0),
    )  # what was passed on comes back first
    if amount <= free:
        return []
    found = stopping(ctx.db, scope, payment.id)
    if any(over for *_, over in found):
        raise ActionRefused(_RETURNED_TAKEN)
    return found


def _bounce_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    payment, money, unused, losses = _bounce_asked(ctx, UUID(str(record_id)), values)
    places = payment.minor_units
    scope = TenantScope(ctx.tenant_id)
    out = out_lines(ctx.db, scope, payment.id)
    split = money_back.split_return(ctx.db, scope, payment, money.amount, out)
    rows = [
        ("Taken back", _said(money.amount, places)),
        ("From unused money", _said(min(unused, split.customer), places)),
    ]
    if split.customer < money.amount:
        # paid back already and taken as well: whose it is, before the press
        lost = split.twice
        if _given(values, "our_loss") == "1" or service._is_prepaid(
            ctx.db, scope=scope, account_id=payment.billing_account_id, at=ctx.now
        ):
            lost += split.sent_again
        elif split.sent_again:
            rows.append(("The customer then owes", _said(split.sent_again, places)))
        if lost:
            if payment.currency != company_currency(ctx.db, ctx.tenant_id):
                raise ActionRefused(_LOSS_FOREIGN)  # said before the press
            rows.append(("Our loss", _said(lost, places)))
    for document_id, part in losses:
        number = _row(ctx, models.BillingDocument, document_id).document_number
        rows.append((f"Taken off invoice {number}", _said(part, places)))
    stops = _stops(ctx, payment, money.amount)
    for _, lines, _ in stops:
        total = sum((Decimal(row.amount) for row in lines), Decimal(0))
        rows.append(("A request to pay back stops", _said(total, places)))
    # what was taken back before: the person says whether this is another one
    earlier = money_back.gone_back(ctx.db, scope, payment.id)
    for one in earlier:
        day = company_day(ctx.db, ctx.tenant_id, one.occurred_at)
        rows.append(
            (
                f"Already taken back on {money_back.day_words(day)}",
                _said(one.amount.amount, places),
            )
        )
    entries = passing.standing_parts(ctx.db, scope, payment.id)
    for passed in entries:
        account = _row(ctx, models.BillingAccount, passed.billing_account_id)
        name = customer_name(ctx.db, ctx.tenant_id, account.customer_id)
        rows.append(
            (
                "Taken back from "
                f"{name or account_in_words(ctx.db, ctx.tenant_id, account.id)}, "
                "paid for",
                _said(passing.stands_for(ctx.db, scope, passed), places),
            )
        )
    return Worked(
        columns=("", payment.currency),
        rows=tuple(rows),
        totals=((f"Taken back {payment.currency}", money.amount),),
        # exactly these entries, sent steps, requests that stop and entries
        # passed on, not others that look the same
        bound=tuple(str(one.posting_group_id) for one in earlier)
        + tuple(str(row.posting_group_id) for row in out)
        + tuple(str(row.posting_group_id) for _, lines, _ in stops for row in lines)
        + tuple(str(part.id) for part in entries),
    )


def _bounce(ctx: ListContext, payment_id: UUID, values: Mapping[str, Any]) -> None:
    # every account it touches first, in one order; the payer's is among them
    passing.lock_for_bounce(ctx.db, TenantScope(ctx.tenant_id), payment_id)
    _lock(ctx, _row(ctx, models.ConfirmedSettlement, payment_id).billing_account_id)
    _, money, _, _ = _bounce_asked(ctx, payment_id, values)
    seen = money_back.gone_back(
        ctx.db, TenantScope(ctx.tenant_id), payment_id, but=f"form:{ctx.key}"
    )
    # the preview listed them; saying "another one" is the person's answer
    another = _given(values, "another") == "1"  # a box is "1" or "0"
    beside = tuple(one.posting_group_id for one in seen) if another else ()
    confirm_worked()
    _run(
        ctx,
        "billing.payment.bounce",
        GiveMoneyBack(
            settlement_id=payment_id,
            amount=money,
            occurred_at=ctx.now,
            source_ref=f"form:{ctx.key}",
            reason=_given(values, "why"),
            actor_ref=str(ctx.actor_id),
            never_came_in=True,
            beside=beside,
            our_loss=_given(values, "our_loss") == "1",
        ),
    )


TAKE_BACK: Final = action(
    "bounced",
    _word("bounced", "Payment bounced"),
    "billing.payment.bounce",
    _bounce,
    ask=(
        ActionField(
            "back",
            _word("bounced.amount", "Amount (empty: all of it)"),
            value_type="decimal",
            decimals=6,
        ),
        ActionField(
            "another",
            _word("bounced.another", "Another one than what was taken back before"),
            "checkbox",
        ),
        ActionField(
            "our_loss",
            _word("bounced.our_loss", "Paid back already: count it as our loss"),
            "checkbox",
        ),
        ActionField(
            "why", _word("why", "Reason"), "textarea", required=True, max_length=200
        ),
    ),
    works_out=_bounce_works,
    refusals=_REFUSALS,
    tone="negative",
    confirm=_word(
        "bounced.confirm",
        "Record that this money did not come in or was taken back by the provider?",
    ),
)

# ── Take a payment off an invoice ───────────────────────────────────────────


def _off_asked(
    ctx: ListContext, payment_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Any, list[tuple[Any, Decimal]]]:
    """The payment, the invoice, and what comes off each use of it on that
    invoice, newest first."""
    scope = TenantScope(ctx.tenant_id)
    payment = _row(ctx, models.ConfirmedSettlement, payment_id)
    invoice = _row(ctx, models.BillingDocument, UUID(str(values["invoice"])))
    paying = money_back._paying(
        ctx.db, scope, document_id=invoice.id, settlement_id=payment.id
    )
    most = sum((left for _, left in paying), Decimal(0))
    asked = _given(values, "off")
    amount = Decimal(asked) if asked else most
    if not 0 < amount <= most:
        raise ActionRefused(_AMOUNT)
    parts: list[tuple[Any, Decimal]] = []
    left_over = _money(amount, payment).amount
    for row, left in paying:
        if left_over <= 0:
            break
        part = min(left_over, left)
        parts.append((row, part))
        left_over -= part
    return payment, invoice, parts


def _off_works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    payment, invoice, parts = _off_asked(ctx, UUID(str(record_id)), values)
    total = sum((part for _, part in parts), Decimal(0))
    back = total if passing.is_part(payment) else Decimal(0)
    return Worked(
        columns=("", payment.currency),
        rows=(
            (
                f"Taken off invoice {invoice.document_number}",
                _said(total, payment.minor_units),
            ),
            *(((GOES_BACK, _said(back, payment.minor_units)),) if back else ()),
        ),
        totals=((f"Unused money again {payment.currency}", total - back),),
    )


def _take_off(ctx: ListContext, payment_id: UUID, values: Mapping[str, Any]) -> None:
    _lock(ctx, _row(ctx, models.ConfirmedSettlement, payment_id).billing_account_id)
    payment, _, parts = _off_asked(ctx, payment_id, values)
    confirm_worked()
    for row, part in parts:
        _run(
            ctx,
            "billing.payment.take_back",
            DeallocationCommand(
                row.id, _money(part, payment), ctx.now, f"form:{ctx.key}:{row.id}"
            ),
            str(row.id),
        )


TAKE_OFF: Final = action(
    "take_off",
    _word("off", "Take off an invoice"),
    "billing.payment.take_back",
    _take_off,
    ask=(
        ActionField(
            "invoice",
            _word("off.invoice", "Invoice"),
            "record",
            record="billing_invoice",
            required=True,
        ),
        ActionField(
            "off",
            _word("off.amount", "Amount (empty: all of it)"),
            value_type="decimal",
            decimals=6,
        ),
    ),
    works_out=_off_works,
    refusals=_REFUSALS,
    confirm=_word("off.confirm", "Take this money off the invoice?"),
)


# ── Tax the customer withheld ───────────────────────────────────────────────


def _withheld_standing(ctx: ListContext, invoice_id: UUID) -> list[Any]:
    """The withholding recorded on the invoice and not reversed."""
    row = models.WithholdingDischarge
    found = list(
        ctx.db.scalars(
            select(row).where(
                row.tenant_id == ctx.tenant_id, row.document_id == invoice_id
            )
        )
    )
    reversed_ids = {one.reverses_discharge_id for one in found}
    return [
        one
        for one in found
        if one.reverses_discharge_id is None and one.id not in reversed_ids
    ]


def _withhold_works(ctx: ListContext, record_id: str, _: Mapping[str, Any]) -> Worked:
    invoice = _row(ctx, models.BillingDocument, UUID(str(record_id)))
    scope = TenantScope(ctx.tenant_id)
    open_now = service._document_outstanding(ctx.db, scope=scope, document=invoice)
    places = invoice.minor_units
    rows = []
    recorded = Decimal(0)
    for position in get_withholding_component_position(
        ctx.db, scope=scope, document_id=invoice.id
    ):
        if not position.residual.is_positive:
            continue
        tax = _row(ctx, models.DocumentWithholdingComponent, position.component_id)
        amount = position.residual.amount
        recorded += amount
        rows.append((f"Tax recorded ({tax.treatment_code})", _said(amount, places)))
    if not rows:
        raise ActionRefused(_NOT_POSSIBLE)
    stays = max(open_now - recorded, Decimal(0))
    return Worked(
        columns=("", invoice.currency),
        rows=(
            ("Open on it now", _said(open_now, places)),
            *rows,
            ("Open on it after", _said(stays, places)),
        ),
        totals=((f"Recorded {invoice.currency}", recorded),),
    )


def _ask_for_it(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    """The certificate doesn't come: what was expected is released, and the
    customer owes it."""
    invoice = _row(ctx, models.BillingDocument, invoice_id)
    _lock(ctx, invoice.billing_account_id)
    scope = TenantScope(ctx.tenant_id)
    positions = [
        x
        for x in get_withholding_component_position(
            ctx.db, scope=scope, document_id=invoice.id
        )
        if x.residual.is_positive
    ]
    if not positions:
        raise ActionRefused(_NOT_POSSIBLE)
    for position in positions:
        part = str(position.component_id)
        _run(
            ctx,
            "billing.tax.release",
            ReleaseWithholdingComponent(
                scope=scope,
                billing_account_id=invoice.billing_account_id,
                document_id=invoice.id,
                component_id=position.component_id,
                command_id=f"form:{ctx.key}:{part}",
                actor_ref=str(ctx.actor_id),
                reason=_given(values, "why"),
                expected_amount=position.residual,
            ),
            part,
            permissions=_Presser(ctx),
        )


@dataclass(frozen=True)
class _Presser:
    """What a release asks: does the person pressing hold this right."""

    ctx: ListContext

    def holds(self, *, scope: Any, actor_ref: str, code: str) -> bool:
        return actor_ref == str(self.ctx.actor_id) and _person_may(
            self.ctx.db, scope.tenant_id, code
        )


def certificate_not_coming(applies_to: Callable[[Mapping[str, Any]], bool]) -> Any:
    return action(
        "certificate_not_coming",
        _word("not_coming", "The certificate doesn't come"),
        "billing.tax.release",
        _ask_for_it,
        ask=(
            ActionField(
                "why", _word("not_coming.why", "Why"), required=True, max_length=500
            ),
        ),
        applies_to=applies_to,
        unavailable=_NOT_POSSIBLE,
        refusals=_REFUSALS,
        confirm=_word(
            "not_coming.confirm", "Ask the customer for the tax they were to keep?"
        ),
    )


def _withhold(ctx: ListContext, invoice_id: UUID, _: Mapping[str, Any]) -> None:
    invoice = _row(ctx, models.BillingDocument, invoice_id)
    _lock(ctx, invoice.billing_account_id)
    confirm_worked()
    _run(
        ctx,
        "billing.tax.record",
        ClaimWithholding(
            invoice.billing_account_id,
            invoice.id,
            ctx.now,
            f"form:{ctx.key}",
            str(ctx.actor_id),
        ),
    )


def tax_withheld(applies_to: Callable[[Mapping[str, Any]], bool]) -> Any:
    return action(
        "tax_withheld",
        _word("withheld", "Record tax withheld"),
        "billing.tax.record",
        _withhold,
        works_out=_withhold_works,
        applies_to=applies_to,
        unavailable=_NOT_POSSIBLE,
        refusals=_REFUSALS,
        confirm=_word(
            "withheld.confirm", "Record that the customer withheld this tax?"
        ),
    )


def _reverse_works(ctx: ListContext, record_id: str, _: Mapping[str, Any]) -> Worked:
    invoice = _row(ctx, models.BillingDocument, UUID(str(record_id)))
    total = sum(
        (Decimal(one.amount_delta) for one in _withheld_standing(ctx, invoice.id)),
        Decimal(0),
    )
    if not total:
        raise ActionRefused(_NOT_POSSIBLE)
    return Worked(
        columns=("", invoice.currency),
        rows=(("Owed again", _said(total, invoice.minor_units)),),
        totals=((f"Reversed {invoice.currency}", total),),
    )


def _reverse_withheld(ctx: ListContext, invoice_id: UUID, _: Mapping[str, Any]) -> None:
    invoice = _row(ctx, models.BillingDocument, invoice_id)
    _lock(ctx, invoice.billing_account_id)
    standing = _withheld_standing(ctx, invoice.id)
    if not standing:
        raise ActionRefused(_NOT_POSSIBLE)
    confirm_worked()
    for one in standing:
        _run(
            ctx,
            "billing.tax.take_back",
            ReverseWithholdingDischarge(
                scope=TenantScope(ctx.tenant_id),
                discharge_id=one.id,
                idempotency_key=f"form:{ctx.key}:{one.id}",
                source_ref=f"form:{ctx.key}:{one.id}",
                authorization_actor_ref=str(ctx.actor_id),
                authorization_evidence_ref=_EVIDENCE,
                occurred_at=ctx.now,
            ),
            str(one.id),
        )


def reverse_withheld(applies_to: Callable[[Mapping[str, Any]], bool]) -> Any:
    return action(
        "reverse_withheld",
        _word("withheld_back", "Reverse withheld tax"),
        "billing.tax.take_back",
        _reverse_withheld,
        works_out=_reverse_works,
        applies_to=applies_to,
        unavailable=_NOT_POSSIBLE,
        refusals=_REFUSALS,
        tone="negative",
        confirm=_word("withheld_back.confirm", "Reverse the recorded withholding?"),
    )


__all__ = [
    "NUMBERING",
    "RECORD_PAYMENT",
    "SHOW_FROM_GIFT",
    "TAKE_BACK",
    "TAKE_BACK_CUSTOMER",
    "TAKE_OFF",
    "reverse_withheld",
    "tax_withheld",
    "NUMBERING",
    "RECORD_PAYMENT",
    "NAME_BANK",
    "TAKE_BACK",
    "use_money",
    "void",
]
