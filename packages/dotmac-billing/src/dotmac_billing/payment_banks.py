"""Which bank account of the company a payment came into (D-608).

The name is the bank account's code, a word: never an id. A payment says it when
it is recorded; a payment that says none, or the wrong one, is named later by
its own command, which books the money from where it stands to the named bank.
Each naming is a row that is never changed: the newest one counts, and taking it
back is a new row the other way round, so the books are undone exactly.

Saying nothing is allowed: the payment then stays on the account set for its
source.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.booking import (
    Entry,
    KeptOrder,
    Line,
    booked_credit_account,
    booked_debit_account,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Locked
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_posting_contracts import CASH, DESTINATION, SOURCE
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from dotmac_billing import models
from dotmac_billing.errors import BillingRuleViolation

#: The bank accounts a payment may be said to have come into: banking says them.
PAID_INTO_POINT: Final = "billing.paid_into"
KIND: Final = "payment_bank"
#: Money a person's own note brought in: only such a payment is named later. A
#: provider's money reaches the bank in its payout.
NAMEABLE: Final = frozenset({"by_hand", "import", "sales", "bank_line"})


@dataclass(frozen=True, slots=True)
class NameBank:
    """``bank_ref``: the bank account's code; "" says no bank, which only takes
    an earlier naming back. ``source_ref``: what named it, to take it back by."""

    billing_account_id: UUID
    settlement_id: UUID
    bank_ref: str
    reason: str
    actor_ref: str
    source_ref: str = ""
    #: Why this is other money than a bank line already booked (D-1017).
    another_payment: str = ""


#: A company's own word for the place; never an application's name in code.
STATEMENTS_WHERE: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("billing"),
    key="bank_statements_where",
    value_type=SettingValueType("string"),
    default="",
    label="Where bank statements are loaded",
    description="Shown when a payment is recorded in an application that keeps "
    "no bank accounts, so staff know where its bank line is matched.",
)
register_specs([STATEMENTS_WHERE])


def statements_elsewhere(db: Session, tenant_id: UUID) -> str | None:
    """Where statements are loaded, in words, where this application keeps no
    bank accounts; None where it keeps them."""
    if _partner() is not None:
        return None
    where = str(resolve(db, STATEMENTS_WHERE, tenant_id=tenant_id) or "").strip()
    return (
        f"Bank statements are loaded in {where}"
        if where
        else "No bank statements are loaded here"
    )


def _partner() -> Any:
    found = active_contributions(PAID_INTO_POINT)
    if not found:
        return None
    partner: Any = found[0]
    return partner.target


def offered(db: Session, tenant_id: UUID) -> Sequence[tuple[str, str, str]]:
    """``(code, label, currency)`` of the bank accounts a person may name; none
    where the application keeps no bank accounts."""
    partner = _partner()
    return () if partner is None else partner.offered(db, tenant_id)


def noted_bank(db: Session, tenant_id: UUID, source_ref: str) -> str:
    """The code of the bank account that holds a standing note of this money (a
    bank line it was matched from), or ""."""
    partner = _partner()
    return "" if partner is None else str(partner.noted(db, tenant_id, source_ref))


#: Said of a bank the reader may not see, so that the page tells that one is named.
PRIVATE_ACCOUNT: Final = "a private account"


def shown(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """D-1020: "Paid into" on a payment's page: the bank its money is booked
    to, by name where the reader may see that account."""
    partner = _partner()
    if partner is None:
        return {}
    said = {}
    for payment_id in ids:
        code = bank_of(db, scope.tenant_id, payment_id)
        if code:
            said[payment_id] = (
                partner.shown(db, scope.tenant_id, code, viewer.holds)
                or PRIVATE_ACCOUNT
            )
    return said


def checked(db: Session, tenant_id: UUID, currency: str, said: str) -> str:
    """``said`` as a bank account a person may name for this currency; "" says
    none."""
    code = said.strip()
    if code and not any(
        code == found and currency == money
        for found, _, money in offered(db, tenant_id)
    ):
        raise BillingRuleViolation(
            "paid_into_unknown", f"there is no bank account {code} for {currency}"
        )
    return code


#: A person's answer where the bank is not known (D-1082).
NOT_KNOWN: Final = "not known"


def said_bank(db: Session, tenant_id: UUID, currency: str, said: str) -> str:
    """`checked`, asked as a payment is typed: where a bank account of this
    currency can be chosen, one is chosen or "not known" is said (D-1082)."""
    code = said.strip()
    if code.lower() == NOT_KNOWN:
        return ""
    if not code and any(currency == money for _, _, money in offered(db, tenant_id)):
        raise BillingRuleViolation(
            "paid_into_not_said",
            f"say which bank account it came into, or '{NOT_KNOWN}'",
        )
    return checked(db, tenant_id, currency, code)


def _latest(db: Session, tenant_id: UUID, settlement_id: UUID) -> Any:
    row = models.PaymentBankNaming
    return db.scalar(
        select(row)
        .where(row.tenant_id == tenant_id, row.settlement_id == settlement_id)
        .order_by(row.number.desc())
        .limit(1)
    )


def bank_of(db: Session, tenant_id: UUID, settlement_id: UUID) -> str:
    """The code of the bank account the payment's money is booked to; "" where
    none is named. A part passed on follows the payment it came from."""
    named = _latest(db, tenant_id, settlement_id)
    if named is not None:
        return str(named.to_ref)
    first = models.SettlementCashDestination
    ref = db.scalar(
        select(first.cash_destination_ref).where(
            first.tenant_id == tenant_id, first.settlement_id == settlement_id
        )
    )
    if ref is not None:
        return str(ref)
    seen = models.ConfirmedSettlement
    parent = db.scalar(
        select(seen.passed_from_settlement_id).where(
            seen.tenant_id == tenant_id, seen.id == settlement_id
        )
    )
    return "" if parent is None else bank_of(db, tenant_id, parent)


def names_bank(db: Session, tenant_id: UUID, code: str) -> bool:
    """Whether any payment's money was ever booked under this bank."""
    first, later = models.SettlementCashDestination, models.PaymentBankNaming
    return any(
        db.scalar(statement.limit(1)) is not None
        for statement in (
            select(first.id).where(
                first.tenant_id == tenant_id, first.cash_destination_ref == code
            ),
            select(later.id).where(later.tenant_id == tenant_id, later.to_ref == code),
        )
    )


