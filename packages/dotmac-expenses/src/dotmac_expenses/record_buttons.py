"""The buttons of a claim's and an advance's record page: each goes by the
module's own command (``carried_by``), which asks ownership and rights itself."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_approvals import KernelPeople
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Answer, Key
from dotmac_kernel.datasets import OWN
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import Writes, actions_of, carried_by

from dotmac_expenses import cards, money
from dotmac_expenses.approval import cancel_claim_approval, submit_claim_for_approval
from dotmac_expenses.card_feed import feed_of, giver
from dotmac_expenses.choices import (
    cash_accounts,
    live_uses,
    open_advances,
    unchecked_receipts,
)
from dotmac_expenses.contracts import (
    ClaimStatus,
    InvalidCommand,
    InvalidLifecycle,
    NotPermitted,
    PolicyContext,
    ReceiptVerificationStatus,
)
from dotmac_expenses.models import (
    AdvanceUse,
    CardHolding,
    CardLine,
    CardStatus,
    CashAdvance,
    ClaimAccountingReceipt,
    ClaimLiability,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    CompanyCard,
    ExpenseClaim,
    ExpensePolicy,
)
from dotmac_expenses.refusals import refusals
from dotmac_expenses.service import (
    _changeable,
    _claim,
    cancel_claim,
    publish_policy,
    record_receipt_verification,
    resubmit_claim,
    retire_policy,
)


def _submit_claim(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    actor = money._person(ctx)
    submit_claim_for_approval(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        claim_id=record_id,
        context=PolicyContext(),
        actor_party_id=actor,
        actor_reference=ctx.actor_id,
        submitted_at=ctx.now,
        people=KernelPeople(ctx.db, ctx.tenant_id),
    )


def _cancel_claim(ctx: ListContext, record_id: UUID, *, reason: str, **_: Any) -> None:
    actor = money._person(ctx)
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=record_id)
    shared = dict(
        scope=TenantScope(ctx.tenant_id),
        claim_id=record_id,
        actor_reference=ctx.actor_id,
        cancelled_at=ctx.now,
        reason=reason,
    )
    if claim.status == ClaimStatus.SUBMITTED:
        cancel_claim_approval(ctx.db, actor_party_id=actor, **shared)
        return
    if actor != claim.claimant_party_id:
        money._allowed(ctx, "expenses.claims.cancel")
    cancel_claim(ctx.db, **shared)


def _reopen(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    """A refused claim goes back to a draft, to be corrected and handed in."""
    actor = money._person(ctx)
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=record_id)
    if actor != claim.claimant_party_id:
        money._allowed(ctx, "expenses.claims.cancel")
    resubmit_claim(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        claim_id=record_id,
        actor_reference=ctx.actor_id,
        recorded_at=ctx.now,
    )


def _rename(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=record_id, lock=True)
    if money._person(ctx) != claim.claimant_party_id:
        raise NotPermitted("only the person claiming changes this")
    if claim.status != ClaimStatus.DRAFT:
        raise InvalidLifecycle("only a draft claim is changed")
    _changeable(ctx.db, ctx.tenant_id, claim.id)
    purpose = str(values.get("new_purpose") or "").strip()
    if not purpose:
        raise InvalidCommand("say what it is for")
    claim.purpose = purpose[:500]
    ctx.db.flush()


def _use_advance(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    # their own claim from their own advance needs no right of the payer's: the
    # kernel has locked the claim as theirs, and `use_advance` asks the right of
    # whoever is not the advance's person
    if ctx.audience != OWN:
        money._allowed(ctx, money.PAY_PERMISSION)
    money.use_advance(ctx, UUID(str(values["advance"])), record_id)


def _book(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    money.book_claim(ctx, record_id)


def _check_receipt(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    money._allowed(ctx, "expenses.receipts.check")
    receipt = UUID(str(values["receipt"]))
    if str(receipt) not in {o.value for o in unchecked_receipts(ctx, record_id)}:
        raise InvalidCommand("choose a receipt of this claim that is not checked")
    record_receipt_verification(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        receipt_id=receipt,
        status=ReceiptVerificationStatus(str(values["outcome"])),
        verification_reference=str(values["checked_by_means"]),
        verified_at=ctx.now,
    )


def _take_back_use(
    ctx: ListContext,
    record_id: UUID,
    *,
    reason: str,
    day: Any,
    values: Any,
    **_: Any,
) -> None:
    use = UUID(str(values["use"]))
    if str(use) not in {o.value for o in live_uses(ctx, record_id)}:
        raise InvalidCommand("choose a use or repayment of this advance that stands")
    said = str(values.get("money_reached") or "")
    money.undo_advance_use(
        ctx,
        use,
        reason=reason,
        day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
        reached=said == "yes" if said in ("yes", "no") else None,
    )


def _account(ctx: ListContext, record_id: UUID, said: Any) -> UUID:
    """The chosen account, only if it is one the list offers this person."""
    if str(said) not in {o.value for o in cash_accounts(ctx, record_id)}:
        raise InvalidCommand("choose an account from the list")
    return UUID(str(said))


def _paid(values: Any) -> dict[str, Any]:
    return {
        "day": values["payment_date"],
        "reference": str(values["payment_reference"]).strip(),
    }


def _pay_claim(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    money.pay_claim_by_hand(
        ctx,
        record_id,
        from_account_id=_account(ctx, record_id, values["pay_from"]),
        bank_account=str(values.get("bank_account") or ""),
        **_paid(values),
    )


def _pay_out(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    money.pay_advance_by_hand(
        ctx,
        record_id,
        from_account_id=_account(ctx, record_id, values["pay_from"]),
        bank_account=str(values.get("bank_account") or ""),
        **_paid(values),
    )


def _repaid(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    money.repay_advance(
        ctx,
        record_id,
        amount=Decimal(str(values["repaid_amount"])),
        into_account_id=_account(ctx, record_id, values["pay_into"]),
        bank_account=str(values.get("bank_account") or ""),
        **_paid(values),
    )


def _left(values: Any) -> bool | None:
    said = str((values or {}).get("money_left") or "")
    return said == "yes" if said in ("yes", "no") else None


def _take_back_claim_payment(
    ctx: ListContext,
    record_id: UUID,
    *,
    reason: str,
    day: Any,
    values: Any = None,
    **_: Any,
) -> None:
    money.undo_claim_payment(
        ctx,
        record_id,
        reason=reason,
        day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
        left=_left(values),
    )


def _withdraw(
    ctx: ListContext, record_id: UUID, *, reason: str, day: Any, **_: Any
) -> None:
    money.cancel_approved_claim(
        ctx,
        record_id,
        reason=reason,
        day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
    )


def _submit_advance(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    money.submit_advance(ctx, record_id)


def _change_advance_amount(
    ctx: ListContext, record_id: UUID, *, values: Any, **_: Any
) -> None:
    try:
        amount = Decimal(str(values.get("new_amount")).replace(",", "").strip())
    except ArithmeticError:
        raise InvalidCommand("give an amount of money") from None
    if not amount.is_finite():
        raise InvalidCommand("give an amount of money")
    # on one's own page only one's own, also for who asks for others
    if ctx.audience == OWN:
        held = money._advance(ctx, record_id)
        if money._person(ctx) != held.person_party_id:
            raise NotPermitted("only its own person changes an advance")
    money.change_advance_amount(ctx, record_id, amount)


def _cancel_advance(
    ctx: ListContext, record_id: UUID, *, reason: str, **_: Any
) -> None:
    money.cancel_advance(ctx, record_id, reason)


def _take_back_advance(
    ctx: ListContext,
    record_id: UUID,
    *,
    reason: str,
    day: Any,
    values: Any = None,
    **_: Any,
) -> None:
    money.undo_advance_payment(
        ctx,
        record_id,
        reason=reason,
        day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
        left=_left(values),
    )


def _publish(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    publish_policy(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        policy_id=record_id,
        published_at=ctx.now,
    )


def _retire(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    retire_policy(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        policy_id=record_id,
        retired_at=ctx.now,
    )


# --- company cards ------------------------------------------------------------


def _hand_out(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.hand_out(ctx, record_id, UUID(str(values["holder"])), values["from_day"])


def _end_holding(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.end_holding(ctx, record_id, values["until_day"])


def _card_to(status: CardStatus) -> Callable[..., None]:
    def run(ctx: ListContext, record_id: UUID, **_: Any) -> None:
        cards.set_status(ctx, record_id, status)

    return run


def _take_statement(
    ctx: ListContext, record_id: UUID, *, values: Any, **_: Any
) -> None:
    cards.import_statement(ctx, record_id, str(values["statement_lines"]))


def _feed(ctx: ListContext) -> Any:
    found = feed_of(ctx)
    if found is None:
        raise InvalidLifecycle(
            "bringing in bank lines is off: link banking to expenses first"
        )
    return found


def _bring_in(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    _feed(ctx).bring_in(ctx, record_id, None)


def _bring_in_back(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    _feed(ctx).bring_in(
        ctx,
        record_id,
        UUID(str(values["bank_line"])),
        _decimal(values, "charged"),
        "credit",
    )


def _bring_in_one(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    _feed(ctx).bring_in(
        ctx, record_id, UUID(str(values["bank_line"])), _decimal(values, "charged")
    )


def _decimal(values: Any, name: str) -> Decimal | None:
    given = values.get(name)
    return None if given in (None, "") else Decimal(str(given))


def _explain(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.claim_line(
        ctx,
        record_id,
        category_id=UUID(str(values["category"])),
        description=str(values["description"]),
        tax=_decimal(values, "vat") or Decimal(0),
        private_part=_decimal(values, "private_part") or Decimal(0),
    )


def _private(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.make_private(ctx, record_id, _decimal(values, "private_amount"))


def _not_private(ctx: ListContext, record_id: UUID, *, reason: str, **_: Any) -> None:
    cards.not_private(ctx, record_id, reason)


def _no_proof(ctx: ListContext, record_id: UUID, *, reason: str, **_: Any) -> None:
    cards.accept_no_proof(ctx, record_id, reason)


def _refund_of(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    part = str(values.get("part") or "")
    cards.refund(ctx, record_id, UUID(str(values["purchase"])), part)


def _repays(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.repayment(ctx, record_id, UUID(str(values["debt"])))


def _dispute(ctx: ListContext, record_id: UUID, *, reason: str, **_: Any) -> None:
    cards.dispute(ctx, record_id, reason)


def _dispute_over(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    cards.dispute_over(ctx, record_id)


def _double(
    ctx: ListContext, record_id: UUID, *, reason: str, values: Any, **_: Any
) -> None:
    cards.mark_double(ctx, record_id, UUID(str(values["first"])), reason)


def _not_of_card(ctx: ListContext, record_id: UUID, *, reason: str, **_: Any) -> None:
    cards.not_of_this_card(ctx, record_id, reason)


def _our_payment(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.our_payment(ctx, record_id, str(values["payment"]))


def _book_line(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    cards.book_line(ctx, record_id)


def _in_opening(ctx: ListContext, record_id: UUID, *, values: Any, **_: Any) -> None:
    cards.in_opening(ctx, record_id, str(values["opening_entry"]))


def _settled_before(
    ctx: ListContext, record_id: UUID, *, values: Any, **_: Any
) -> None:
    cards.settled_before(ctx, record_id, str(values["settled_how"]))


def _not_a_refund(ctx: ListContext, record_id: UUID, **_: Any) -> None:
    cards.not_a_refund(ctx, record_id)


def _answered(model: type, run: Callable[..., None]) -> Callable[..., Answer]:
    def carried(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str | None,
        day: Any,
        values: Any,
    ) -> Answer:
        with refusals(), ctx.db.begin_nested():  # all of it or nothing
            run(ctx, record_id, reason=reason or "", day=day, values=values)
        row: Any = ctx.db.get(model, record_id)
        status = getattr(row, model.__kind__.lifecycle.column)  # type: ignore[attr-defined]
        return Answer("done", record_id, ctx.actor_id, ctx.now, str(status))

    return carried


_BUTTONS: dict[type, dict[str, Callable[..., None]]] = {
    CompanyCard: {
        "hand_out": _hand_out,
        "end_holding": _end_holding,
        "block": _card_to(CardStatus.BLOCKED),
        "unblock": _card_to(CardStatus.ACTIVE),
        "end": _card_to(CardStatus.ENDED),
        "take_statement": _take_statement,
        "bring_in": _bring_in,
        "bring_in_back": _bring_in_back,
        "bring_in_one": _bring_in_one,
    },
    CardLine: {
        "explain": _explain,
        "private": _private,
        "not_private": _not_private,
        "no_proof": _no_proof,
        "refund_of": _refund_of,
        "not_a_refund": _not_a_refund,
        "our_payment": _our_payment,
        "book_line": _book_line,
        "in_opening": _in_opening,
        "settled_before": _settled_before,
        "not_of_card": _not_of_card,
        "repays": _repays,
        "dispute": _dispute,
        "dispute_over": _dispute_over,
        "double": _double,
    },
    ExpensePolicy: {"publish": _publish, "retire": _retire},
    ExpenseClaim: {
        "submit": _submit_claim,
        "cancel": _cancel_claim,
        "reopen": _reopen,
        "rename": _rename,
        "use_advance": _use_advance,
        "check_receipt": _check_receipt,
        "book": _book,
        "pay": _pay_claim,
        "take_back_payment": _take_back_claim_payment,
        "withdraw_approval": _withdraw,
    },
    CashAdvance: {
        "submit": _submit_advance,
        "change_amount": _change_advance_amount,
        "cancel": _cancel_advance,
        "pay_out": _pay_out,
        "repaid": _repaid,
        "take_back_use": _take_back_use,
        "take_back_payment": _take_back_advance,
    },
}


def _not_theirs(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    claim = ctx.db.get(ExpenseClaim, record_id)
    if claim is not None and str(claim.claimant_party_id) != ctx.actor_id:
        return "Only the person claiming changes this."
    return plain()


def _not_their_advance(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    row = ctx.db.get(CashAdvance, record_id)
    if row is not None:
        if ctx.actor_id not in (str(row.person_party_id), str(row.requested_by_id)):
            return "Only its person or who asked for it changes this."
        if row.kind != "advance":
            return "A private debt is what was spent: cancel it if it is wrong."
    return plain()


def _no_receipt(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return plain() or (
        None if unchecked_receipts(ctx, record_id) else "There is no receipt to check."
    )


def _no_use(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return plain() or (
        None
        if live_uses(ctx, record_id)
        else "Nothing of this advance is used or paid back."
    )


def _no_advance(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return plain() or (
        None
        if open_advances(ctx, record_id)
        else "This person has no advance with money left."
    )


_WHY_NOT: dict[tuple[type, str], Any] = {
    (ExpenseClaim, "rename"): _not_theirs,
    (ExpenseClaim, "use_advance"): _no_advance,
    (ExpenseClaim, "check_receipt"): _no_receipt,
    (CashAdvance, "change_amount"): _not_their_advance,
    (CashAdvance, "take_back_use"): _no_use,
}


#: What a person also does to their own, on their own page.
_OWN_BUTTONS: dict[type, tuple[str, ...]] = {
    ExpenseClaim: ("submit", "cancel", "reopen", "rename", "use_advance"),
    CashAdvance: ("submit", "change_amount"),
    CardLine: ("explain", "private", "dispute"),
}


_PAYS: Final = (
    ExpenseClaim,
    ClaimLiability,
    ClaimLiabilitySettlement,
    ClaimAccountingReceipt,
)


def _at_the_bank(*own: type[Base]) -> Callable[[], tuple[type[Base], ...]]:
    return lambda: (*own, *money.paid_once_writes())


def _brought_in() -> tuple[type[Base], ...]:
    feed = giver()
    return (
        CompanyCard,
        CardHolding,
        CardLine,
        *(() if feed is None else feed.writes),
    )


#: Money moves: the person sees what will happen before it does. Every model
#: such a press writes, each with a history, or it can't be shown.
_MONEY: Final[dict[str, Writes]] = {
    "use_advance": (*_PAYS, CashAdvance, AdvanceUse),
    "take_back_use": _at_the_bank(
        *_PAYS, ClaimSettlementReversal, CashAdvance, AdvanceUse, CardLine
    ),
    "pay": _at_the_bank(*_PAYS),
    "pay_out": _at_the_bank(CashAdvance),
    "repaid": _at_the_bank(CashAdvance, AdvanceUse),
    # what a bank line will book, at the rate its two figures make
    "bring_in_one": _brought_in,
    "bring_in_back": _brought_in,
}


def wire(module: ModuleManifest) -> None:
    for model, buttons in _BUTTONS.items():
        actions_of(model, module=module)
        for code, run in buttons.items():
            own = _OWN_BUTTONS.get(model, ())
            carried_by(
                model,
                code,
                _answered(model, run),
                audiences=(OWN,) if code in own else (),
                previews=code in _MONEY,
                writes=_MONEY.get(code, ()),
                why_not=_WHY_NOT.get((model, code)),
            )


__all__ = ["wire"]
