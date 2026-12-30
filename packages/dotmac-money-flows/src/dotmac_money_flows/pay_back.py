"""Paying a customer's unused money back: the request, its checks, and the
record of how it was sent.

Billing books both steps (``billing.pay_back.*``). No money leaves from here:
a person pays at the bank and records how, with a reference used once. Sending
through the integrator is not built. The setting "Pay credit back" starts off
and every right is held by nobody.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID, uuid4, uuid5

from dotmac_billing import (
    IS_OUT,
    ON_RESTORED,
    ON_WITHDRAWN,
    AskPayBack,
    BillingError,
    BillingPorts,
    CancelPayBack,
    DocumentsRefused,
    Payable,
    PayBackReturned,
    PayBackSent,
    account_facts,
    account_of_settlement,
    billing_commands,
    free_money,
    lock_accounts,
    owed_of,
    payable,
    standing_paid,
)
from dotmac_kernel import command_guard
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Command, Key, run_command
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    day,
    existing,
    kept,
    kind,
    moment,
    none,
    reference,
    text,
)
from dotmac_kernel.doctype import amount as amount_field
from dotmac_kernel.doctype import currency as currency_field
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError, DomainError, ForbiddenError
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    Worked,
)
from dotmac_kernel.module_choice import left_out_holding
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_kind import action
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import SettingsField
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_money_flows import waiting
from dotmac_money_flows._offered import offered
from dotmac_money_flows.funded_charge import paid_waiting, still_to_pay
from dotmac_money_flows.pay_back_models import (
    CreditPayBack,
    CreditPayBackLine,
    CreditPayBackSend,
)

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(["pay_back_card_days", "pay_credit_back"])

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "pay_back_always_second": (("billing.pay_back.approve",),),
    "pay_back_card_days": (
        ("billing.pay_back.ask", "billing.pay_back.approve", "billing.pay_back.paid"),
    ),
    "pay_back_most_per_day": (("billing.pay_back.approve",),),
    "pay_back_most_per_request": (("billing.pay_back.approve",),),
    "pay_back_name_check": (("billing.pay_back.approve",),),
    "pay_back_typist_may_not_approve": (
        ("billing.pay_back.ask", "billing.pay_back.approve"),
    ),
    "pay_credit_back": (
        ("billing.pay_back.ask", "billing.pay_back.approve", "billing.pay_back.paid"),
    ),
    "close_to_be_paid_back": (("customers.manage",),),
}

READ: Final = "money_flows.pay_back.read"
CHANGE: Final = "money_flows.pay_back.change"
ASK: Final = "billing.pay_back.ask"
APPROVE: Final = "billing.pay_back.approve"
CONFIRM_NAME: Final = "billing.pay_back.confirm_name"
PAID: Final = "billing.pay_back.paid"
RETURNED: Final = "billing.pay_back.returned"
CANCEL: Final = "billing.pay_back.cancel"
_SUBJECT: Final = "money_flows.credit_pay_back"
#: How banking knows a request: paid once, by a file or by hand.
_SOURCE: Final = "money_flows.credit_pay_back"
_DOMAIN: Final = SettingDomain("money_flows")


def _setting(key: str, kind_: Any, default: Any, label: str) -> Any:
    return SettingSpec(
        domain=_DOMAIN, key=key, value_type=kind_, default=default, label=label
    )


ON: Final = _setting(
    "pay_credit_back", SettingValueType.boolean, False, "Pay credit back"
)
MOST_PER_REQUEST: Final = _setting(
    "pay_back_most_per_request",
    SettingValueType.integer,
    0,
    "Most per request without a second person (0: no limit)",
)
MOST_PER_DAY: Final = _setting(
    "pay_back_most_per_day",
    SettingValueType.integer,
    0,
    "Most one person asks in a day without a second (0: no limit)",
)
ALWAYS_SECOND: Final = _setting(
    "pay_back_always_second",
    SettingValueType.boolean,
    False,
    "A second person for every request",
)
CARD_DAYS: Final = _setting(
    "pay_back_card_days",
    SettingValueType.integer,
    60,
    "Days before money paid online can be paid back",
)
NEEDS_NAME_CHECK: Final = _setting(
    "pay_back_name_check", SettingValueType.boolean, True, "Needs a name check"
)
TYPIST_MAY_NOT_APPROVE: Final = _setting(
    "pay_back_typist_may_not_approve",
    SettingValueType.boolean,
    False,
    "Whoever typed the account may not approve it",
)
SETTINGS: Final = (
    (TYPIST_MAY_NOT_APPROVE, "switch"),
    (ON, "switch"),
    (MOST_PER_REQUEST, "number"),
    (MOST_PER_DAY, "number"),
    (ALWAYS_SECOND, "switch"),
    (CARD_DAYS, "number"),
    (NEEDS_NAME_CHECK, "switch"),
)


def offer_settings() -> None:
    """Register them, by the variant that has their page (`with_accounts`).

    Not on import: every application with money flows imports this file, and one
    without that page holds settings nobody can change."""
    register_specs([*(spec for spec, _ in SETTINGS), CLOSE_PAY_BACK])


def _setting_of(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve(db, spec, tenant_id=tenant_id)


def _word(key: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.pay_back.{key}", english)


#: Why paying back is refused. Billing's account button finds its own word by
#: the name, the last part of the key.
_WORDS: Final = {
    "off": "Paying credit back is switched off",
    "not_now": "This is not possible now",
    "amount": "That is more than can be paid back",
    "nothing": "There is nothing that can be paid back",
    "too_new": "It was paid too recently to be paid back yet",
    "opening": "Opening credit cannot be paid back yet",
    "other_payer": "Someone else paid this; it cannot be paid back yet",
    "no_customer": "The account belongs to no customer",
    "unpriced": "It is not known yet what is still to pay",
    "number": "An account number has 4 to 34 letters or digits",
    "over": "It is cancelled or sent already",
    "not_sent": "It has not been sent",
    "second": "A second person has to approve it first",
    "own": "Another person has to be the second",
    "no_number": "Say which account it goes to first",
    "unknown": "The bank does not know this account",
    "differs": "The account is in another name",
    "unchecked": "The account's name is not checked",
    "used": "This reference is already used",
    "day": "That day is still to come",
    "gone": "The payment was taken back",
    "with_bank": "It is in a bank file",
    "taken_back": (
        "A provider or bank took this money back as well. Take that back first."
    ),
    "bank_unread": "Banking can't be read: a bank file may be out",
    "no_ledger": "Name the ledger account of the paying bank account first",
}


def _said(name: str) -> LocalizedText:
    return _word(f"said.{name}", _WORDS[name])


_OFF: Final = _said("off")
_NOT_NOW: Final = _said("not_now")
_AMOUNT: Final = _said("amount")
_NOTHING: Final = _said("nothing")
_TOO_NEW: Final = _said("too_new")
_OPENING: Final = _said("opening")
_OTHER_PAYER: Final = _said("other_payer")
_NO_CUSTOMER: Final = _said("no_customer")
_UNPRICED: Final = _said("unpriced")
_NUMBER: Final = _said("number")
_OVER: Final = _said("over")
_NOT_SENT: Final = _said("not_sent")
_SECOND: Final = _said("second")
_OWN: Final = _said("own")
_NO_NUMBER: Final = _said("no_number")
_UNKNOWN: Final = _said("unknown")
_DIFFERS: Final = _said("differs")
_UNCHECKED: Final = _said("unchecked")
_USED: Final = _said("used")
_DAY: Final = _said("day")
_GONE: Final = _said("gone")
_WITH_BANK: Final = _said("with_bank")
_TAKEN_BACK: Final = _said("taken_back")
_REFUSALS: Final = tuple(_said(name) for name in _WORDS)
_SAID: Final = {
    "billing.pay_back_payment_gone": _GONE,
    "billing.pay_back_cancelled": _OVER,
    "billing.pay_back_paid": _OVER,
    "billing.pay_back_taken_back": _TAKEN_BACK,
}

# ── What the application supplies ────────────────────────────────────────────


class PayBackTaken(Exception):
    """The bank has this payment already."""


class NameCheckRefused(Exception):
    """The name cannot be asked about now."""


class PayBackBank(Protocol):
    """The paying bank's "paid once": bound by the application."""

    def standing(
        self, db: Session, tenant_id: UUID, kind_: str, source_id: UUID
    ) -> str | None: ...

    def claim(
        self, ctx: ListContext, kind_: str, source_id: UUID, reference_: str
    ) -> None:
        """Raises ``PayBackTaken``."""

    def release(
        self, ctx: ListContext, kind_: str, source_id: UUID, why: str
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class NameAnswer:
    check_id: UUID
    status: str  # "fits" | "differs" | "not_found" | "waiting"
    confirmed: bool  # another name, accepted by a person


class NameChecks(Protocol):
    """Whose account a number is, asked outside: bound by the application."""

    def ask(
        self,
        db: Session,
        tenant_id: UUID,
        subject: tuple[str, str, str],
        number: str,
        bank_code: str,
        expected_name: str,
        asked_by: UUID,
    ) -> None:
        """Raises ``NameCheckRefused``."""

    def of(
        self,
        db: Session,
        tenant_id: UUID,
        subject: tuple[str, str, str],
        number: str,
        bank_code: str,
    ) -> NameAnswer | None: ...

    def confirm(
        self, db: Session, tenant_id: UUID, check_id: UUID, actor_party_id: UUID
    ) -> None:
        """Raises ``NameCheckRefused``."""


class AccountHolders(Protocol):
    """Who holds the account: bound by the application."""

    def name_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID
    ) -> str | None: ...

    def tell(
        self,
        db: Session,
        tenant_id: UUID,
        customer_id: UUID,
        what: str,  # "asked" | "sent"
        values: dict[str, str],
        key: str,
        account_id: UUID,
    ) -> None:
        """At the address already on record."""