def waiting(
    db: Session,
    tenant_id: UUID,
    code: str,
    currency: str,
    amount: Decimal | None,
    first: date,
    last: date,
) -> list[tuple[str, Decimal]]:
    """``(source_ref, amount)`` of the payments booked to this bank that came in
    between the two days, for banking to see which no line is matched with.
    ``code`` "": the payments a person typed that name no bank (D-1082)."""
    seen, start = models.ConfirmedSettlement, models.SettlementCashDestination
    later = models.PaymentBankNaming
    ever = select(start.settlement_id).where(
        start.tenant_id == tenant_id, start.cash_destination_ref == code
    )
    named = select(later.settlement_id).where(
        later.tenant_id == tenant_id, later.to_ref == code
    )
    zone = company_zone(db, tenant_id)
    # one question however many payments there are (D-1019): the bank of the
    # newest naming, else the one said when recorded, and nothing given back
    newest = (
        select(later.to_ref)
        .where(later.tenant_id == tenant_id, later.settlement_id == seen.id)
        .order_by(later.number.desc())
        .limit(1)
        .scalar_subquery()
    )
    said = (
        select(start.cash_destination_ref)
        .where(start.tenant_id == tenant_id, start.settlement_id == seen.id)
        .limit(1)
        .scalar_subquery()
    )
    part, effect = aliased(seen), models.AllocationEffect
    refunded = (
        select(effect.id)
        .join(part, part.id == effect.settlement_id)
        .where(
            effect.tenant_id == tenant_id,
            part.tenant_id == tenant_id,
            (part.id == seen.id) | (part.passed_from_settlement_id == seen.id),
            effect.effect_kind == "refund",
        )
        .exists()
    )
    found = select(seen.id, seen.amount).where(
        seen.tenant_id == tenant_id,
        seen.currency == currency,
        seen.source_system.in_(sorted(NAMEABLE if code else _TYPED)),
        seen.passed_from_settlement_id.is_(None),
        seen.occurred_at >= datetime.combine(first, time.min, zone),
        seen.occurred_at < datetime.combine(last + timedelta(days=1), time.min, zone),
        func.coalesce(newest, said, "") == code,
        ~refunded,
    )
    if code:
        found = found.where(seen.id.in_(ever) | seen.id.in_(named))
    if amount is not None:
        found = found.where(seen.amount == amount)
    return [
        (f"billing.payment:{paid.id}", Decimal(paid.amount))
        for paid in db.execute(found.order_by(seen.id))
    ]


