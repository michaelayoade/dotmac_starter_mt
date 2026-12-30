"""Where invoices tell customers to pay: one of the bank accounts, a typed one
where no module offers accounts, or cash. This is the only road that changes it,
the first choice too.

It is where customers send their money, so it is changed as bank details are: by
a right of its own, with a reason, the answer shown and confirmed behind the
row's lock, the history holding the account's code or the end of its number and
never a full number, and everybody with the right told in the same save. Once an
account can be chosen from the bank accounts, typed details are no longer
offered; what was typed stays until a person replaces it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext, Worked
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, PartyRoleGrant, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import STAFF, LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing.documents import (
    ACCOUNTS_POINT,
    DocumentsRefused,
    partner,
    payment_account,
)
from dotmac_billing.invoice_setup import DETAILS_CHANGE, InvoicePayment

CHANGED: Final = "billing.payment_details.changed"
NOTICE: Final = NoticeDeclaration(
    code="billing.payment_details_changed",
    label="Where invoices tell customers to pay was changed",
    variables=("currency", "what", "old_end", "new_end", "by", "why"),
    audiences=("administrators",),
    outside=(),
    channels=("screen", "email"),
    sample={
        "currency": "NGN",
        "what": "bank details typed",
        "old_end": "none",
        "new_end": "0000",
        "by": "A colleague",
        "why": "New account",
    },
)
_TEXT: Final = MessageText(
    NOTICE.code,
    "Where customers pay was changed: invoices in {currency}",
    "Invoices in {currency}: {what}. Before: {old_end}; now: {new_end}. By "
    "{by}. Reason: {why}. If nobody you know did this, put it back "
    "and tell the bank.",
)
TEXTS: Final = (_TEXT, replace(_TEXT, channel="screen"))

NOBODY_TOLD: Final = (
    "No administrator would be told of this change. Switch the message on, and "
    "make sure an administrator may change where invoices say to pay."
)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.pay_details.{code}", english)


def banking_answers() -> bool:
    """An account can be chosen from the bank accounts here."""
    try:
        partner(ACCOUNTS_POINT, "No module offers bank accounts.")
    except DocumentsRefused:
        return False
    return True


def _administrators(db: Session, tenant_id: UUID) -> list[UUID]:
    """Everybody who holds the right, as they are now."""
    tenant = db.get(Tenant, tenant_id)
    granted = db.scalars(
        select(PartyRoleGrant.party_id)
        .join(Party, Party.id == PartyRoleGrant.party_id)
        .where(Party.tenant_id == tenant_id)
        .distinct()
    ).all()
    found = []
    for person in granted:
        who = person_now(db, tenant_id, person, STAFF)
        if who is None or tenant is None:
            continue
        try:
            if authorize_party(db, tenant=tenant, party=who, code=DETAILS_CHANGE):
                found.append(person)
        except UndeclaredPermissionError:
            return []
    return found


def _row(db: Session, tenant_id: UUID, record_id: object) -> InvoicePayment:
    row = db.get(InvoicePayment, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise ConflictError("There is no way to pay like this.", code="blocked")
    return row


def _given(values: Mapping[str, Any], name: str, what: str) -> str:
    value = str(values.get(name) or "").strip()
    if not value:
        raise ConflictError(f"Give the {what}.", code="blocked")
    return value


def _number(values: Mapping[str, Any]) -> str:
    number = "".join(str(values.get("new_number") or "").split())
    if not (4 <= len(number) <= 34 and number.isascii() and number.isalnum()):
        raise ConflictError(
            "An account number has 4 to 34 letters or digits.", code="blocked"
        )
    return number


def _typed(values: Mapping[str, Any]) -> tuple[str, str, str]:
    """(bank, account name, number) as asked."""
    if banking_answers():
        raise ConflictError(
            "Choose one of the company's bank accounts instead.", code="blocked"
        )
    return (
        _given(values, "new_bank", "bank")[:160],
        _given(values, "new_name", "account name")[:160],
        _number(values),
    )


def _said(
    db: Session,
    row: InvoicePayment,
    *,
    what: str,
    old: str,
    new: str,
    why: str,
    actor_id: str,
) -> None:
    """The history and the message, in the same save as the change."""
    write_audit_event(
        db,
        tenant_id=row.tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action=CHANGED,
        entity_type="invoice_payment",
        entity_id=str(row.id),
        details={"old": old, "new": new, "what": what, "reason": why},
    )
    actor = db.get(Party, UUID(actor_id))
    now = datetime.now(UTC)
    made = raise_notice(
        db,
        row.tenant_id,
        NOTICE.code,
        key=f"invoice_payment:{row.id}:{now.isoformat()}",
        values={
            "currency": row.currency_code,
            "what": what,
            "old_end": old or "none",
            "new_end": new or "none",
            "by": actor_id if actor is None else actor.display_name,
            "why": why,
        },
        audiences={"administrators": _administrators(db, row.tenant_id)},
        now=now,
    )
    if not made:
        raise ConflictError(NOBODY_TOLD, code="blocked")


def _stands(row: InvoicePayment) -> str:
    """As the history says it: the account's code, the end of a typed number,
    or cash."""
    return row.account_code or row.number_end or ("cash" if row.cash else "")


def _put(
    ctx: ListContext,
    row: InvoicePayment,
    *,
    what: str,
    why: str,
    account: str = "",
    typed: tuple[str, str, str] | None = None,
    cash: bool = False,
) -> None:
    """The one writer of where customers pay. ``row`` is locked."""
    old = _stands(row)
    with ctx.db.begin_nested():
        clear_typed(row)
        row.account_code = account or None
        row.cash = cash
        if typed is not None:
            row.bank_name, row.account_name, row.account_number = typed
            row.number_end = typed[2][-4:]
        ctx.db.flush()
        _said(
            ctx.db,
            row,
            what=what,
            old=old,
            new=_stands(row),
            why=why,
            actor_id=ctx.actor_id,
        )


def _shown(ctx: ListContext, row: InvoicePayment) -> tuple[str, str]:
    """(bank, end of the number) customers are told today."""
    if row.account_code and banking_answers():
        found = payment_account(
            ctx.db, ctx.tenant_id, row.account_code, row.currency_code
        )
        if found is not None:
            return _ends(found)
    return row.bank_name or "", row.number_end or ""


def _ends(found: Mapping[str, str | None]) -> tuple[str, str]:
    number = found.get("account_reference") or ""
    return found.get("bank_name") or "", number[-4:]


def _answer(
    ctx: ListContext,
    row: InvoicePayment,
    *,
    account: str = "",
    bank: str = "",
    name: str = "",
    end: str = "",
    cash: bool = False,
) -> Worked:
    was_bank, was_end = _shown(ctx, row)
    return Worked(
        columns=("", "Now", "New"),
        rows=(
            ("Account on our lists", row.account_code or "", account),
            ("Bank", was_bank, bank),
            ("Account name", row.account_name or "", name),
            ("Number ends in", was_end, end),
            ("Paid in cash", "yes" if row.cash else "no", "yes" if cash else "no"),
        ),
    )


def _chosen(
    ctx: ListContext, row: InvoicePayment, values: Mapping[str, Any]
) -> tuple[str, str, str]:
    """(code, bank, end of the number) as asked; all empty: no account named."""
    if not banking_answers():
        raise ConflictError(
            "No module offers bank accounts here: use Set bank details.",
            code="blocked",
        )
    code = str(values.get("new_account") or "").strip()
    if not code:
        return "", "", ""
    found = payment_account(ctx.db, ctx.tenant_id, code, row.currency_code)
    if found is None:
        raise ConflictError(
            "Name an open account of this currency that is shown on invoices.",
            code="blocked",
        )
    return (code, *_ends(found))


def choose_account(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    why = _given(values, "why", "reason")[:200]
    row = _row(ctx.db, ctx.tenant_id, record_id)
    code, _, _ = _chosen(ctx, row, values)
    confirm_worked()  # after the lock: what was shown still stands
    what = "one of our accounts was chosen" if code else "no account is named now"
    _put(ctx, row, what=what, why=why, account=code)


def set_details(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    typed = _typed(values)
    why = _given(values, "why", "reason")[:200]
    row = _row(ctx.db, ctx.tenant_id, record_id)
    confirm_worked()
    _put(ctx, row, what="bank details typed", why=why, typed=typed)


def pay_in_cash(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    why = _given(values, "why", "reason")[:200]
    row = _row(ctx.db, ctx.tenant_id, record_id)
    confirm_worked()
    _put(ctx, row, what="customers are told to pay in cash", why=why, cash=True)


def clear_typed(row: InvoicePayment) -> None:
    row.bank_name = row.account_name = None
    row.account_number = row.number_end = None
    row.cash = False


def _choice_work(ctx: ListContext, record_id: str, values: Any) -> Worked:
    row = _row(ctx.db, ctx.tenant_id, record_id)
    code, bank, end = _chosen(ctx, row, values)
    return _answer(ctx, row, account=code, bank=bank, end=end)


def _details_work(ctx: ListContext, record_id: str, values: Any) -> Worked:
    bank, name, number = _typed(values)
    row = _row(ctx.db, ctx.tenant_id, record_id)
    return _answer(ctx, row, bank=bank, name=name, end=number[-4:])


def _cash_work(ctx: ListContext, record_id: str, values: Any) -> Worked:
    return _answer(ctx, _row(ctx.db, ctx.tenant_id, record_id), cash=True)


_WHY: Final = ActionField("why", _word("why", "Why"), required=True, max_length=200)


def actions() -> tuple[Any, ...]:
    return (
        action(
            "choose_account",
            _word("choose", "Choose the account"),
            DETAILS_CHANGE,
            choose_account,
            ask=(
                ActionField(
                    "new_account",
                    _word("account", "Bank account (name on our lists)"),
                    max_length=60,
                ),
                _WHY,
            ),
            works_out=_choice_work,
            confirm=_word("choose.confirm", "Change where customers are told to pay?"),
            when=lambda ctx: banking_answers(),
        ),
        action(
            "set_bank_details",
            _word("set", "Set bank details"),
            DETAILS_CHANGE,
            set_details,
            ask=(
                ActionField(
                    "new_bank", _word("bank", "Bank"), required=True, max_length=160
                ),
                ActionField(
                    "new_name",
                    _word("name", "Account name"),
                    required=True,
                    max_length=160,
                ),
                ActionField(
                    "new_number",
                    _word("number", "Account number"),
                    "password",
                    required=True,
                ),
                _WHY,
            ),
            works_out=_details_work,
            confirm=_word("set.confirm", "Tell customers to pay into this account?"),
            when=lambda ctx: not banking_answers(),
        ),
        action(
            "pay_in_cash",
            _word("cash", "Be paid in cash"),
            DETAILS_CHANGE,
            pay_in_cash,
            ask=(_WHY,),
            works_out=_cash_work,
            confirm=_word("cash.confirm", "Tell customers to pay in cash?"),
        ),
    )


__all__ = [
    "CHANGED",
    "NOTICE",
    "TEXTS",
    "actions",
    "banking_answers",
    "choose_account",
    "clear_typed",
    "pay_in_cash",
    "set_details",
]