_holders: list[AccountHolders] = []
_bank: list[PayBackBank] = []
_names: list[NameChecks] = []


def bind_pay_back(
    bank: PayBackBank | None,
    names: NameChecks | None,
    holders: AccountHolders | None,
) -> None:
    """Without them: no bank file, no name counts as checked, and nothing can be
    asked for, since no account has a holder."""
    _holders[:] = [] if holders is None else [holders]
    _bank[:] = [] if bank is None else [bank]
    _names[:] = [] if names is None else [names]


def _holder_name(db: Session, tenant_id: UUID, customer_id: UUID) -> str | None:
    return _holders[0].name_of(db, tenant_id, customer_id) if _holders else None


def _standing(db: Session, tenant_id: UUID, source_id: UUID) -> str | None:
    if not _bank:
        return None
    return _bank[0].standing(db, tenant_id, _SOURCE, source_id)


def _may_be_with_bank(db: Session, tenant_id: UUID, source_id: UUID) -> bool:
    """With the bank, or Banking keeps a file that can't be read here (D-1970):
    then it counts as out, and is never undone."""
    if not _bank and left_out_holding(db, "banking"):
        return True
    return _standing(db, tenant_id, source_id) is not None


def _subject(row: CreditPayBack) -> tuple[str, str, str]:
    return (_SUBJECT, str(row.id), "number")


def _tell(ctx: ListContext, row: CreditPayBack, what: str, key: str) -> None:
    if row.customer_id is None:
        return
    if _holders:
        _holders[0].tell(
            ctx.db,
            ctx.tenant_id,
            row.customer_id,
            what,
            {
                "amount": f"{row.currency} {row.amount:,.2f}",
                "bank": row.bank_code,
                "ending": row.number_end,
            },
            f"{row.id}:{key}",
            row.billing_account_id,
        )


# ── Billing's commands ───────────────────────────────────────────────────────


def _billing(ctx: ListContext, name: str, value: Any, key: str) -> UUID:
    commands = billing_commands(BillingPorts())
    try:
        done = run_command(ctx, commands[name], value, Key("form", key))
    except ForbiddenError:
        raise ActionForbidden(name.replace(".", "_")) from None
    except BillingError as error:
        raise ActionRefused(_SAID.get(error.code, _NOT_NOW)) from None
    except DomainError:
        raise ActionRefused(_NOT_NOW) from None
    return done.record_id