def lock_bank(db: Session, tenant_id: UUID, code: str) -> None:
    """The bank's turn, to the end of the save; nothing where there are none."""
    partner = _partner()
    if partner is not None:
        partner.lock(db, tenant_id, code)


def refuse_booked_from_line(
    db: Session,
    tenant_id: UUID,
    code: str,
    currency: str,
    amount: Decimal,
    at: datetime,
    why_other: str,
) -> None:
    """D-1017: a line of this money was already booked to this bank from the
    line itself; naming the bank on a payment would count it twice. Takes the
    bank's lock whether or not a reason is given, so that a line booked at the
    same moment sees this payment."""
    partner = _partner()
    if partner is None or not code:
        return
    lock_bank(db, tenant_id, code)
    if why_other.strip():
        return
    day = at.astimezone(company_zone(db, tenant_id)).date()
    if partner.booked(db, tenant_id, code, currency, amount, day):
        raise BillingRuleViolation("paid_into_booked", BOOKED_FROM_LINE)


BOOKED_FROM_LINE: Final = (
    "A bank line of this amount near that day was booked to this bank from the "
    "line itself. Take that booking back and match the line with this payment, "
    "or say why this is other money."
)

#: Money a person says came into a bank; a bank line's own match is not asked.
_TYPED: Final = frozenset({"by_hand", "import", "sales"})


def refuse_receipt_booked_from_line(db: Session, tenant_id: UUID, command: Any) -> None:
    """`refuse_booked_from_line`, asked as a payment is recorded."""
    code = getattr(command, "cash_destination_ref", None)
    if not code or command.source_system not in _TYPED:
        return
    seen = models.ConfirmedSettlement
    again = db.scalar(
        select(seen.id).where(
            seen.tenant_id == tenant_id,
            seen.source_system == command.source_system,
            seen.source_settlement_key == command.source_settlement_key,
        )
    )
    if again is not None:
        return  # asked again: the replay rules answer it
    refuse_booked_from_line(
        db,
        tenant_id,
        code,
        command.amount.currency.code,
        command.amount.amount,
        command.occurred_at,
        getattr(command, "other_money", ""),
    )


def refuse_naming_booked_from_line(
    db: Session, tenant_id: UUID, value: NameBank
) -> None:
    """The same, asked as a person says which bank. What a match names itself
    (``source_ref``) is not asked, nor taking a bank away."""
    code = value.bank_ref.strip()
    if not code or value.source_ref:
        return
    paid = db.get(models.ConfirmedSettlement, value.settlement_id)
    if paid is None or paid.tenant_id != tenant_id:
        return  # `name_bank` refuses it
    refuse_booked_from_line(
        db,
        tenant_id,
        code,
        paid.currency,
        Decimal(paid.amount),
        paid.occurred_at,
        value.another_payment,
    )


def naming_by(db: Session, tenant_id: UUID, source_ref: str) -> Sequence[Any]:
    """The namings ``source_ref`` made that are still the payment's newest."""
    row = models.PaymentBankNaming
    found = db.scalars(
        select(row)
        .where(row.tenant_id == tenant_id, row.source_ref == source_ref)
        .order_by(row.settlement_id)
    )
    return [
        made
        for made in found
        if made.id == _latest(db, tenant_id, made.settlement_id).id
    ]


def given_back(db: Session, tenant_id: UUID, settlement_id: UUID) -> bool:
    """Whether money of this payment, or of a part passed on from it, was ever
    given back: that went out of the bank named then."""
    seen, effect = models.ConfirmedSettlement, models.AllocationEffect
    family = select(seen.id).where(
        seen.tenant_id == tenant_id,
        (seen.id == settlement_id) | (seen.passed_from_settlement_id == settlement_id),
    )
    return (
        db.scalar(
            select(effect.id)
            .where(
                effect.tenant_id == tenant_id,
                effect.settlement_id.in_(family),
                effect.effect_kind == "refund",
            )
            .limit(1)
        )
        is not None
    )


def _receipt_orders(db: Session, tenant_id: UUID, paid: Any) -> tuple[list[UUID], ...]:
    """(the receipt's posting groups, the ids their consequences are kept
    under)."""
    group, kept = models.PostingGroup, models.PostingConsequence
    groups = list(
        db.scalars(
            select(group.id).where(
                group.tenant_id == tenant_id,
                group.billing_account_id == paid.billing_account_id,
                group.source_ref == f"settlement:{paid.id}",
            )
        )
    )
    under = db.scalars(
        select(kept.id).where(
            kept.tenant_id == tenant_id, kept.posting_group_id.in_(groups)
        )
    )
    return groups, list(under)


def _opening_only(db: Session, tenant_id: UUID, paid: Any) -> bool:
    """The receipt is in these books through their opening balance alone: the
    bank's opening figure holds it, so naming it books nothing (D-976)."""
    groups, under = _receipt_orders(db, tenant_id, paid)
    mark = BookingOrderSent
    parts = set(
        db.scalars(
            select(mark.part).where(
                mark.tenant_id == tenant_id,
                mark.owner == "billing",
                mark.order_id.in_([*groups, *under]),
                mark.part.in_(("here", "open")),
            )
        )
    )
    return parts == {"open"}


def _stands_on(db: Session, tenant_id: UUID, paid: Any, last: Any) -> str:
    """The account of these books the money stands on: where the newest naming
    put it, else where the receipt did. "" where no entry here says."""
    amount = Decimal(paid.amount)
    if last is not None:
        documents = [(KIND, last.id)]
    else:
        documents = [
            ("posting", group) for group in _receipt_orders(db, tenant_id, paid)[0]
        ]
    for kind, document_id in documents:
        found = booked_debit_account(
            db, tenant_id, "billing", kind, document_id, amount
        )
        if found:
            return found
    return ""


def _taken_back(db: Session, tenant_id: UUID, last: Any, amount: Decimal) -> list[Any]:
    """The newest naming the other way round, on the very accounts its entry was
    booked on: a rule changed since does not move the money elsewhere (D-1018).
    Where no entry of it stands here yet, as it was asked."""
    sides = [
        find(db, tenant_id, "billing", KIND, last.id, amount)
        for find in (booked_debit_account, booked_credit_account)
    ]
    lines = []
    for account, role, debit, credit, keys in last.lines:
        booked = sides[0] if Decimal(debit) else sides[1]
        if booked:
            account, role = booked, ""
        lines.append([account, role, credit, debit, keys])
    return lines


def changes_a_bank(db: Session, tenant_id: UUID, value: NameBank) -> bool:
    """The money is booked to a bank already. Taking back the naming a match
    made (to none again) is not a change of bank: it goes with the match."""
    if not bank_of(db, tenant_id, value.settlement_id):
        return False
    last = _latest(db, tenant_id, value.settlement_id)
    return not (
        last is not None
        and last.source_ref
        and not last.from_ref
        and not value.bank_ref.strip()
    )