# ── Asking ───────────────────────────────────────────────────────────────────


def _given(values: Mapping[str, Any], name: str) -> str:
    value = values.get(name)
    return "" if value is None else str(value).strip()


def _asked(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> tuple[Payable, list[tuple[UUID, Decimal]], Decimal, str, str, UUID]:
    """What would be asked: (billing's answer, what of each payment, the total,
    the payer's name, the payer note, the customer). One request takes the
    payments of one payer."""
    db, tenant_id = ctx.db, ctx.tenant_id
    scope = TenantScope(tenant_id)
    days = int(_setting_of(db, tenant_id, CARD_DAYS))
    found = payable(
        db,
        scope=scope,
        account_id=account_id,
        cleared_before=ctx.now - timedelta(days=days),
    )
    try:
        owing = still_to_pay(db, tenant_id, account_id, ctx.now)
    except DocumentsRefused:
        # no amount stands in for it: nothing goes back until it is known
        raise ActionRefused(_UNPRICED) from None
    ceiling = found.ceiling - owing
    _, customer_id = account_facts(db, scope=scope, account_id=account_id)
    holder = None if customer_id is None else _holder_name(db, tenant_id, customer_id)
    if customer_id is None or holder is None:
        raise ActionRefused(_NO_CUSTOMER)
    # money of someone nobody can name goes back to nobody yet
    named = [p for p in found.payments if not p.paid_by or p.paid_by_name]
    if ceiling <= 0 or not named:
        if found.payments and not named:
            raise ActionRefused(_OTHER_PAYER)
        if found.too_new > 0:
            raise ActionRefused(_TOO_NEW)
        if found.ceiling > 0 and not found.payments:
            raise ActionRefused(_OPENING)
        raise ActionRefused(_NOTHING)
    first = named[0]
    payer = (first.paid_by, first.paid_by_name)
    theirs = [p for p in named if (p.paid_by, p.paid_by_name) == payer]
    most = min(ceiling, sum((p.free for p in theirs), Decimal(0)))
    said = _given(values, "amount")
    wanted = Decimal(said) if said else most
    places = Decimal(1).scaleb(-found.minor_units)
    if not 0 < wanted <= most or wanted != wanted.quantize(places):
        raise ActionRefused(_AMOUNT)
    parts: list[tuple[UUID, Decimal]] = []
    left = wanted
    for payment in theirs:
        take = min(payment.free, left)
        if take > 0:
            parts.append((payment.settlement_id, take))
            left -= take
    name = first.paid_by_name or holder
    note = "" if first.paid_by else "payer not known"
    return found, parts, wanted, name, note, customer_id


def _works(ctx: ListContext, account_id: UUID, values: Mapping[str, Any]) -> Worked:
    found, _, wanted, name, note, _ = _asked(ctx, account_id, values)
    wanted = wanted.quantize(Decimal(1).scaleb(-found.minor_units))
    said = f"{wanted:,}"
    checked = _setting_of(ctx.db, ctx.tenant_id, NEEDS_NAME_CHECK)
    return Worked(
        columns=("", found.currency),
        rows=(
            ("To be paid back", said),
            ("To (name on record)", f"{name} {note}".strip()),
            ("Name check", "asked when you press" if checked else "not checked"),
        ),
        totals=((f"Paid back {found.currency}", wanted),),
    )


def _asked_today(ctx: ListContext) -> Decimal:
    today = ctx.now.replace(hour=0, minute=0, second=0, microsecond=0)
    return Decimal(
        ctx.db.scalar(
            select(func.coalesce(func.sum(CreditPayBack.amount), 0)).where(
                CreditPayBack.tenant_id == ctx.tenant_id,
                CreditPayBack.asked_by == str(ctx.actor_id),
                CreditPayBack.asked_at >= today,
                CreditPayBack.cancelled_at.is_(None),
            )
        )
    )


def _needs_second(ctx: ListContext, wanted: Decimal) -> bool:
    per = int(_setting_of(ctx.db, ctx.tenant_id, MOST_PER_REQUEST))
    daily = int(_setting_of(ctx.db, ctx.tenant_id, MOST_PER_DAY))
    return bool(
        _setting_of(ctx.db, ctx.tenant_id, ALWAYS_SECOND)
        or (per and wanted > per)
        or (daily and _asked_today(ctx) + wanted > daily)
    )


def _put_account(ctx: ListContext, row: CreditPayBack, code: str, number: str) -> None:
    plain = "".join(number.split()).replace("-", "")
    if not (4 <= len(plain) <= 34 and plain.isalnum()):
        raise ActionRefused(_NUMBER)
    row.bank_code, row.number_end = code, plain[-4:]
    put_secret(row, "number_secret_sealed", plain)
    row.name_confirmed_by = row.name_confirmed_why = None
    row.approved_by = row.approved_at = None
    row.account_set_by = str(ctx.actor_id)
    _check(ctx, row, plain)


def _check(ctx: ListContext, row: CreditPayBack, number: str) -> None:
    if not _names:
        return  # nothing to ask: it stays unchecked
    try:
        _names[0].ask(
            ctx.db,
            ctx.tenant_id,
            _subject(row),
            number,
            row.bank_code,
            row.payer_name,
            UUID(str(ctx.actor_id)),
        )
    except NameCheckRefused:
        raise ActionRefused(_UNCHECKED) from None


def _answer(db: Session, tenant_id: UUID, row: CreditPayBack, number: str) -> Any:
    if not _names:
        return None
    return _names[0].of(db, tenant_id, _subject(row), number, row.bank_code)


def _ask(ctx: ListContext, account_id: UUID, values: Mapping[str, Any]) -> None:
    if not _setting_of(ctx.db, ctx.tenant_id, ON):
        raise ActionRefused(_OFF)
    found, parts, wanted, name, note, customer_id = _asked(ctx, account_id, values)
    confirm_worked()
    row = CreditPayBack(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        billing_account_id=account_id,
        customer_id=customer_id,
        payer_name=name[:255],
        payer_note=note,
        amount=wanted,
        currency=found.currency,
        reason=_given(values, "why")[:200],
        asked_by=str(ctx.actor_id),
        asked_at=ctx.now,
        needs_second=_needs_second(ctx, wanted),
    )
    ctx.db.add(row)
    _put_account(
        ctx, row, _given(values, "bank_code"), _given(values, "account_number")
    )
    ctx.db.flush()
    money = currency(found.currency)
    for settlement_id, part in parts:
        _ask_line(ctx, row, settlement_id, Money(part, money), of_order=None)
    _tell(ctx, row, "asked", ctx.key)


def _ask_line(
    ctx: ListContext,
    row: CreditPayBack,
    settlement_id: UUID,
    part: Money,
    *,
    of_order: tuple[str, str, str] | None,
    at: datetime | None = None,
) -> None:
    ref = f"pay-back:{row.id}:{settlement_id}"
    group_id = _billing(
        ctx,
        ASK,
        AskPayBack(
            billing_account_id=row.billing_account_id,
            settlement_id=settlement_id,
            amount=part,
            request_ref=str(row.id),
            occurred_at=at or ctx.now,
            source_ref=f"{ref}:asked",
            reason=row.reason or "paid back",
            actor_ref=str(ctx.actor_id),
            of_order=of_order,
        ),
        f"{ref}:asked",
    )
    ctx.db.add(
        CreditPayBackLine(
            tenant_id=ctx.tenant_id,
            pay_back_id=row.id,
            settlement_id=settlement_id,
            amount=part.amount,
            asked_group_id=group_id,
        )
    )
    ctx.db.flush()


def ask_for_order(
    ctx: ListContext,
    settlement_id: UUID,
    amount: Money,
    reason: str,
    key: str,
    *,
    of_order: tuple[str, str, str] | None,
    at: datetime | None = None,
) -> UUID:
    """An order's refund or deposit is owed, not gone: a request that a person
    completes with the account and records as sent. The same key asks once.
    Returns billing's "asked" step."""
    if not (offered(ON) and _setting_of(ctx.db, ctx.tenant_id, ON)):
        raise ActionRefused(_OFF)
    scope = TenantScope(ctx.tenant_id)
    request_id = uuid5(ctx.tenant_id, f"pay-back:{key}")
    known = ctx.db.get(CreditPayBack, request_id)
    if known is not None:
        (line,) = _lines(ctx, known)
        if line.settlement_id != settlement_id or line.amount != amount.amount:
            raise ActionRefused(_NOT_NOW)
        return line.asked_group_id
    account_id = account_of_settlement(ctx.db, scope=scope, settlement_id=settlement_id)
    _, customer_id = account_facts(ctx.db, scope=scope, account_id=account_id)
    holder = (
        None
        if customer_id is None
        else _holder_name(ctx.db, ctx.tenant_id, customer_id)
    )
    row = CreditPayBack(
        id=request_id,
        tenant_id=ctx.tenant_id,
        billing_account_id=account_id,
        customer_id=customer_id,
        payer_name=holder or "",
        payer_note="payer not known",
        amount=amount.amount,
        currency=amount.currency.code,
        reason=reason[:200],
        asked_by=str(ctx.actor_id),
        asked_at=ctx.now,
        needs_second=_needs_second(ctx, amount.amount),
    )
    ctx.db.add(row)
    ctx.db.flush()
    _ask_line(ctx, row, settlement_id, amount, of_order=of_order, at=at)
    return _lines(ctx, row)[0].asked_group_id


# ── On a request ─────────────────────────────────────────────────────────────


def _account_first(ctx: ListContext, record_id: Any) -> None:
    """The billing account before the request: a bounce holds the account and
    then writes the request, so every press takes them in that order."""
    account_id = ctx.db.scalar(
        select(CreditPayBack.billing_account_id).where(
            CreditPayBack.tenant_id == ctx.tenant_id,
            CreditPayBack.id == UUID(str(record_id)),
        )
    )
    if account_id is not None:
        lock_accounts(ctx.db, ctx.tenant_id, {account_id})


def _locked(ctx: ListContext, record_id: UUID) -> CreditPayBack:
    _account_first(ctx, record_id)
    row = ctx.db.scalar(
        select(CreditPayBack)
        .where(CreditPayBack.tenant_id == ctx.tenant_id, CreditPayBack.id == record_id)
        .with_for_update()
    )
    if row is None:
        raise ActionRefused(_NOT_NOW)
    return row


def _open(ctx: ListContext, record_id: UUID) -> CreditPayBack:
    row = _locked(ctx, record_id)
    if row.cancelled_at is not None or row.sent_on is not None:
        raise ActionRefused(_OVER)
    return row


def _bank_can_be_read(db: Session) -> None:
    """Released without Banking although the database keeps it: what is in a
    bank file can't be read (D-1970)."""
    if not _bank and left_out_holding(db, "banking"):
        raise ActionRefused(_said("bank_unread"))


def _not_with_bank(ctx: ListContext, row: CreditPayBack) -> None:
    _bank_can_be_read(ctx.db)
    if _standing(ctx.db, ctx.tenant_id, row.id) is not None:
        raise ActionRefused(_WITH_BANK)


def _lines(ctx: ListContext, row: CreditPayBack) -> list[CreditPayBackLine]:
    return list(
        ctx.db.scalars(
            select(CreditPayBackLine)
            .where(
                CreditPayBackLine.tenant_id == ctx.tenant_id,
                CreditPayBackLine.pay_back_id == row.id,
            )
            .order_by(CreditPayBackLine.id)
        )
    )


def _check_of(ctx: ListContext, row: CreditPayBack) -> NameAnswer | None:
    number = open_secret_of(row, "number_secret_sealed")
    if not number:
        raise ActionRefused(_NO_NUMBER)
    return _answer(ctx.db, ctx.tenant_id, row, number)


def _name_allows(ctx: ListContext, row: CreditPayBack) -> None:
    check = _check_of(ctx, row)
    status = None if check is None else check.status
    if status == "not_found":
        raise ActionRefused(_UNKNOWN)
    if status == "differs":
        if not check.confirmed:
            raise ActionRefused(_DIFFERS)
    elif status != "fits" and _setting_of(ctx.db, ctx.tenant_id, NEEDS_NAME_CHECK):
        raise ActionRefused(_UNCHECKED)


def _set_account(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _open(ctx, record_id)
    _not_with_bank(ctx, row)
    _put_account(ctx, row, _given(values, "to_bank"), _given(values, "account_number"))
    ctx.db.flush()
    _tell(ctx, row, "asked", ctx.key)


def _check_again(ctx: ListContext, record_id: UUID, _: Mapping[str, Any]) -> None:
    row = _open(ctx, record_id)
    number = open_secret_of(row, "number_secret_sealed")
    if not number:
        raise ActionRefused(_NO_NUMBER)
    _check(ctx, row, number)


def _confirm_name(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _open(ctx, record_id)
    check = _check_of(ctx, row)
    if check is None:
        raise ActionRefused(_UNCHECKED)
    try:
        _names[0].confirm(
            ctx.db, ctx.tenant_id, check.check_id, UUID(str(ctx.actor_id))
        )
    except NameCheckRefused:
        raise ActionRefused(_NOT_NOW) from None
    row.name_confirmed_by = str(ctx.actor_id)
    row.name_confirmed_why = _given(values, "why")[:200]
    ctx.db.flush()


def _approve(ctx: ListContext, record_id: UUID, _: Mapping[str, Any]) -> None:
    row = _open(ctx, record_id)
    if str(ctx.actor_id) == row.asked_by:
        raise ActionRefused(_OWN)
    if str(ctx.actor_id) == row.account_set_by and _setting_of(
        ctx.db, ctx.tenant_id, TYPIST_MAY_NOT_APPROVE
    ):
        raise ActionRefused(_OWN)
    confirm_worked()
    row.approved_by, row.approved_at = str(ctx.actor_id), ctx.now
    ctx.db.flush()


def _approval_shown(ctx: ListContext, record_id: str, _: Mapping[str, Any]) -> Worked:
    row = _open(ctx, UUID(str(record_id)))
    mine = str(ctx.actor_id) == row.account_set_by
    amount = Money.of(row.amount, currency(row.currency)).amount
    return Worked(
        columns=("", row.currency),
        rows=(
            ("To be paid back", f"{amount:,}"),
            ("To", f"{row.payer_name}, bank {row.bank_code} ending {row.number_end}"),
            (
                "Account typed by",
                "YOU: nobody else has looked at it" if mine else "another person",
            ),
        ),
        totals=((f"Approved {row.currency}", amount),),
    )


def _sent_values(
    row: CreditPayBack,
    line: CreditPayBackLine,
    paid_from: str,
    on: date,
    now: datetime,
    ref: str,
) -> PayBackSent:
    return PayBackSent(
        billing_account_id=row.billing_account_id,
        asked_group_id=line.asked_group_id,
        cash_ref=paid_from,
        occurred_at=now.replace(year=on.year, month=on.month, day=on.day),
        after_bounce=row.bounced_at is not None,
        source_ref=ref,
    )


def _attempt(db: Session, row: CreditPayBack) -> int:
    sends = CreditPayBackSend
    return 1 + db.scalar(
        select(func.count())
        .select_from(sends)
        .where(sends.tenant_id == row.tenant_id, sends.pay_back_id == row.id)
    )


def _keep_send(
    db: Session,
    row: CreditPayBack,
    *,
    reference_: str,
    on: date,
    paid_from: str,
    by: str,
) -> None:
    sends = CreditPayBackSend
    if db.scalar(
        select(sends.id).where(
            sends.tenant_id == row.tenant_id, sends.reference == reference_
        )
    ):
        raise ActionRefused(_USED)
    db.add(
        sends(
            tenant_id=row.tenant_id,
            pay_back_id=row.id,
            attempt=_attempt(db, row),
            reference=reference_,
            sent_on=on,
            paid_from=paid_from,
            sent_by=by,
        )
    )
    row.sent_on = on
    db.flush()


def _record_sent(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A person says it was sent: only now do the books say the money is gone."""
    row = _open(ctx, record_id)
    if row.needs_second and row.approved_at is None:
        raise ActionRefused(_SECOND)
    _name_allows(ctx, row)
    said = values["day_sent"]
    on = said if isinstance(said, date) else date.fromisoformat(str(said))
    if on > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(_DAY)
    reference_ = _given(values, "reference")
    paid_from = _given(values, "paid_from")
    attempt = _attempt(ctx.db, row)
    _bank_can_be_read(ctx.db)
    if _bank:
        try:
            # taken: no bank file can pay it as well
            _bank[0].claim(ctx, _SOURCE, row.id, reference_)
        except PayBackTaken:
            raise ActionRefused(_WITH_BANK) from None
    for line in _lines(ctx, row):
        ref = f"pay-back:{row.id}:{line.settlement_id}:paid:{attempt}"
        _billing(
            ctx,
            PAID,
            _sent_values(row, line, paid_from, on, ctx.now, ref),
            ref,
        )
    _keep_send(
        ctx.db,
        row,
        reference_=reference_,
        on=on,
        paid_from=paid_from,
        by=str(ctx.actor_id),
    )
    _tell(ctx, row, "sent", ctx.key)


def _returned(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _locked(ctx, record_id)
    if row.sent_on is None:
        raise ActionRefused(_NOT_SENT)
    scope = TenantScope(ctx.tenant_id)
    for line in _lines(ctx, row):
        paid = standing_paid(ctx.db, scope, line.asked_group_id)
        if paid is None:
            raise ActionRefused(_NOT_SENT)
        ref = f"pay-back:{paid.posting_group_id}:returned"
        _billing(
            ctx,
            RETURNED,
            PayBackReturned(
                billing_account_id=row.billing_account_id,
                paid_group_id=paid.posting_group_id,
                occurred_at=ctx.now,
                source_ref=ref,
            ),
            ref,
        )
    why = _given(values, "why")[:200]
    last = ctx.db.scalar(
        select(CreditPayBackSend)
        .where(
            CreditPayBackSend.tenant_id == ctx.tenant_id,
            CreditPayBackSend.pay_back_id == row.id,
        )
        .order_by(CreditPayBackSend.attempt.desc())
        .limit(1)
    )
    if last is not None:
        last.returned_why = why
    if _bank:
        _bank[0].release(ctx, _SOURCE, row.id, why)
    row.sent_on = None
    _forget_account(row)
    ctx.db.flush()


def _forget_account(row: CreditPayBack) -> None:
    """Never sent to the same account again by itself."""
    row.number_secret_sealed = None
    row.bank_code = row.number_end = ""
    row.account_set_by = row.approved_by = row.approved_at = None
    row.name_confirmed_by = row.name_confirmed_why = None


# ── The bank file ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, kw_only=True)
class PayOut:
    """One request a bank file may pay."""

    source_id: UUID
    customer_id: UUID | None
    payee_name: str
    bank_code: str
    account_row: Any
    account_column: str
    check_subject: tuple[str, str, str]
    amount: Money
    reference: str
    due_on: date


def waiting_to_pay(db: Session, tenant_id: UUID) -> list[UUID]:
    pay_back = CreditPayBack
    return list(
        db.scalars(
            select(pay_back.id)
            .where(
                pay_back.tenant_id == tenant_id,
                pay_back.cancelled_at.is_(None),
                pay_back.sent_on.is_(None),
                pay_back.number_end != "",
                pay_back.bounced_at.is_(None),
                pay_back.needs_second.is_(False) | pay_back.approved_at.is_not(None),
            )
            .order_by(pay_back.asked_at)
        )
    )


def to_pay(db: Session, tenant_id: UUID, source_id: UUID) -> PayOut | str | None:
    """The request as it stands now; words why it may not be paid; or None."""
    row = db.get(CreditPayBack, source_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    if row.cancelled_at is not None or row.sent_on is not None:
        return "it is cancelled or sent already"
    if row.bounced_at is not None:
        return "a payment it was asked from bounced: stop it at the bank"
    if row.needs_second and row.approved_at is None:
        return "a second person has not approved it"
    number = open_secret_of(row, "number_secret_sealed")
    if not number:
        return "no account is set"
    if _setting_of(db, tenant_id, NEEDS_NAME_CHECK):
        # the bank file has its own setting; this module's may be the stricter
        check = _answer(db, tenant_id, row, number)
        if check is None or not (
            check.status == "fits" or (check.status == "differs" and check.confirmed)
        ):
            return "the account name is not checked or not accepted"
    return PayOut(
        source_id=row.id,
        customer_id=row.customer_id,
        payee_name=row.payer_name,
        bank_code=row.bank_code,
        account_row=row,
        account_column="number_secret_sealed",
        check_subject=_subject(row),
        amount=Money.of(row.amount, currency(row.currency)),
        reference=f"PB-{row.id.hex[:12]}",
        due_on=company_day(db, tenant_id, row.asked_at),
    )


def lock_before_the_bank(
    db: Session, tenant_id: UUID, source_ids: Sequence[UUID]
) -> None:
    """The billing accounts of these requests, before Banking takes its own lock
    of a line: a bounce holds the account and then asks Banking."""
    ids = set(
        db.scalars(
            select(CreditPayBack.billing_account_id).where(
                CreditPayBack.tenant_id == tenant_id,
                CreditPayBack.id.in_(source_ids),
            )
        )
    )
    if ids:
        lock_accounts(db, tenant_id, ids)


def sent_by_bank(
    ctx: Any,
    source_id: UUID,
    *,
    day_sent: date,
    reference_: str,
    cash_ref: str | None,
    line_key: str,
) -> list[tuple[Command, Any]]:
    """The bank confirmed the line: the send is kept, and billing's commands are
    returned for the caller to run in the same save."""
    row = _locked(ctx, source_id)
    if row.cancelled_at is not None or row.sent_on is not None:
        raise ConflictError("It is cancelled or sent already.", code="blocked")
    if not cash_ref:
        raise ConflictError(_WORDS["no_ledger"], code="blocked")
    command = billing_commands(BillingPorts())[PAID]
    theirs = [
        (
            command,
            _sent_values(
                row,
                line,
                cash_ref,
                day_sent,
                ctx.now,
                f"pay-back:{line.asked_group_id}:{line_key}",
            ),
        )
        for line in _lines(ctx, row)
    ]
    _keep_send(
        ctx.db,
        row,
        # one reference serves a whole file, so the line is named with it
        reference_=f"{reference_[:40]} {line_key[-36:]}",
        on=day_sent,
        paid_from=cash_ref,
        by=str(ctx.actor_id),
    )
    _tell(ctx, row, "sent", line_key)
    return theirs


def _cancel(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _open(ctx, record_id)
    _not_with_bank(ctx, row)
    for line in _lines(ctx, row):
        ref = f"pay-back:{row.id}:{line.settlement_id}:cancelled"
        _billing(
            ctx,
            CANCEL,
            CancelPayBack(
                billing_account_id=row.billing_account_id,
                asked_group_id=line.asked_group_id,
                occurred_at=ctx.now,
                source_ref=ref,
            ),
            ref,
        )
    row.cancelled_at, row.cancelled_why = ctx.now, _given(values, "why")[:200]
    ctx.db.flush()


def _withdrawn(
    db: Session, tenant_id: UUID, request_ref: str, settlement_id: UUID
) -> bool:
    """A payment it was asked from bounced. Sent, or with the bank: it is marked
    and stays. Otherwise it stops."""
    # inside billing's command: this module's two tables, written in that save
    with command_guard.told(db, "money_flows", "pay_back_withdrawn"):
        row = db.scalar(
            select(CreditPayBack)
            .where(
                CreditPayBack.tenant_id == tenant_id,
                CreditPayBack.id == UUID(request_ref),
            )
            .with_for_update()
        )
        if row is None or row.cancelled_at is not None:
            return False
        if row.sent_on is None and not _may_be_with_bank(db, tenant_id, row.id):
            row.cancelled_at = func.now()
            row.cancelled_why = "A payment it was asked from was taken back."
            db.flush()
            return False
        for line in db.scalars(
            select(CreditPayBackLine)
            .where(
                CreditPayBackLine.tenant_id == tenant_id,
                CreditPayBackLine.pay_back_id == row.id,
                CreditPayBackLine.settlement_id == settlement_id,
                CreditPayBackLine.bounced_at.is_(None),
            )
            .order_by(CreditPayBackLine.id)
            .with_for_update()
        ):
            line.bounced_at = func.now()
        row.bounced_at = func.now()
        db.flush()
        return True


def _restored(db: Session, tenant_id: UUID, settlement_id: UUID) -> None:
    """No return of this payment stands any more: what was marked as taken
    back is as before."""
    # inside billing's command: this module's two tables, written in that save
    with command_guard.told(db, "money_flows", "pay_back_withdrawn"):
        lines = list(
            db.scalars(
                select(CreditPayBackLine)
                .where(
                    CreditPayBackLine.tenant_id == tenant_id,
                    CreditPayBackLine.settlement_id == settlement_id,
                    CreditPayBackLine.bounced_at.is_not(None),
                )
                .order_by(CreditPayBackLine.id)
            )
        )
        for request_id in sorted({line.pay_back_id for line in lines}):
            # the request before its lines, as a bounce locks them
            row = db.scalar(
                select(CreditPayBack)
                .where(
                    CreditPayBack.tenant_id == tenant_id,
                    CreditPayBack.id == request_id,
                )
                .with_for_update()
            )
            for line in lines:
                if line.pay_back_id == request_id:
                    line.bounced_at = None
            db.flush()
            left = db.scalar(
                select(CreditPayBackLine.id)
                .where(
                    CreditPayBackLine.tenant_id == tenant_id,
                    CreditPayBackLine.pay_back_id == request_id,
                    CreditPayBackLine.bounced_at.is_not(None),
                )
                .limit(1)
            )
            if row is not None and left is None:
                row.bounced_at = None
        db.flush()


def _is_out(db: Session, tenant_id: UUID, request_ref: str) -> bool:
    """Sent or with the bank, so billing never undoes it. Reads only."""
    try:
        asked = UUID(request_ref)
    except ValueError:
        return False  # not a request of this module
    row = db.scalar(
        select(CreditPayBack).where(
            CreditPayBack.tenant_id == tenant_id, CreditPayBack.id == asked
        )
    )
    if row is None or row.cancelled_at is not None:
        return False
    return row.sent_on is not None or _may_be_with_bank(db, tenant_id, row.id)


if _withdrawn not in ON_WITHDRAWN:  # others listen on it too
    ON_WITHDRAWN.append(_withdrawn)
if _restored not in ON_RESTORED:
    ON_RESTORED.append(_restored)
if _is_out not in IS_OUT:
    IS_OUT.append(_is_out)

# ── The account's action ─────────────────────────────────────────────────────

#: Billing's account button, for the application to put in its ``PAY_BACK``.
BUTTON: Final = (
    lambda ctx: bool(_setting_of(ctx.db, ctx.tenant_id, ON)),
    _works,
    _ask,
)

# ── What still stands, and the final bill ────────────────────────────────────


class _ToBePaidBack:
    """For ``customers.still_stands``: asked back and not sent."""

    label = "Credit still to be paid back"
    money = True
    right = READ

    def __init__(self, level: Any) -> None:
        self.level = level

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        found = select(CreditPayBack.id).where(
            CreditPayBack.tenant_id == tenant_id,
            CreditPayBack.customer_id == account_id,
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        rows = db.scalars(
            select(CreditPayBack).where(
                CreditPayBack.tenant_id == tenant_id,
                CreditPayBack.customer_id == account_id,
                CreditPayBack.cancelled_at.is_(None),
                CreditPayBack.sent_on.is_(None) | CreditPayBack.bounced_at.is_not(None),
            )
        )
        found = []
        for row in rows:
            owed = Decimal(0)
            if row.bounced_at is not None and row.sent_on is not None:
                owed = owed_of(db, TenantScope(tenant_id), str(row.id))
                if owed <= 0:  # their own money covered it, or it is our loss
                    continue
            found.append((_stands(row, owed), "credit_pay_back", str(row.id)))
        return found


def _stands(row: CreditPayBack, owed: Decimal) -> str:
    if row.bounced_at is None:
        return f"To be paid back {row.amount:,} {row.currency}"
    if row.sent_on is None:
        return f"Payment bounced: stop {row.amount:,} {row.currency} at the bank"
    return f"Paid out, payment bounced: the customer owes {owed:,} {row.currency}"


CLOSE_PAY_BACK: Final = SettingSpec(
    domain=_DOMAIN,
    key="close_to_be_paid_back",
    value_type=SettingValueType.string,
    default="block",
    label="Credit not yet paid back of a customer being closed",
    description="Not closed while there is any.",
    allowed={"block"},
)


class _FinalBill:
    """For ``billing.final_bill``: what is open around money, by reading only."""

    def lines(self, ctx: ListContext, account_id: UUID) -> list[tuple[str, str]]:
        rows = paid_waiting(ctx.db, ctx.tenant_id, account_id)
        lines = [
            ("Paid, invoice still to be made", f"{code} {held:,.2f}")
            for held, code in rows
        ]
        scope = TenantScope(ctx.tenant_id)
        if _setting_of(ctx.db, ctx.tenant_id, ON):
            free = free_money(ctx.db, scope=scope, account_id=account_id)
            if free > 0:
                code = account_facts(ctx.db, scope=scope, account_id=account_id)[0]
                lines.append(
                    (
                        "Unused money: 'Pay credit back' on this account",
                        f"{code} {free:,.2f}",
                    )
                )
        return lines + [
            (what, f"waits: {why}")
            for what, why, paid in waiting.of_account(ctx.db, ctx.tenant_id, account_id)
            if not paid  # said above, with its amount
        ]

    def bill(self, ctx: ListContext, account_id: UUID) -> None:
        return None

    def still_waiting(self, ctx: ListContext, account_id: UUID) -> list[str]:
        """Asked after every part has billed: what would be missing from the
        closing statement (D-1795)."""
        return [
            f"{what}: {why}"
            for what, why, _ in waiting.of_account(ctx.db, ctx.tenant_id, account_id)
        ]


FINAL_BILL: Final = _FinalBill()

# ── The list ─────────────────────────────────────────────────────────────────

_SHOWN: Final = Use.LIST | Use.PAGE | Use.FILE

existing(
    CreditPayBack,
    kind(
        "credit_pay_back",
        "Credit to pay back",
        plural="Credits to pay back",
        read=READ,
        change=CHANGE,
        lifecycle=none("its dates say how far it is"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="payer_name",
        ends=kept("Money given back."),
        unrecorded=("bank_code", "number_end"),
    ),
    billing_account_id=reference(
        "Billing account",
        why="Billing's account; money-flows holds no key into billing.",
        uses=_SHOWN | Use.FILTER,
    ),
    payer_name=text("Name on record", 255, uses=_SHOWN | Use.SEARCH),
    payer_note=text("Payer", 40, uses=_SHOWN),
    amount=amount_field("Amount", currency="currency", uses=_SHOWN),
    currency=currency_field("Currency", uses=_SHOWN),
    bank_code=text("Bank code", 20, uses=_SHOWN),
    number_end=text("Number ends in", 4, uses=_SHOWN),
    reason=text("Why", 200, uses=_SHOWN),
    asked_at=moment("Asked", uses=_SHOWN | Use.SORT),
    approved_at=moment("Approved", uses=Use.PAGE),
    name_confirmed_why=text("Why another name", 200, uses=Use.LIST | Use.PAGE),
    sent_on=day("Sent", uses=_SHOWN),
    cancelled_at=moment("Cancelled", uses=_SHOWN),
    bounced_at=moment("Payment bounced", uses=_SHOWN),
)

_WHY: Final = ActionField("why", _word("why", "Why"), required=True, max_length=200)


def _do(
    code: str,
    label: str,
    right: str,
    command: Any,
    *,
    ask: tuple[ActionField, ...] = (),
    works_out: Any = None,
) -> Any:
    return action(
        code,
        _word(code, label),
        right,
        command,
        ask=ask,
        works_out=works_out,
        # every one of them: the account before the request, also here, where
        # the request is read and held before the action runs
        first=_account_first,
        refusals=_REFUSALS,
        confirm=_word(f"{code}.confirm", f"{label}?"),
    )


PAY_BACKS: Final = resource(
    CreditPayBack,
    changes=False,
    filter_words=(
        FilterSpec(
            "billing_account_id",
            _word("filter.account", "Billing account"),
            common=False,
            record="billing_account",
        ),
    ),
    actions=(
        _do(
            "record_sent",
            "Record how it was sent",
            PAID,
            _record_sent,
            ask=(
                ActionField(
                    "day_sent", _word("sent_on", "Sent on"), "date", required=True
                ),
                ActionField(
                    "reference",
                    _word("reference", "Bank reference"),
                    required=True,
                    max_length=80,
                ),
                ActionField(
                    "paid_from",
                    _word("paid_from", "Ledger account of the bank that paid"),
                    required=True,
                    max_length=240,
                ),
            ),
        ),
        _do("returned", "The bank returned it", RETURNED, _returned, ask=(_WHY,)),
        _do("cancel", "Cancel the request", CANCEL, _cancel, ask=(_WHY,)),
        _do(
            "set_account",
            "Set the account",
            ASK,
            _set_account,
            ask=(
                ActionField("to_bank", _word("bank", "Bank code"), required=True),
                ActionField(
                    "account_number",
                    _word("number_of", "Account number"),
                    "password",
                    required=True,
                ),
            ),
        ),
        _do("check_name", "Check the name again", ASK, _check_again),
        _do(
            "confirm_name",
            "Accept the other name",
            CONFIRM_NAME,
            _confirm_name,
            ask=(_WHY,),
        ),
        _do("approve", "Approve", APPROVE, _approve, works_out=_approval_shown),
    ),
)

#: What an application with billing accounts adds for paying back.
SETTINGS_FIELDS: Final = tuple(
    SettingsField(
        "money_flows",
        spec.key,
        widget,
        section="pay_back",
        guards=(
            spec
            in (
                TYPIST_MAY_NOT_APPROVE,
                ALWAYS_SECOND,
                MOST_PER_REQUEST,
                MOST_PER_DAY,
                NEEDS_NAME_CHECK,
            )
        )
        or spec.key in _GUARDED,
        checks=_SETTING_CHECKS.get(spec.key),
    )
    for spec, widget in (*SETTINGS, (CLOSE_PAY_BACK, "choice"))
)
CONTRIBUTED: Final = (
    Contribution("billing.final_bill", Partner("money_flows", FINAL_BILL)),
    Contribution(
        "customers.still_stands",
        Partner("money_flows.to_be_paid_back", _ToBePaidBack(CLOSE_PAY_BACK)),
    ),
)

__all__ = [
    "BUTTON",
    "AccountHolders",
    "NameAnswer",
    "NameCheckRefused",
    "NameChecks",
    "PayBackBank",
    "PayBackTaken",
    "PayOut",
    "bind_pay_back",
    "lock_before_the_bank",
    "sent_by_bank",
    "to_pay",
    "waiting_to_pay",
    "CHANGE",
    "READ",
    "CONTRIBUTED",
    "SETTINGS_FIELDS",
    "CLOSE_PAY_BACK",
    "FINAL_BILL",
    "PAY_BACKS",
    "SETTINGS",
    "ask_for_order",
    "offer_settings",
]