def name_bank(
    db: Session, scope: TenantScope, value: NameBank
) -> models.PaymentBankNaming:
    """The caller's command holds the account's lock, so two at once are one
    after the other and the second sees the first."""
    tenant_id = scope.tenant_id
    paid = db.get(models.ConfirmedSettlement, value.settlement_id)
    if (
        paid is None
        or paid.tenant_id != tenant_id
        or paid.billing_account_id != value.billing_account_id
    ):
        raise BillingRuleViolation("not_found", "there is no such payment")
    now_at = bank_of(db, tenant_id, paid.id)
    to = value.bank_ref.strip()
    source = str(paid.source_system)
    if paid.passed_from_settlement_id is not None:
        raise BillingRuleViolation(
            "paid_into_passed", "name the bank on the payment it was passed from"
        )
    if source not in NAMEABLE:
        raise BillingRuleViolation(
            "paid_into_not_by_hand", "this money did not come into a bank by itself"
        )
    if to == now_at:
        raise BillingRuleViolation("paid_into_same", "it names that bank already")
    if given_back(db, tenant_id, paid.id):
        raise BillingRuleViolation(
            "paid_into_given_back", "money of this payment was given back"
        )
    noted = noted_bank(db, tenant_id, f"billing.payment:{paid.id}")
    if noted and to != noted:
        # the books would name one bank and the matched statement another
        raise BillingRuleViolation(
            "paid_into_matched",
            "it is matched with a bank line: undo that match first",
        )
    last = _latest(db, tenant_id, paid.id)
    if to and (last is None or to != last.from_ref):
        partner = _partner()
        if partner is None or not partner.known(db, tenant_id, paid.currency, to):
            raise BillingRuleViolation(
                "paid_into_unknown",
                f"there is no bank account {to} for {paid.currency}",
            )

    amount = str(Decimal(paid.amount))

    def keys(code: str) -> list[list[str]]:
        return [[DESTINATION, code]] if code else [[SOURCE, source]]

    # [account or "", role or "", debit, credit, keys]
    lines: list[Any]
    if last is not None and to == last.from_ref:
        lines = _taken_back(db, tenant_id, last, Decimal(amount))
    elif _opening_only(db, tenant_id, paid):
        lines = []
    else:
        stands = _stands_on(db, tenant_id, paid, last)
        lines = [
            ["", CASH, amount, "0", keys(to)],
            [stands, "", "0", amount, []]
            if stands
            else ["", CASH, "0", amount, keys(now_at)],
        ]
    made = models.PaymentBankNaming(
        id=uuid4(),
        tenant_id=tenant_id,
        billing_account_id=paid.billing_account_id,
        settlement_id=paid.id,
        number=1 if last is None else last.number + 1,
        from_ref=now_at,
        to_ref=to,
        currency=paid.currency,
        # the payment's own day, so that a foreign one takes the same rate both
        # ways; a closed month takes it on the first open day
        booked_on=paid.occurred_at.astimezone(company_zone(db, tenant_id)).date(),
        lines=lines,
        reason=value.reason.strip()[:400],
        named_by=value.actor_ref[:255],
        source_ref=value.source_ref,
    )
    db.add(made)
    db.flush()
    return made


def entry_of(row: models.PaymentBankNaming) -> Entry | None:
    """None where the naming moves nothing in the books."""
    if not row.lines:
        return None
    return Entry(
        day=row.booked_on,
        currency=row.currency,
        lines=tuple(
            Line(
                **({"account_id": UUID(account)} if account else {"role": role}),
                debit=Decimal(debit),
                credit=Decimal(credit),
                keys=tuple((name, said) for name, said in keys),
            )
            for account, role, debit, credit, keys in row.lines
        ),
        may_post_later=True,
    )


def book_entry(locked: Locked, value: Any, record: Any) -> Entry | None:
    return entry_of(record)


def _said(row: models.PaymentBankNaming) -> dict[str, Any]:
    def number(text: str) -> str:
        return format(Decimal(text).normalize(), "f")

    return {
        "day": row.booked_on.isoformat(),
        "currency": row.currency,
        "rate": None,
        "lines": sorted(
            [
                account or f"role:{role}",
                number(debit),
                number(credit),
                [],
                sorted(keys),
            ]
            for account, role, debit, credit, keys in row.lines
        ),
    }


def kept(db: Session, tenant_id: UUID, sent: Any) -> Sequence[KeptOrder]:
    """Namings of an application without books that no total holds yet."""
    mark, row = BookingOrderSent, models.PaymentBankNaming
    marked = set(
        db.scalars(
            select(mark.order_id).where(
                mark.tenant_id == tenant_id,
                mark.owner == "billing",
                mark.part.in_(("here", "book")),
            )
        )
    )
    return [
        KeptOrder(
            "billing",
            made.id,
            KIND,
            made.id,
            _said(made),
            may_post_later=True,
            entered_at=made.created_at,
        )
        for made in db.scalars(
            select(row).where(row.tenant_id == tenant_id).order_by(row.id)
        )
        if made.id not in marked and made.lines
    ]


__all__ = [
    "KIND",
    "NAMEABLE",
    "PAID_INTO_POINT",
    "NOT_KNOWN",
    "NameBank",
    "bank_of",
    "book_entry",
    "checked",
    "given_back",
    "kept",
    "lock_bank",
    "name_bank",
    "names_bank",
    "naming_by",
    "noted_bank",
    "offered",
    "said_bank",
]
