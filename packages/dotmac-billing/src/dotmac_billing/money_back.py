"""Credit an invoice, paid or not, and give money back.

Both work their own figures out and are all or nothing, in the caller's save:

* a credit note on an invoice takes off what is open first and frees only what
  was really paid for the rest, newest payment first;
* a refund takes unused money first, then what the payment still pays, newest
  invoice first unless the person divides it;
* a prepaid customer never has a debt: every amount that leaves an invoice is
  credited on it in the same save.

A credit note copies the invoice: profile, series, rates, rate of exchange. Its
amounts are worked out, never typed: VAT on the total returned so far, half up,
less the VAT already returned, shared over the invoice's rates.

A refund of a prepaid invoice with a service period writes, in the same save,
one `paid_time_changes` row: until when it is still paid and what of the used
time is now unpaid. Money-flows reads it and asks for the used days.

Withheld tax: a claim still waiting for its certificate ends with a credit note
for the whole invoice. A certified one is never undone here: the tax is in
question and a person decides.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    missing_parts,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.money import Money
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session, aliased

from dotmac_billing import (
    credit_waits,
    earmarks,
    holds,
    models,
    passing,
    pay_back,
    posting_vat,
    provider_losses,
    tax_back,
)
from dotmac_billing.account_terms import customer_of_account
from dotmac_billing.bounce_rows import bounce_stands
from dotmac_billing.commands import (
    DeallocationCommand,
    GrantNonCashCredit,
    IssueCreditNote,
    NumberingProvider,
    ReduceNonCashCreditGrant,
    RefundCommand,
    ReverseNonCashCreditApplication,
    ReversePostingGroupCommand,
    ReverseWithholdingDischarge,
)
from dotmac_billing.earmark_authority import (
    CorrectSettlementEarmarkV1,
    EarmarkCorrectionVerificationRequestV1,
    EarmarkCorrectionVerificationV1,
    EarmarkCorrectionVerifier,
)
from dotmac_billing.earmarks import (
    allocation_remaining,
    claim_on,
    correct_settlement_earmark,
    held_of_claim,
    targets_of_claim,
)
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.posting_store import PayBackLine, ProjectionHint
from dotmac_billing.service import (
    _applied_now,
    _document_financial_snapshots,
    _document_non_cash_applied,
    _document_outstanding,
    _document_withheld,
    _idempotent,
    _is_prepaid,
    _models,
    _money,
    _one,
    _post_group,
    _require_same_money,
    _settlement_used,
    _verified_non_cash_sum,
    _where_scope,
    deallocate_settlement,
    get_non_cash_credit_grant,
    grant_non_cash_credit,
    issue_credit_note,
    period_lines,
    reduce_non_cash_credit_grant,
    refund_settlement,
    reverse_non_cash_credit_application,
    reverse_posting_group,
    reverse_withholding_discharge,
    void_document,
)
from dotmac_billing.write_off import WRITE_OFF


@dataclass(frozen=True, slots=True)
class CreditAmounts:
    """What a credit note on one invoice comes to."""

    invoice_id: UUID
    pre_tax: Money
    tax: Money
    total: Money


_BILLING = SettingDomain("billing")


def _setting(
    key: str,
    default: Any,
    label: str,
    allowed: set[str] | None = None,
    description: str | None = None,
) -> SettingSpec[Any]:
    kind = "boolean" if isinstance(default, bool) else "string"
    return SettingSpec(
        domain=_BILLING,
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        allowed=allowed,
        description=description,
    )


CHARGE_USED_DAYS = _setting(
    "charge_used_days_on_refund",
    True,
    "Charge used days when prepaid money is given back",
)
GOODWILL_KEEPS_DAYS = _setting(
    "goodwill_keeps_its_days",
    True,
    "Goodwill keeps its share of the days when money is taken back",
)
PAID_FIRST = _setting(
    "prepaid_paid_first",
    "oldest",
    "What waiting money pays first",
    {"oldest", "renewal", "used_days"},
    "With used days first, running services may then wait for their money.",
)
DEPOSIT_BOOKING = _setting(
    "deposit_booking",
    "received_in_advance",
    "How a deposit for an order is booked",
    {"received_in_advance"},
)
# Only the start value exists until the accountant says when VAT may be
# reclaimed.
WRITE_OFF_VAT = _setting(
    "write_off_vat",
    "stays",
    "VAT on a write-off",
    {"stays"},
)
register_specs([WRITE_OFF_VAT])
BOUNCE_WATCH_MONTHS = SettingSpec(
    domain=_BILLING,
    key="months_of_care_after_bounce",
    value_type=SettingValueType("integer"),
    default=6,
    min_value=0,
    max_value=60,
    label="Months after a payment that never came in: typed payments need a reason",
)
TELL_PAYS_LATER = _setting(
    "tell_payment_bounced",
    True,
    "Tell the customer and the accounts staff when a payment after use bounces",
)
CANCEL_TOGETHER = _setting(
    "invoices_cancelled_together",
    True,
    "Several invoices may be cancelled with one press (how many: list settings)",
)
register_specs(
    [
        CANCEL_TOGETHER,
        CHARGE_USED_DAYS,
        GOODWILL_KEEPS_DAYS,
        PAID_FIRST,
        DEPOSIT_BOOKING,
        BOUNCE_WATCH_MONTHS,
        TELL_PAYS_LATER,
    ]
)


def _chosen(db: Session, scope: Scope, spec: SettingSpec[Any]) -> Any:
    if isinstance(scope, TenantScope):
        return resolve(db, spec, tenant_id=scope.tenant_id)
    return spec.default


def chosen_write_off_vat(db: Session, *, scope: Scope) -> str:
    return str(_chosen(db, scope, WRITE_OFF_VAT))


def what_is_paid_first(db: Session, *, scope: Scope) -> str:
    """Of several charges waiting on one account: "oldest", "renewal" or
    "used_days"."""
    return str(_chosen(db, scope, PAID_FIRST))


#: Its target may also have ``began(db, tenant_id, key) -> datetime | None``.
#: A ``Partner`` whose target has ``in_use_from(db, tenant_id, key) ->
#: (said, day)``: whether the owner of a charge says from which day it was in
#: use; a day of None is never.
IN_USE_FROM_POINT: Final = "billing.service_in_use_from"


def paid_time(
    *,
    total: Decimal,
    still_paid: Decimal,
    starts_at: datetime,
    ends_at: datetime,
    at: datetime,
    zone: str,
    minor_units: int,
    in_use_from: date | None = None,
) -> tuple[datetime, Decimal]:
    """Until when a period is still paid, and the used value nothing pays.

    The time paid for is the share of the period that is still paid; used time
    is counted in whole calendar days of ``zone``.
    """
    local = ZoneInfo(zone)

    def day(instant: datetime) -> int:
        return instant.astimezone(local).date().toordinal()

    days = day(ends_at) - day(starts_at)
    if days <= 0 or total <= 0:
        raise BillingRuleViolation("period_invalid", "the period has no days")
    # a service that started after its period did has used fewer days
    began = day(starts_at)
    if in_use_from is not None:
        began = max(began, in_use_from.toordinal())
    used = min(max(day(at) - began, 0), days)
    used_value = (total * used / days).quantize(
        _quantum(minor_units), rounding=ROUND_HALF_UP
    )
    seconds = int(Decimal(days * 86400) * still_paid / total)
    return starts_at + timedelta(seconds=seconds), max(
        used_value - still_paid, Decimal(0)
    )


#: Never in use: no day of any period is used.
NEVER_IN_USE: Final = date.max


def began(db: Session, tenant_id: UUID, charge: Any) -> datetime | None:
    """When what an obligation charges began, as its owner says it; None: the
    owner says nothing, or nobody here knows more than the obligation."""
    if charge.source_system == "billing":
        return None
    try:
        entries = active_contributions(IN_USE_FROM_POINT)
    except ContributionError:  # nothing is composed
        return None
    key = (
        charge.source_system,
        charge.source_kind,
        charge.source_fact_id,
        charge.source_fact_version,
    )
    for entry in entries:
        asks = getattr(cast(Any, entry).target, "began", None)
        if asks is not None and (at := asks(db, tenant_id, key)) is not None:
            return cast(datetime, at)
    return None


def _in_use_from(db: Session, tenant_id: UUID, charge: Any) -> date | None:
    """The owner's answer for one charge; None where it gives none. Refused
    while whoever would answer is switched off: the refund would count days
    before the service was in use."""
    if charge.source_system == "billing":  # typed here: nobody else knows more
        return None
    if missing_parts(IN_USE_FROM_POINT):
        raise BillingRuleViolation(
            "source_switched_off",
            "who knows when the service came into use is switched off",
        )
    try:
        entries = active_contributions(IN_USE_FROM_POINT)
    except ContributionError:  # nothing is composed
        return None
    key = (
        charge.source_system,
        charge.source_kind,
        charge.source_fact_id,
        charge.source_fact_version,
    )
    for entry in entries:
        said, day = cast(Any, entry).target.in_use_from(db, tenant_id, key)
        if said:
            return NEVER_IN_USE if day is None else cast(date, day)
    return None


def _period_charges(db: Session, scope: Any, invoice: Any) -> list[Any]:
    """The charges of an invoice's lines that have a service period."""
    plane = _models(scope)
    lines = select(plane.line).where(plane.line.document_id == invoice.id)
    found: list[Any] = []
    for line in db.execute(_where_scope(lines, scope, plane.line)).scalars():
        if line.obligation_id is None:
            continue
        charge = _one(
            db, scope=scope, model=plane.obligation, row_id=line.obligation_id
        )
        if charge.period_start is None or charge.period_end is None:
            continue
        found.append(charge)
    return found


def _started(
    db: Session, scope: Any, invoice: Any
) -> dict[tuple[datetime, datetime], date]:
    """Per period, the day its used days count from where an owner says one: the
    earliest of its charges. A charge without an answer keeps the period's start."""
    found: dict[tuple[datetime, datetime], date] = {}
    for charge in _period_charges(db, scope, invoice):
        key = (charge.period_start, charge.period_end)
        day = _in_use_from(db, scope.tenant_id, charge) or date.min
        found[key] = min(found.get(key, day), day)
    return found


def _must_wait(db: Session, scope: Any, invoice: Any) -> bool:
    """Whether the paid time of this invoice needs an answer nobody can give
    now. A bounce is recorded all the same; the paid time waits."""
    return (
        isinstance(scope, TenantScope)
        and bool(missing_parts(IN_USE_FROM_POINT))
        and any(
            charge.source_system != "billing"
            for charge in _period_charges(db, scope, invoice)
        )
    )


def record_waiting_paid_time(
    db: Session, tenant_id: UUID, wait_id: UUID, at: datetime
) -> bool:
    """Write the paid time a bounce left waiting, once. False where it is not
    there to do any more."""
    scope = TenantScope(tenant_id)
    plane = _models(scope)
    wait = db.get(models.PaidTimeWait, wait_id)
    if wait is None or wait.tenant_id != tenant_id:
        return False
    _one(
        db, scope=scope, model=plane.account, row_id=wait.billing_account_id, lock=True
    )
    invoice = _one(
        db, scope=scope, model=plane.document, row_id=wait.document_id, lock=True
    )
    db.refresh(wait)  # another run may have ended it
    if wait.ended_at is not None:
        return False
    _record_paid_time(
        db,
        scope,
        invoice,
        at=wait.recorded_at,
        never_came_in=True,
        source_ref=wait.source_ref,
    )
    wait.ended_at = at
    db.flush()
    return True


def _periods(
    db: Session, scope: Scope, invoice: Any, named: Mapping[UUID, Any]
) -> dict[tuple[datetime, datetime], Decimal]:
    """The service periods on an invoice and what each was charged, less what
    was credited to its lines by name."""
    plane = _models(scope)
    lines = select(plane.line).where(plane.line.document_id == invoice.id)
    found: dict[tuple[datetime, datetime], Decimal] = {}
    never: dict[tuple[datetime, datetime], Decimal] = {}
    for line in db.execute(_where_scope(lines, scope, plane.line)).scalars():
        if line.obligation_id is None:
            continue
        charge = _one(
            db, scope=scope, model=plane.obligation, row_id=line.obligation_id
        )
        if charge.period_start is None or charge.period_end is None:
            continue
        key = (charge.period_start, charge.period_end)
        off = named.get(line.id, (Decimal(0), Decimal(0)))[0]
        # a line that is never "used" (a one-time price) beside a service's line
        # of the same period must not be counted as used days of it
        into = found
        if isinstance(scope, TenantScope) and (
            _in_use_from(db, scope.tenant_id, charge) == NEVER_IN_USE
        ):
            into = never
        into[key] = into.get(key, Decimal(0)) + charge.total_amount - off
    for key, left in never.items():
        found.setdefault(key, left)
    return {key: left for key, left in found.items() if left > 0}


def _next_began(
    db: Session, tenant_id: UUID, invoice: Any, starts_at: datetime, at: datetime
) -> datetime:
    """``at``, or the earlier day on which a later period of the same line was
    begun and invoiced. A plan change has the line but a fact of its own, and is
    no next period."""
    line, charge = models.DocumentLine, models.RatedObligation
    mine = (
        select(charge.contract_line_ref, charge.source_fact_id)
        .join(line, line.obligation_id == charge.id)
        .where(
            charge.tenant_id == tenant_id,
            line.tenant_id == tenant_id,
            line.document_id == invoice.id,
            charge.period_start == starts_at,
        )
    )
    voided = select(models.DocumentEvent.document_id).where(
        models.DocumentEvent.tenant_id == tenant_id,
        models.DocumentEvent.event_kind == "voided",
    )
    later = db.scalar(
        select(func.min(charge.period_start))
        .join(line, line.obligation_id == charge.id)
        .where(
            charge.tenant_id == tenant_id,
            line.tenant_id == tenant_id,
            charge.billing_account_id == invoice.billing_account_id,
            tuple_(charge.contract_line_ref, charge.source_fact_id).in_(mine),
            charge.period_start > starts_at,
            charge.period_start < at,
            line.document_id.not_in(voided),
        )
    )
    return at if later is None else later


def _record_paid_time(
    db: Session,
    scope: Scope,
    invoice: Any,
    *,
    at: datetime,
    never_came_in: bool,
    source_ref: str,
) -> None:
    named = credited_lines(db, scope, invoice.id)
    periods = _periods(db, scope, invoice, named)
    if not periods:
        return
    if not isinstance(scope, TenantScope):
        raise BillingRuleViolation(
            "paid_time_tenant_only", "a paid period is shortened for a company only"
        )
    # Nothing is open on a prepaid invoice, so what no credit note took is paid.
    still = invoice.grand_total - _credited(db, scope, invoice.id)[0]
    still -= credit_waits.waiting_amount(db, scope.tenant_id, invoice.id)
    if not _chosen(db, scope, GOODWILL_KEEPS_DAYS):
        still -= _document_non_cash_applied(db, scope=scope, document_id=invoice.id)
    base = invoice.grand_total - sum((t for t, _ in named.values()), Decimal(0))
    charge_used = never_came_in or _chosen(db, scope, CHARGE_USED_DAYS)
    began = _started(db, scope, invoice)
    for (starts_at, ends_at), total in periods.items():
        # days of a later period of the same line are that period's, and what an
        # earlier change of this one asked is not asked again
        counted_to = _next_began(db, scope.tenant_id, invoice, starts_at, at)
        asked = db.scalar(
            select(func.coalesce(func.sum(models.PaidTimeChange.used_unpaid), 0)).where(
                models.PaidTimeChange.tenant_id == scope.tenant_id,
                models.PaidTimeChange.document_id == invoice.id,
                models.PaidTimeChange.period_start == starts_at,
                models.PaidTimeChange.period_end == ends_at,
            )
        )
        paid_until, unpaid = paid_time(
            total=total,
            still_paid=max(still * total / base, Decimal(0)),
            starts_at=starts_at,
            ends_at=ends_at,
            at=counted_to,
            zone=invoice.timezone,
            minor_units=invoice.minor_units,
            in_use_from=began.get((starts_at, ends_at)),
        )
        unpaid = max(unpaid - Decimal(asked or 0), Decimal(0))
        db.add(
            models.PaidTimeChange(
                tenant_id=scope.tenant_id,
                billing_account_id=invoice.billing_account_id,
                document_id=invoice.id,
                source_ref=source_ref,
                period_start=starts_at,
                period_end=ends_at,
                paid_until=paid_until,
                used_unpaid=unpaid if charge_used else Decimal(0),
                currency=invoice.currency,
                minor_units=invoice.minor_units,
                recorded_at=at,
            )
        )
    db.flush()


def _quantum(minor_units: int) -> Decimal:
    return Decimal(1).scaleb(-minor_units)


def _credited(db: Session, scope: Scope, invoice_id: UUID) -> tuple[Decimal, Decimal]:
    """Total and VAT of the credit notes that stand against an invoice."""
    plane = _models(scope)
    statement = select(plane.document).where(
        plane.document.credits_document_id == invoice_id,
        plane.document.document_kind == "credit_note",
        plane.document.issued_at.is_not(None),
    )
    total = tax = Decimal(0)
    for note in db.execute(_where_scope(statement, scope, plane.document)).scalars():
        void = select(plane.event.id).where(
            plane.event.document_id == note.id, plane.event.event_kind == "voided"
        )
        if db.execute(_where_scope(void, scope, plane.event)).first() is None:
            total += Decimal(note.grand_total)
            tax += Decimal(note.tax_total)
    return total, tax


def credited_total(db: Session, *, scope: Scope, document_id: UUID) -> Decimal:
    """What the standing credit notes against an invoice take off it, VAT in."""
    return _credited(db, scope, document_id)[0]


def used_value(
    db: Session, *, scope: Scope, document_id: UUID, at: datetime
) -> Decimal:
    """What of an invoice's service periods is used by ``at``, VAT in, counted in
    days as a credit note counts them. 0 where nothing on it has a period."""
    plane = _models(scope)
    invoice = _one(db, scope=scope, model=plane.document, row_id=document_id)
    periods = _periods(db, scope, invoice, {})
    if not periods or not isinstance(scope, TenantScope):
        return Decimal(0)
    began = _started(db, scope, invoice)
    used = Decimal(0)
    for (starts_at, ends_at), total in periods.items():
        used += paid_time(
            total=total,
            still_paid=Decimal(0),
            starts_at=starts_at,
            ends_at=ends_at,
            at=_next_began(db, scope.tenant_id, invoice, starts_at, at),
            zone=invoice.timezone,
            minor_units=invoice.minor_units,
            in_use_from=began.get((starts_at, ends_at)),
        )[1]
    return used


def credited_lines(db: Session, scope: Scope, invoice_id: UUID) -> dict[UUID, Any]:
    """Line of an invoice -> (total, VAT) the standing credit notes that name it
    take off."""
    plane = _models(scope)
    note, line = plane.document, plane.line
    void = select(plane.event.document_id).where(plane.event.event_kind == "voided")
    statement = (
        select(line.credits_line_id, line.total_amount, line.tax_amount)
        .join(note, note.id == line.document_id)
        .where(
            note.credits_document_id == invoice_id,
            note.document_kind == "credit_note",
            note.issued_at.is_not(None),
            note.id.not_in(void),
            line.credits_line_id.is_not(None),
        )
    )
    found: dict[UUID, tuple[Decimal, Decimal]] = {}
    for line_id, total, tax in db.execute(_where_scope(statement, scope, note)):
        so_far = found.get(line_id, (Decimal(0), Decimal(0)))
        found[line_id] = (so_far[0] + total, so_far[1] + tax)
    return found


#: What each line of an invoice still carries: (with VAT, VAT).
Carried = dict[Any, tuple[Decimal, Decimal]]


def _shares(
    left: Carried, total: Decimal, first: set[Any], places: int
) -> tuple[dict[Any, Decimal], dict[Any, Decimal]]:
    """(part of ``total``, its exact VAT) per line: the named line first, never
    more than a line still carries, the rest over the others."""
    parts = tax_back._spread(
        total, {key: held for key, (held, _) in left.items()}, first, places
    )
    vat = {
        key: left[key][1] * part / left[key][0]
        for key, part in parts.items()
        if part and left[key][0]
    }
    return parts, vat


def tax_of(left: Carried, total: Decimal, first: set[Any], places: int) -> Decimal:
    _, vat = _shares(left, total, first, places)
    return sum(vat.values(), Decimal(0)).quantize(
        Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP
    )


def carried_after(
    lines: Carried,
    happened: list[tuple[str, bool, Decimal, Decimal, set[Any]]],
    places: int,
) -> Carried:
    """``lines`` after ``happened``, in its order: (credit note, taken back by a
    void, its total, its VAT, the named line). A void gives back what its note
    took."""
    left = dict(lines)
    taken: dict[str, Carried] = {}
    unit = Decimal(1).scaleb(-places)
    for note, voided, total, tax, first in happened:
        if voided:
            for key, (held, vat) in taken.pop(note, {}).items():
                left[key] = (left[key][0] + held, left[key][1] + vat)
            continue
        parts, exact = _shares(left, total, first, places)
        whole = sum(exact.values(), Decimal(0))
        taken[note] = {}
        rest = tax
        for key, part in parts.items():
            share = Decimal(0)
            if whole > 0 and key in exact:
                share = (tax * exact[key] / whole).quantize(unit, ROUND_HALF_UP)
                share = max(Decimal(0), min(share, left[key][1], rest))
                rest -= share
            taken[note][key] = (part, share)
        for key, (part, share) in taken[note].items():
            more = max(Decimal(0), min(rest, left[key][1] - share)) if part else 0
            rest -= more
            taken[note][key] = (part, share + more)
            left[key] = (left[key][0] - part, left[key][1] - share - more)
    return left


def by_treatment(
    of_line: dict[Any, Decimal], rows: dict[Any, list[tuple[str, Decimal]]]
) -> dict[str, Decimal]:
    """``of_line`` (an amount per line) per treatment, each line's by its own
    tax rows: (treatment, weight)."""
    found: dict[str, Decimal] = {}
    for line_id, amount in of_line.items():
        whole = sum((weight for _, weight in rows.get(line_id, ())), Decimal(0))
        if not whole:
            continue
        for code, weight in rows[line_id]:
            found[code] = found.get(code, Decimal(0)) + amount * weight / whole
    return found


def _later_split(
    db: Session, scope: Scope, invoice: Any, total: Decimal, line: Any
) -> tuple[dict[str, Decimal], dict[str, Decimal]] | None:
    """(VAT, basis) per treatment of the next credit of ``total``, the first one
    included, from the lines it takes from; None where the invoice's own
    proportions say it.
    """
    # a first credit too: untaxed lines are no rate's taxable amount
    left = _carried(db, scope, invoice)
    if left is None:
        return None
    parts, vat = _shares(
        left, total, set() if line is None else {line.id}, invoice.minor_units
    )
    plane = _models(scope)

    def rows(model: Any, *where: Any) -> list[Any]:
        statement = select(model).where(*where)
        return list(db.execute(_where_scope(statement, scope, model)).scalars())

    taxed: dict[Any, list[tuple[str, Decimal]]] = {}
    based: dict[Any, list[tuple[str, Decimal]]] = {}
    for row in rows(plane.line, plane.line.document_id == invoice.id):
        obligation = row.obligation_id or invoice.obligation_id
        if obligation is None:
            continue
        for tax in rows(plane.tax, plane.tax.obligation_id == obligation):
            taxed.setdefault(row.id, []).append((tax.treatment_code, tax.tax_amount))
            based.setdefault(row.id, []).append((tax.treatment_code, tax.taxable_basis))
    of_vat = by_treatment(vat, taxed)
    # no VAT in what is taken still says which rate's basis it is: none of the
    # taxed ones, where the part comes from untaxed lines
    if not taxed or (not of_vat and any(vat.values())):
        return None
    net = {key: part - vat.get(key, Decimal(0)) for key, part in parts.items()}
    return of_vat, _basis_by_treatment(net, based)


def _basis_by_treatment(
    of_line: dict[Any, Decimal], rows: dict[Any, list[tuple[str, Decimal]]]
) -> dict[str, Decimal]:
    """Each rate's taxable amount of ``of_line`` (without VAT, per line): a line
    under two taxes is the whole basis of each, not half of it."""
    found: dict[str, Decimal] = {}
    for line_id, amount in of_line.items():
        for code in {code for code, weight in rows.get(line_id, ()) if weight}:
            found[code] = found.get(code, Decimal(0)) + amount
    return found


def _carried(db: Session, scope: Scope, invoice: Any) -> Carried | None:
    """What each line still carries; None where every line carries VAT in the
    same proportion, so that the invoice's own proportion says it."""
    lines = _lines_of(db, scope, invoice.id)
    unit = Decimal(1).scaleb(-invoice.minor_units)
    if all(
        abs(row.tax_amount - invoice.tax_total * row.total_amount / invoice.grand_total)
        <= unit
        for row in lines
    ):
        return None
    return _carried_now(db, scope, invoice, lines)


def line_still_carries(
    db: Session, *, scope: Scope, invoice_id: UUID, line_id: UUID
) -> Decimal:
    """Of one line of an invoice, with VAT, what standing credit notes have not
    taken off: those that name it, and its share of those that name no line."""
    plane = _models(scope)
    invoice = _one(db, scope=scope, model=plane.document, row_id=invoice_id)
    left = _carried_now(db, scope, invoice, _lines_of(db, scope, invoice_id))
    return left[line_id][0]


def _lines_of(db: Session, scope: Scope, document_id: UUID) -> list[Any]:
    line = _models(scope).line
    statement = select(line).where(line.document_id == document_id)
    found = db.execute(_where_scope(statement, scope, line)).scalars()
    return sorted(found, key=lambda row: row.line_number)


def _carried_now(db: Session, scope: Scope, invoice: Any, lines: list[Any]) -> Carried:
    plane = _models(scope)
    line, note, event = plane.line, plane.document, plane.event

    def rows(model: Any, *where: Any) -> list[Any]:
        statement = select(model).where(*where)
        return list(db.execute(_where_scope(statement, scope, model)).scalars())

    notes = {
        str(row.id): row
        for row in rows(
            note,
            note.credits_document_id == invoice.id,
            note.document_kind == "credit_note",
            note.issued_at.is_not(None),
        )
    }
    events = [(row.created_at, False, key) for key, row in notes.items()]
    events += [
        (row.created_at, True, str(row.document_id))
        for row in rows(
            event,
            event.event_kind == "voided",
            event.document_id.in_([row.id for row in notes.values()]),
        )
    ]
    happened = []
    for _, voided, key in sorted(events):
        named = {
            row.credits_line_id
            for row in rows(line, line.document_id == notes[key].id)
            if row.credits_line_id is not None
        }
        happened.append(
            (key, voided, notes[key].grand_total, notes[key].tax_total, named)
        )
    return carried_after(
        {row.id: (row.total_amount, row.tax_amount) for row in lines},
        happened,
        invoice.minor_units,
    )


def credit_amounts(
    db: Session,
    *,
    scope: Scope,
    invoice: Any,
    total: Money,
    line: Any = None,
) -> CreditAmounts:
    """The split of the next credit of ``total`` on ``invoice``, or on one
    ``line`` of it, which then gives the tax."""
    credited, returned = _credited(db, scope, invoice.id)
    if total.amount <= 0 or credited + total.amount > invoice.grand_total:
        raise BillingRuleViolation(
            "credit_exceeds_invoice", "credit is more than the invoice still carries"
        )
    of, on = invoice.grand_total, invoice.tax_total
    if line is not None:
        credited, returned = credited_lines(db, scope, invoice.id).get(
            line.id, (Decimal(0), Decimal(0))
        )
        if credited + total.amount > line.total_amount:
            raise BillingRuleViolation(
                "credit_exceeds_line", "credit is more than the line still carries"
            )
        of, on = line.total_amount, line.tax_amount
    all_credited, all_returned = _credited(db, scope, invoice.id)
    left = _carried(db, scope, invoice) if all_credited else None
    if all_credited + total.amount == invoice.grand_total:
        # the credit that ends the invoice gives back exactly the rest of its VAT
        tax = invoice.tax_total - all_returned
    elif left is not None:
        first = set() if line is None else {line.id}
        tax = tax_of(left, total.amount, first, invoice.minor_units)
    else:
        so_far = (on * (credited + total.amount) / of).quantize(
            _quantum(invoice.minor_units), rounding=ROUND_HALF_UP
        )
        tax = so_far - returned

    def money(amount: Decimal) -> Money:
        return _money(amount, invoice.currency, invoice.minor_units)

    return CreditAmounts(invoice.id, money(total.amount - tax), money(tax), total)


def line_credit_split(
    db: Session,
    *,
    scope: Scope,
    invoice_id: UUID,
    line_id: UUID,
    total: Money,
) -> CreditAmounts:
    """Net and VAT of the next credit of ``total`` on one line, as the credit
    note would say them. Reads only."""
    plane = _models(scope)
    line = _one(db, scope=scope, model=plane.line, row_id=line_id)
    if line.document_id != invoice_id:
        raise BillingRuleViolation(
            "credit_line_not_on_invoice", "the line is not on this invoice"
        )
    return credit_amounts(
        db,
        scope=scope,
        invoice=_one(db, scope=scope, model=plane.document, row_id=invoice_id),
        total=total,
        line=line,
    )


def credit_note_voided(
    db: Session, *, scope: Scope, invoice_id: UUID, source_ref: str
) -> bool:
    """Whether the note ``credit_invoice`` made for ``source_ref`` was voided."""
    plane = _models(scope)
    fact, event, paper = plane.document_fact, plane.event, plane.document
    note = (
        select(fact.document_id)
        .join(paper, paper.id == fact.document_id)
        .where(
            paper.credits_document_id == invoice_id,
            fact.fact_payload["correlation_id"].as_string()
            == f"{source_ref}:credit:{invoice_id}",
        )
    )
    voided = select(event.id).where(
        event.event_kind == "voided",
        event.document_id.in_(_where_scope(note, scope, fact)),
    )
    return db.execute(_where_scope(voided, scope, event)).first() is not None


def _paying(
    db: Session,
    scope: Scope,
    *,
    document_id: UUID | None = None,
    settlement_id: UUID | None = None,
) -> list[tuple[Any, Decimal]]:
    """Allocations that still pay something, newest first."""
    plane = _models(scope)
    statement = select(plane.allocation).where(
        plane.allocation.document_id.is_not(None), plane.allocation.amount_delta > 0
    )
    if document_id is not None:
        statement = statement.where(plane.allocation.document_id == document_id)
    if settlement_id is not None:
        statement = statement.where(plane.allocation.settlement_id == settlement_id)
    statement = statement.order_by(
        plane.allocation.created_at.desc(), plane.allocation.id.desc()
    )
    found = []
    for row in db.execute(_where_scope(statement, scope, plane.allocation)).scalars():
        left = allocation_remaining(db, scope=scope, allocation_id=row.id)
        if left > 0:
            found.append((row, left))
    return found


@dataclass(frozen=True, slots=True)
class MoneyOnInvoiceV1:
    """Money of a payment that still pays part of an invoice."""

    allocation_id: UUID
    amount: Money
    applied_at: datetime


def money_on_invoice(
    db: Session, *, scope: Scope, invoice_id: UUID
) -> tuple[MoneyOnInvoiceV1, ...]:
    """What payments still pay of one invoice, oldest first. Goodwill, write-off
    and withheld tax are not money."""
    return tuple(
        MoneyOnInvoiceV1(
            row.id, _money(left, row.currency, row.minor_units), row.created_at
        )
        for row, left in reversed(_paying(db, scope, document_id=invoice_id))
    )


@dataclass(frozen=True, slots=True)
class DepositLostV1:
    """A deposit a refund would take from, and how much of the refund is free."""

    free: Money
    lost: Money
    targets: tuple[tuple[str, str], ...]  # (kind, id) the money is set aside for


def _all_for(
    db: Session, scope: Scope, claim_id: UUID, order: tuple[str, str, str] | None
) -> bool:
    """Whether all the money of the claim is set aside for ``order`` (system,
    kind, id), so that giving it back takes from nobody else."""
    targets = targets_of_claim(db, scope, claim_id)
    return (
        order is not None
        and bool(targets)
        and all(
            (t.source_system, t.source_kind, t.source_fact_id) == order for t in targets
        )
    )


def deposit_lost_by_refund(
    db: Session,
    *,
    scope: Scope,
    settlement_id: UUID,
    amount: Money,
    of_order: tuple[str, str, str] | None = None,
) -> DepositLostV1 | None:
    """What a refund of ``amount`` would take from money set aside for something
    else, to be shown before it is done; None when free money covers it or the
    money is set aside only for ``of_order``, the order whose money goes back.
    Free is what is unused and not set aside, and then what pays invoices."""
    plane = _models(scope)
    seen = _one(db, scope=scope, model=plane.settlement, row_id=settlement_id)
    claim_id = claim_on(db, scope, seen.id)
    if claim_id is None or _all_for(db, scope, claim_id, of_order):
        return None
    held = held_of_claim(db, scope, claim_id)
    unused = seen.amount - _settlement_used(db, scope=scope, settlement_id=seen.id)
    paying = sum(
        (left for _, left in _paying(db, scope, settlement_id=seen.id)), Decimal(0)
    )
    free = max(unused - held, Decimal(0)) + paying
    lost = min(amount.amount - free, held)
    if lost <= 0:
        return None
    return DepositLostV1(
        _money(free, seen.currency, seen.minor_units),
        _money(lost, seen.currency, seen.minor_units),
        tuple(
            (t.source_kind, t.source_fact_id)
            for t in targets_of_claim(db, scope, claim_id)
        ),
    )


class _ByThisCommand:
    """The authority to change money set aside on a payment when an application
    installs no verifier of its own: the refund or credit being run, whose right
    and reason the command road has checked."""

    def __init__(self, actor_ref: str) -> None:
        self._actor_ref = actor_ref

    def verify_correction(
        self, request: EarmarkCorrectionVerificationRequestV1
    ) -> EarmarkCorrectionVerificationV1 | None:
        if type(request.command.change) not in (RefundCommand, DeallocationCommand):
            return None
        return EarmarkCorrectionVerificationV1(
            request.operation,
            request.command_digest,
            tuple((c.earmark_id, c.evidence_fingerprint) for c in request.claims),
            f"billing.money_back:{self._actor_ref}",
            f"billing.money_back:{request.command.change.source_ref}",
        )


class _PayBackReversal(_ByThisCommand):
    """The same authority for undoing an "asked to be paid back" step."""

    def verify_correction(
        self, request: EarmarkCorrectionVerificationRequestV1
    ) -> EarmarkCorrectionVerificationV1 | None:
        if type(request.command.change) is not ReversePostingGroupCommand:
            return None
        return EarmarkCorrectionVerificationV1(
            request.operation,
            request.command_digest,
            tuple((c.earmark_id, c.evidence_fingerprint) for c in request.claims),
            f"billing.pay_back:{self._actor_ref}",
            f"billing.pay_back:{request.command.change.source_ref}",
        )


def reverse_on_claim(
    db: Session,
    scope: Scope,
    claim_id: UUID,
    change: ReversePostingGroupCommand,
    *,
    actor_ref: str,
) -> Any:
    """Undo a step on money set aside: it is set aside for its order again."""
    return correct_settlement_earmark(
        db,
        scope=scope,
        command=CorrectSettlementEarmarkV1(scope, (claim_id,), change),
        verifier=_PayBackReversal(actor_ref),
    )


def _correction(
    db: Session,
    scope: Scope,
    claim_id: UUID,
    change: RefundCommand | DeallocationCommand,
    *,
    actor_ref: str,
    verifier: EarmarkCorrectionVerifier | None,
    closed_by_caller: bool = False,
    pay_back_line: PayBackLine | None = None,
) -> Any:
    return correct_settlement_earmark(
        db,
        scope=scope,
        command=CorrectSettlementEarmarkV1(scope, (claim_id,), change),
        verifier=verifier or _ByThisCommand(actor_ref),
        _closed_by_caller=closed_by_caller,
        _pay_back=pay_back_line,
    )


def _take_back(
    db: Session,
    scope: Scope,
    allocations: list[tuple[Any, Decimal]],
    wanted: Decimal,
    *,
    occurred_at: datetime,
    source_ref: str,
    actor_ref: str,
    verifier: EarmarkCorrectionVerifier | None,
) -> list[tuple[Any, Decimal]]:
    taken = []
    for row, left in allocations:
        if wanted <= 0:
            break
        part = min(left, wanted)
        command = DeallocationCommand(
            allocation_id=row.id,
            amount=_money(part, row.currency, row.minor_units),
            occurred_at=occurred_at,
            source_ref=f"{source_ref}:take:{row.id}",
        )
        # Both callers credit what leaves a prepaid invoice in this save.
        claim_id = claim_on(db, scope, row.settlement_id)
        if claim_id is None:
            deallocate_settlement(
                db, scope=scope, command=command, _closed_by_caller=True
            )
        else:
            _correction(
                db,
                scope,
                claim_id,
                command,
                actor_ref=actor_ref,
                verifier=verifier,
                closed_by_caller=True,
            )
        taken.append((row, part))
        wanted -= part
    if wanted > 0:
        raise BillingRuleViolation(
            "paid_part_not_found",
            "the rest was not paid by money that can be taken back",
        )
    return taken


def _goodwill_on(
    db: Session, scope: Scope, document_id: UUID
) -> list[tuple[Any, Decimal]]:
    """Uses of goodwill that still pay something of an invoice, newest first. A
    write-off is not goodwill."""
    if not isinstance(scope, TenantScope):
        return []
    effect, grant = models.NonCashCreditEffect, models.NonCashCreditGrant
    rows = db.scalars(
        select(effect)
        .join(
            grant, (grant.id == effect.grant_id) & (grant.tenant_id == effect.tenant_id)
        )
        .where(
            effect.tenant_id == scope.tenant_id,
            effect.document_id == document_id,
            effect.effect_kind == "application",
            grant.category != WRITE_OFF,
        )
        .order_by(effect.created_at.desc(), effect.id.desc())
    )
    found = []
    for row in rows:
        restored = _verified_non_cash_sum(db, scope=scope, application_id=row.id)
        left = -row.availability_delta - restored
        if left > 0:
            found.append((row, left))
    return found


def _goodwill_back(
    db: Session,
    scope: Scope,
    invoice: Any,
    wanted: Decimal,
    *,
    occurred_at: datetime,
    source_ref: str,
    actor_ref: str,
) -> Decimal:
    """Give back up to ``wanted`` of what goodwill paid, as goodwill, in the
    save that credits or voids the invoice; returns what was given back."""
    given = Decimal(0)
    if wanted <= 0:
        return given
    for row, left in _goodwill_on(db, scope, invoice.id):
        if given >= wanted:
            break
        part = min(left, wanted - given)
        ref = f"{source_ref}:goodwill-back:{row.id}"
        reverse_non_cash_credit_application(
            db,
            scope=scope,
            command=ReverseNonCashCreditApplication(
                scope,
                row.id,
                ref,
                "billing",
                ref,
                "1",
                actor_ref,
                source_ref,
                occurred_at,
                _money(part, row.currency, row.minor_units),
            ),
            _closed_by_caller=True,
        )
        _free_goodwill(
            db,
            scope,
            invoice,
            row,
            part,
            occurred_at=occurred_at,
            ref=ref,
            actor_ref=actor_ref,
        )
        given += part
    return given


def _free_goodwill(
    db: Session,
    scope: Scope,
    invoice: Any,
    use: Any,
    part: Decimal,
    *,
    occurred_at: datetime,
    ref: str,
    actor_ref: str,
) -> None:
    """Goodwill given for this invoice only could never be used again: the same
    amount of the same kind is given without the invoice, and the old grant
    gives it up."""
    old = get_non_cash_credit_grant(db, scope=scope, grant_id=use.grant_id)
    if old.restricted_document_id != invoice.id:
        return
    amount = _money(part, use.currency, use.minor_units)
    reduce_non_cash_credit_grant(
        db,
        scope=scope,
        command=ReduceNonCashCreditGrant(
            scope,
            old.grant_id,
            f"{ref}:give-up",
            "billing",
            f"{ref}:give-up",
            "1",
            actor_ref,
            ref,
            occurred_at,
            amount,
        ),
    )
    grant_non_cash_credit(
        db,
        scope=scope,
        command=GrantNonCashCredit(
            scope,
            old.billing_account_id,
            amount,
            old.classification,
            f"{ref}:free",
            "billing",
            f"{ref}:free",
            "1",
            actor_ref,
            ref,
            occurred_at,
        ),
    )


def _end_waiting_claims(
    db: Session,
    scope: Scope,
    invoice: Any,
    *,
    whole: bool,
    source_ref: str,
    actor_ref: str,
    occurred_at: datetime,
) -> Decimal:
    """Undo the withholding claims still waiting for a certificate and say what
    they came to. Only when the credit takes back the whole invoice."""
    claims = _waiting_claims(db, scope, invoice, whole=whole)
    for claim in claims:
        ref = f"{source_ref}:claim:{claim.id}"
        reverse_withholding_discharge(
            db,
            scope=scope,
            command=ReverseWithholdingDischarge(
                scope=scope,
                discharge_id=claim.id,
                idempotency_key=ref,
                source_ref=ref,
                authorization_actor_ref=actor_ref,
                authorization_evidence_ref=source_ref,
                occurred_at=occurred_at,
            ),
        )
    return sum((r.amount_delta for r in claims), Decimal(0))


def _waiting_claims(
    db: Session, scope: Scope, invoice: Any, *, whole: bool
) -> list[Any]:
    """The withholding claims a credit would undo, or why it can't be given.
    Reads only."""
    if _document_withheld(db, scope=scope, document_id=invoice.id) == 0:
        return []
    if not whole:
        raise BillingRuleViolation(
            "credit_with_withholding",
            "tax was withheld on this invoice, so a part of it can't be credited "
            "or refunded; only all of it",
        )
    plane = _models(scope)
    statement = select(plane.withholding).where(
        plane.withholding.document_id == invoice.id
    )
    rows = db.execute(_where_scope(statement, scope, plane.withholding)).scalars().all()
    undone = {r.reverses_discharge_id for r in rows}
    claims = [r for r in rows if r.amount_delta > 0 and r.id not in undone]
    if any(r.evidence.get("certificate_observation") for r in claims):
        raise BillingRuleViolation(
            "credit_with_certified_withholding",
            "the tax certificate is in; what was withheld is in question and a "
            "person decides",
        )
    return claims


@dataclass(frozen=True, slots=True)
class CreditWorked:
    """What a credit comes to, before anything is written."""

    net: Decimal
    tax: Decimal
    total: Decimal
    #: Of the invoice, still to be paid afterwards.
    stays_open: Decimal
    #: Already paid money that the credit frees: it goes on the account.
    on_account: Decimal


def _split(total: Decimal, open_amount: Decimal) -> tuple[Decimal, Decimal]:
    """What stays open and what was paid beyond it, for a credit of ``total``."""
    return max(open_amount - total, Decimal(0)), max(total - open_amount, Decimal(0))


def credit_left(db: Session, scope: Scope, invoice: Any, line: Any = None) -> Decimal:
    """All that can still be credited, of the invoice or of one line of it."""
    if line is None:
        return invoice.grand_total - _credited(db, scope, invoice.id)[0]
    taken = credited_lines(db, scope, invoice.id).get(line.id, (Decimal(0), Decimal(0)))
    return line.total_amount - taken[0]


def back_to_payers(
    db: Session, scope: Scope, invoice_id: UUID, freed: Decimal
) -> Decimal:
    """How much of ``freed`` is another customer's: a credit frees the newest
    money first, so this is what goes back to who paid for the customer."""
    plane = _models(scope)
    back = Decimal(0)
    for row, left in _paying(db, scope, document_id=invoice_id):
        take = min(left, freed)
        if take <= 0:
            break
        freed -= take
        payment = _one(
            db, scope=scope, model=plane.settlement, row_id=row.settlement_id
        )
        if passing.is_part(payment):
            back += take
    return back


def work_out_credit(
    db: Session, *, scope: Scope, invoice: Any, total: Decimal, line: Any = None
) -> CreditWorked:
    """The answer a credit of ``total`` would have. The amounts and refusals are
    the ones the command uses; nothing is written and no id is made."""
    amounts = credit_amounts(
        db,
        scope=scope,
        invoice=invoice,
        total=_money(total, invoice.currency, invoice.minor_units),
        line=line,
    )
    claims = _waiting_claims(db, scope, invoice, whole=total == invoice.grand_total)
    open_amount = _document_outstanding(db, scope=scope, document=invoice) + sum(
        (claim.amount_delta for claim in claims), Decimal(0)
    )
    stays_open, on_account = _split(total, open_amount)
    return CreditWorked(
        amounts.pre_tax.amount,
        amounts.tax.amount,
        amounts.total.amount,
        stays_open,
        on_account,
    )


def work_out_goodwill(
    db: Session, *, scope: Scope, invoice: Any, amount: Decimal
) -> CreditWorked:
    """As ``work_out_credit``, for credit that is not money: no VAT, and on an
    invoice with something open it goes on the invoice at once."""
    open_amount = _document_outstanding(db, scope=scope, document=invoice)
    applied = _applied_now(amount, open_amount) if open_amount > 0 else Decimal(0)
    return CreditWorked(
        amount, Decimal(0), amount, open_amount - applied, amount - applied
    )


def _locked_invoice(db: Session, scope: Scope, invoice_id: UUID) -> Any:
    """The account first, then the invoice, as every billing command does."""
    plane = _models(scope)
    seen = _one(db, scope=scope, model=plane.document, row_id=invoice_id)
    _one(
        db,
        scope=scope,
        model=plane.account,
        row_id=seen.billing_account_id,
        lock=True,
    )
    invoice = _one(db, scope=scope, model=plane.document, row_id=invoice_id, lock=True)
    if invoice.issued_at is None or invoice.document_kind != "invoice":
        raise BillingRuleViolation("credit_target_invalid", "not an issued invoice")
    return invoice


def _copied_credit(
    db: Session,
    scope: Scope,
    invoice: Any,
    amounts: CreditAmounts,
    *,
    reason: str,
    actor_ref: str,
    correlation_id: str,
    occurred_at: datetime,
    line: Any = None,
    ticket_id: UUID | None = None,
) -> IssueCreditNote:
    """A credit note that says what the invoice said, for ``amounts``; of one
    ``line``, with that charge's own tax."""
    plane = _models(scope)
    taxes, fx = _document_financial_snapshots(
        db, scope=scope, plane=plane, document=invoice
    )
    later = _later_split(db, scope, invoice, amounts.total.amount, line)
    if later is None and line is not None and line.obligation_id is not None:
        rows = select(plane.tax).where(plane.tax.obligation_id == line.obligation_id)
        own = db.execute(_where_scope(rows, scope, plane.tax)).scalars().all()
        if own:
            codes = {row.treatment_code for row in own}
            taxes = tuple(t for t in taxes if t.treatment_code in codes)
    places = invoice.minor_units

    def money(value: Decimal) -> Money:
        return _money(value, invoice.currency, places)

    if not taxes:
        # tax kept with the charges states no tax rows of its own
        said = tax_back.snapshots_for_credit(
            db,
            scope=scope,
            invoice=invoice,
            pre_tax=amounts.pre_tax,
            tax=amounts.tax,
            obligation=None if line is None else line.obligation_id,
        )
        if said:
            return replace(
                _credit_of(
                    invoice, amounts, reason, actor_ref, correlation_id, occurred_at
                ),
                tax_snapshots=said,
                fx_snapshot=fx,
                credits_line_id=None if line is None else line.id,
                ticket_id=ticket_id,
            )
    keys = {str(index): tax for index, tax in enumerate(taxes)}

    def weighed(column: str, found: dict[str, Decimal] | None) -> dict[str, Any]:
        """Per snapshot: its own amount, or its share of what ``found`` says
        for its treatment."""
        own = {k: getattr(t, column).amount for k, t in keys.items()}
        if found is not None:
            whole: dict[str, Decimal] = {}
            for k, t in keys.items():
                whole[t.treatment_code] = whole.get(t.treatment_code, 0) + own[k]
            own = {
                k: found.get(t.treatment_code, Decimal(0))
                * own[k]
                / whole[t.treatment_code]
                for k, t in keys.items()
                if whole[t.treatment_code]
            }
        return {k: value for k, value in own.items() if value > 0}

    shared = (
        posting_vat.apportion(
            amounts.tax.amount,
            weighed("tax_amount", None if later is None else later[0]),
            places,
        )
        if amounts.tax.amount
        else {}
    )
    if later is None:
        basis = (
            posting_vat.apportion(
                amounts.pre_tax.amount, weighed("taxable_basis", None), places
            )
            if keys
            else {}
        )
    else:
        # the split says each rate's taxable amount; what no rate says stays out
        basis = {}
        for code in {tax.treatment_code for tax in keys.values()}:
            value = (
                later[1]
                .get(code, Decimal(0))
                .quantize(_quantum(places), rounding=ROUND_HALF_UP)
            )
            own = {
                key: tax.taxable_basis.amount
                for key, tax in keys.items()
                if tax.treatment_code == code and tax.taxable_basis.amount > 0
            }
            if value > 0 and own:
                basis |= posting_vat.apportion(value, own, places)
    if sum(shared.values(), Decimal(0)) != amounts.tax.amount:
        raise BillingRuleViolation(
            "credit_tax_unexplained", "the invoice states no rate for this tax"
        )
    return replace(
        _credit_of(invoice, amounts, reason, actor_ref, correlation_id, occurred_at),
        tax_snapshots=tuple(
            replace(
                tax,
                taxable_basis=money(basis.get(key, Decimal(0))),
                tax_amount=money(shared.get(key, Decimal(0))),
            )
            for key, tax in keys.items()
        ),
        fx_snapshot=fx,
        credits_line_id=None if line is None else line.id,
        ticket_id=ticket_id,
    )


def _credit_of(
    invoice: Any,
    amounts: CreditAmounts,
    reason: str,
    actor_ref: str,
    correlation_id: str,
    occurred_at: datetime,
) -> IssueCreditNote:
    return IssueCreditNote(
        original_document_id=invoice.id,
        pre_tax_amount=amounts.pre_tax,
        tax_amount=amounts.tax,
        total_amount=amounts.total,
        reason=reason,
        series_code=invoice.series_code,
        reference_date=occurred_at.astimezone(ZoneInfo(invoice.timezone)).date(),
        actor_ref=actor_ref,
        correlation_id=correlation_id,
        occurred_at=occurred_at,
        document_profile_code=invoice.document_profile_code,
        document_profile_version=invoice.document_profile_version,
    )


def _issue(
    db: Session,
    scope: Scope,
    invoice: Any,
    total: Money,
    *,
    reason: str,
    actor_ref: str,
    correlation_id: str,
    occurred_at: datetime,
    numbering: NumberingProvider,
    line: Any = None,
    ticket_id: UUID | None = None,
) -> UUID:
    command = _copied_credit(
        db,
        scope,
        invoice,
        credit_amounts(db, scope=scope, invoice=invoice, total=total, line=line),
        line=line,
        ticket_id=ticket_id,
        reason=reason,
        actor_ref=actor_ref,
        correlation_id=correlation_id,
        occurred_at=occurred_at,
    )
    note = issue_credit_note(db, scope=scope, command=command, numbering=numbering)
    return UUID(str(note.id))


def credit_invoice(
    db: Session,
    *,
    scope: Scope,
    invoice_id: UUID,
    total: Money,
    occurred_at: datetime,
    source_ref: str,
    reason: str,
    actor_ref: str,
    numbering: NumberingProvider,
    verifier: EarmarkCorrectionVerifier | None = None,
    line_id: UUID | None = None,
    ticket_id: UUID | None = None,
) -> UUID:
    """A credit note on an invoice, paid or not, or on one line of it. What it
    covers beyond the open amount was paid: that money is freed, and only that.
    Returns its id."""
    invoice = _locked_invoice(db, scope, invoice_id)
    line = None
    if line_id is not None:
        line = _one(db, scope=scope, model=_models(scope).line, row_id=line_id)
        if line.document_id != invoice.id:
            raise BillingRuleViolation(
                "credit_line_not_on_invoice", "the line is not on this invoice"
            )

    def operation(session: Session) -> dict[str, object]:
        _require_same_money(
            total,
            _money(invoice.grand_total, invoice.currency, invoice.minor_units),
        )
        _end_waiting_claims(
            session,
            scope,
            invoice,
            whole=total.amount == invoice.grand_total,
            source_ref=source_ref,
            actor_ref=actor_ref,
            occurred_at=occurred_at,
        )
        freed = _split(
            total.amount,
            _document_outstanding(session, scope=scope, document=invoice),
        )[1]
        if freed > 0:
            paying = _paying(session, scope, document_id=invoice.id)
            money = sum((left for _, left in paying), Decimal(0))
            # the customer's own money comes back first; what goodwill paid
            # comes back as goodwill, never as money
            returned = _goodwill_back(
                session,
                scope,
                invoice,
                max(freed - money, Decimal(0)),
                occurred_at=occurred_at,
                source_ref=source_ref,
                actor_ref=actor_ref,
            )
            _take_back(
                session,
                scope,
                paying,
                freed - returned,
                occurred_at=occurred_at,
                source_ref=source_ref,
                actor_ref=actor_ref,
                verifier=verifier,
            )
        note = _issue(
            session,
            scope,
            invoice,
            total,
            reason=reason,
            actor_ref=actor_ref,
            correlation_id=f"{source_ref}:credit:{invoice.id}",
            occurred_at=occurred_at,
            numbering=numbering,
            line=line,
            ticket_id=ticket_id,
        )
        return {"credit_note_id": str(note)}

    outcome = _idempotent(
        db,
        scope=scope,
        operation_scope="billing.invoice.credit",
        key=source_ref,
        fingerprint=fingerprint_of(
            {"invoice_id": invoice_id, "amount": total.amount}
            | ({} if line_id is None else {"line_id": line_id})
        ),
        operation=operation,
    )
    return UUID(str(outcome.result["credit_note_id"]))


def _line_count(db: Session, scope: Scope, document_id: UUID) -> int:
    line = _models(scope).line
    statement = select(func.count()).where(line.document_id == document_id)
    return int(db.execute(_where_scope(statement, scope, line)).scalar_one())


def only_periods(db: Session, scope: Scope, document_id: UUID) -> bool:
    """Every line bills a period, so "billed again" covers the whole invoice.
    A one-time line beside them would be voided and never billed again."""
    periods = period_lines(db, scope=scope, document_id=document_id)
    return bool(periods) and len(periods) == _line_count(db, scope, document_id)


def _paid_by_a_part(db: Session, scope: Scope, paying: Any) -> bool:
    settlement = _models(scope).settlement
    return any(
        passing.is_part(
            _one(db, scope=scope, model=settlement, row_id=row.settlement_id)
        )
        for row, _ in paying
    )


def void_invoice(
    db: Session,
    *,
    scope: Scope,
    document_id: UUID,
    actor_ref: str,
    occurred_at: datetime,
    source_ref: str,
    verifier: EarmarkCorrectionVerifier | None = None,
    billed_again: bool = False,
) -> Any:
    """Void a document. A void says it should never have been; money paid on it
    is given back by a credit note, with its paper. Only a prepaid invoice whose
    periods are billed again is voided with money on it: that money is unused
    again, in the same save."""
    plane = _models(scope)
    document = _one(db, scope=scope, model=plane.document, row_id=document_id)
    _one(
        db,
        scope=scope,
        model=plane.account,
        row_id=document.billing_account_id,
        lock=True,
    )
    if document.document_kind == "invoice" and _is_prepaid(
        db, scope=scope, account_id=document.billing_account_id, at=occurred_at
    ):
        paying = _paying(db, scope, document_id=document_id)
        goodwill = _goodwill_on(db, scope, document_id)
        if paying and billed_again and _paid_by_a_part(db, scope, paying):
            # the new invoice is made only once money covers it, and what
            # another passed on covers nothing but what it was passed for
            raise BillingRuleViolation(
                "void_paid_by_another",
                "another customer paid this: make a credit note instead",
            )
        if paying or goodwill:
            if not (billed_again and only_periods(db, scope, document_id)):
                raise BillingRuleViolation(
                    "void_needs_credit_note",
                    "money or goodwill is paid on it: make a credit note instead",
                )
            _goodwill_back(
                db,
                scope,
                document,
                sum((left for _, left in goodwill), Decimal(0)),
                occurred_at=occurred_at,
                source_ref=source_ref,
                actor_ref=actor_ref,
            )
            _take_back(
                db,
                scope,
                paying,
                sum((left for _, left in paying), Decimal(0)),
                occurred_at=occurred_at,
                source_ref=source_ref,
                actor_ref=actor_ref,
                verifier=verifier,
            )
    return void_document(
        db,
        scope=scope,
        document_id=document_id,
        actor_ref=actor_ref,
        occurred_at=occurred_at,
        source_ref=source_ref,
    )


#: Told, in the same save, that money never came in on an account, so that its
#: charges are run soon: (db, tenant, account). It holds the account, so it
#: only queues work; it locks no service.
AFTER_BOUNCE: Final[list[Callable[[Session, UUID, UUID], None]]] = []

#: How a customer is told: (db, tenant, customer, values, key, account).
TELL_BOUNCE: Final[
    list[Callable[[Session, UUID, UUID, dict[str, str], str, UUID], None]]
] = []


def _record_bounce(
    db: Session,
    scope: TenantScope,
    settlement: Any,
    amount: Money,
    credited: list[tuple[UUID, UUID | None, Decimal]],
    *,
    at: datetime,
    posting_group_id: UUID,
) -> None:
    for document_id, note_id, part in credited or [(None, None, amount.amount)]:
        db.add(
            models.BouncedMoney(
                tenant_id=scope.tenant_id,
                billing_account_id=settlement.billing_account_id,
                settlement_id=settlement.id,
                document_id=document_id,
                credit_note_id=note_id,
                amount=part,
                currency=settlement.currency,
                minor_units=settlement.minor_units,
                recorded_at=at,
                posting_group_id=posting_group_id,
            )
        )
    db.flush()


#: Evidence that is somebody's word: typed, from a file, or with an order.
TYPED: Final = frozenset({"recorded_by_hand", "imported_file", "MANUAL"})


def refuse_without_reason_after_bounce(
    db: Session, tenant_id: UUID, command: Any
) -> None:
    """Asked by the command every road takes; the same source asked again is
    answered by its replay rules."""
    if (
        command.confirmation_evidence not in TYPED
        or command.why_after_bounce.strip()
        or not needs_reason_after_bounce(
            db, tenant_id, command.billing_account_id, command.observed_at
        )
    ):
        return
    seen = models.ConfirmedSettlement
    if db.scalar(
        select(seen.id).where(
            seen.tenant_id == tenant_id,
            seen.source_system == command.source_system,
            seen.source_settlement_key == command.source_settlement_key,
        )
    ):
        return
    raise BillingRuleViolation(
        "after_bounce",
        "A payment of this customer did not come in. Match it to its bank line, "
        "or say why.",
    )


def needs_reason_after_bounce(
    db: Session, tenant_id: UUID, account_id: UUID, now: datetime
) -> bool:
    """A payment typed by hand on this account counts only with its bank line
    (matched in banking) or with a reason."""
    months = int(resolve(db, BOUNCE_WATCH_MONTHS, tenant_id=tenant_id))
    return bool(months) and bounced_since(
        db, tenant_id, account_id, now - timedelta(days=months * 30)
    )


def cancels_together(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, CANCEL_TOGETHER, tenant_id=tenant_id))


#: Whether somebody is paying an invoice online right now: (db, tenant,
#: invoice). Told by whoever asks providers.
BEING_PAID: Final[list[Callable[[Session, UUID, UUID], bool]]] = []


def left_after_bounce(db: Session, scope: TenantScope, payment: Any) -> Decimal:
    """What of a payment with a bounce still counts, as the bounce's own screen
    counts it; nothing or less: none of it does."""
    left = payment.amount - _settlement_used(db, scope=scope, settlement_id=payment.id)
    paying = _paying(db, scope, settlement_id=payment.id)
    return left + sum((part for _, part in paying), Decimal(0))


def being_paid(db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
    return any(ask(db, tenant_id, invoice_id) for ask in BEING_PAID)


def bounced_since(
    db: Session, tenant_id: UUID, account_id: UUID, since: datetime
) -> bool:
    row, seen = models.BouncedMoney, models.ConfirmedSettlement
    return (
        db.scalar(
            select(row.id)
            .join(
                seen,
                (seen.tenant_id == row.tenant_id) & (seen.id == row.settlement_id),
            )
            .where(
                # a part another account paid and lost is the payer's bounce
                seen.passed_from_settlement_id.is_(None),
                row.tenant_id == tenant_id,
                row.billing_account_id == account_id,
                row.recorded_at >= since,
                bounce_stands(),
            )
            .limit(1)
        )
        is not None
    )


@dataclass(frozen=True, slots=True)
class BounceV1:
    settlement_id: UUID
    #: What it took off the invoices.
    amount: Money
    recorded_at: datetime
    #: The numbers of the invoices it was taken off.
    invoices: tuple[str, ...]
    #: What those invoices billed: (source system, kind, fact) of each charge.
    charges: tuple[tuple[str, str, str], ...]


def bounces_since(
    db: Session, tenant_id: UUID, account_id: UUID, since: datetime
) -> tuple[BounceV1, ...]:
    """Those taken off an invoice; money that paid nothing is told of by nobody."""
    row, document = models.BouncedMoney, models.BillingDocument
    line, obligation = models.DocumentLine, models.RatedObligation
    found: dict[UUID, tuple[list[Any], list[str]]] = {}
    for bounce, number in db.execute(
        select(row, document.document_number)
        .join(document, document.id == row.document_id)
        .where(
            row.tenant_id == tenant_id,
            row.billing_account_id == account_id,
            row.recorded_at >= since,
            bounce_stands(),
        )
        .order_by(row.recorded_at)
    ):
        rows, numbers = found.setdefault(bounce.settlement_id, ([], []))
        rows.append(bounce)
        numbers.append(number)
    result = []
    for key, (rows, numbers) in found.items():
        charges = db.execute(
            select(
                obligation.source_system,
                obligation.source_kind,
                obligation.source_fact_id,
            )
            .join(line, line.obligation_id == obligation.id)
            .where(
                line.tenant_id == tenant_id,
                line.document_id.in_([one.document_id for one in rows]),
            )
        ).all()
        one = rows[0]
        result.append(
            BounceV1(
                key,
                _money(
                    sum((x.amount for x in rows), Decimal(0)),
                    one.currency,
                    one.minor_units,
                ),
                one.recorded_at,
                tuple(numbers),
                tuple((a, b, c) for a, b, c in charges),
            )
        )
    return tuple(result)


def tell_bounced(
    db: Session, tenant_id: UUID, account_id: UUID, bounce: BounceV1
) -> None:
    """One message for one bounce, however often it is asked for."""
    customer = customer_of_account(
        db, scope=TenantScope(tenant_id), account_id=account_id
    )
    if customer is None:
        return
    values = {
        "amount": f"{bounce.amount.currency.code} {bounce.amount.amount:,.2f}",
        "what": ", ".join(bounce.invoices),
    }
    for tell in TELL_BOUNCE:
        tell(db, tenant_id, customer, values, str(bounce.settlement_id), account_id)


#: For the staff who keep the accounts: what `TELL_BOUNCE` is given.
TELL_BOUNCE_STAFF: Final[
    list[Callable[[Session, UUID, UUID, dict[str, str], str, UUID], None]]
] = []

#: (db, tenant, customer id, words, key, account id): a paid charge the money
#: held no longer covers.
TELL_SHORT: Final[
    list[Callable[[Session, UUID, UUID, dict[str, str], str, UUID], None]]
] = []


def _tell_pays_later(
    db: Session,
    scope: TenantScope,
    settlement: Any,
    amount: Money,
    taken: list[tuple[Any, Decimal]],
) -> None:
    """A customer who pays after use: the invoice is open again, and the customer
    and the accounts staff are told in the same save. A prepaid customer is told
    by the money run, once a charge waits again."""
    customer = customer_of_account(
        db, scope=scope, account_id=settlement.billing_account_id
    )
    if customer is None:
        return
    document = models.BillingDocument
    numbers = db.scalars(
        select(document.document_number)
        .where(
            document.tenant_id == scope.tenant_id,
            document.id.in_({row.document_id for row, _ in taken}),
        )
        .order_by(document.document_number)
    ).all()
    values = {
        "amount": f"{amount.currency.code} {amount.amount:,.2f}",
        "what": ", ".join(str(number) for number in numbers),
    }
    for tell in (*TELL_BOUNCE, *TELL_BOUNCE_STAFF):
        tell(
            db,
            scope.tenant_id,
            customer,
            values,
            str(settlement.id),
            settlement.billing_account_id,
        )


def tell_short(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    *,
    left: Money,
    what: str,
    key: str,
) -> None:
    """One message for one amount left to pay, however often it is asked for."""
    customer = customer_of_account(
        db, scope=TenantScope(tenant_id), account_id=account_id
    )
    if customer is None:
        return
    values = {"left": f"{left.currency.code} {left.amount:,.2f}", "what": what}
    for tell in TELL_SHORT:
        tell(db, tenant_id, customer, values, key, account_id)


#: Told, in the same save, that money set aside from a payment left it: bounced,
#: or given back by somebody other than the owner of what it was set aside for.
#: (db, tenant, settlement id, ``(source system, kind, id, how much, of how much
#: was set aside)``, the booking of this taking back).
ON_TAKEN_BACK: Final[
    list[
        Callable[
            [Session, UUID, UUID, tuple[tuple[str, str, str, Money, Money], ...], UUID],
            None,
        ]
    ]
] = []


#: Told the answer to "bill this period again?" before a void, in the same save:
#: (db, tenant, the charge as ``(source system, kind, id, version)``, again,
#: who, why). True: its owner keeps the answer. False: nobody keeps one for this
#: charge. None: this installation can't keep answers yet.
VOID_ANSWERS: Final[
    list[
        Callable[
            [Session, UUID, tuple[str, str, str, str], bool, UUID | None, str],
            bool | None,
        ]
    ]
] = []


@dataclass(frozen=True, slots=True)
class GoneBackV1:
    """A standing entry that took money of one payment back."""

    posting_group_id: UUID
    amount: Money
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class GivenBackV1:
    """What standing entries took of one payment: the customer's own part, and
    what was taken although it had been paid back, as our loss or their debt."""

    customer: Decimal
    our_loss: Decimal
    owed: Decimal


def _customers_parts(
    db: Session, scope: TenantScope, settlement_id: UUID, *, but: str = ""
) -> list[Any]:
    """(entry, time, currency, places, amount) of the standing refunds of the
    customer's own money: not reversed and not a request to pay credit back."""
    group, effect = models.PostingGroup, models.AllocationEffect
    kept, undone = models.PayBackPosting, aliased(models.PostingGroup)
    return list(
        db.execute(
            select(
                group.id,
                group.occurred_at,
                group.currency,
                group.minor_units,
                func.sum(effect.amount_delta),
            )
            .join(
                effect,
                (effect.tenant_id == group.tenant_id)
                & (effect.posting_group_id == group.id),
            )
            .where(
                group.tenant_id == scope.tenant_id,
                group.group_kind == "refund",
                group.source_ref != but,
                effect.settlement_id == settlement_id,
                effect.effect_kind == "refund",
                ~select(undone.id)
                .where(
                    undone.tenant_id == group.tenant_id,
                    undone.reverses_group_id == group.id,
                )
                .exists(),
                ~select(kept.id)
                .where(
                    kept.tenant_id == group.tenant_id,
                    kept.posting_group_id == group.id,
                )
                .exists(),
            )
            .group_by(group.id, group.occurred_at, group.currency, group.minor_units)
        ).all()
    )


def gone_back(
    db: Session, scope: Scope, settlement_id: UUID, *, but: str = ""
) -> tuple[GoneBackV1, ...]:
    """The standing returns that took money of this payment, one for each, under
    its entry: the customer's part with what was owed or lost beside it. ``but``
    leaves out the return of that key, so that the same press asked again
    answers as before."""
    if not isinstance(scope, TenantScope):
        return ()
    group = models.PostingGroup
    found: dict[UUID, list[Any]] = {
        key: [at, currency, places, total]
        for key, at, currency, places, total in _customers_parts(
            db, scope, settlement_id
        )
    }
    kept = models.PayBackPosting
    for row in pay_back.excess_rows(db, scope, kept.settlement_id == settlement_id):
        if row.return_group_id not in found:
            first = db.get_one(group, row.return_group_id)
            found[first.id] = [
                first.occurred_at,
                first.currency,
                first.minor_units,
                Decimal(0),
            ]
        found[row.return_group_id][3] += Decimal(row.amount)
    if but:
        for key in db.scalars(
            select(group.id).where(
                group.tenant_id == scope.tenant_id, group.source_ref == but
            )
        ):
            found.pop(key, None)
    return tuple(
        GoneBackV1(key, _money(total, currency, places), at)
        for key, (at, currency, places, total) in sorted(
            found.items(), key=lambda one: (one[1][0], str(one[0]))
        )
    )


def given_back_of(db: Session, scope: Scope, settlement_id: UUID) -> GivenBackV1:
    """Standing refunds and money taken back of this payment, reversed ones left
    out: what Payments counts against the payment, once."""
    zero = Decimal(0)
    if not isinstance(scope, TenantScope):
        return GivenBackV1(zero, zero, zero)
    kept = models.PayBackPosting
    excess = pay_back.excess_rows(db, scope, kept.settlement_id == settlement_id)
    return GivenBackV1(
        sum(
            (row[4] for row in _customers_parts(db, scope, settlement_id)),
            zero,
        ),
        sum((Decimal(r.amount) for r in excess if r.what == pay_back.LOSS), zero),
        sum((Decimal(r.amount) for r in excess if r.what == pay_back.OWED), zero),
    )


@dataclass(frozen=True, slots=True)
class ReturnSplit:
    """Money that left the provider or did not come in, against what was paid
    back of the same payment already."""

    #: What the customer's money and invoices still answer for.
    customer: Decimal
    #: (the "asked" step that was sent, what of the rest it answers for)
    from_sent: tuple[tuple[Any, Decimal], ...]
    #: More than the payment held: taken twice.
    twice: Decimal

    @property
    def sent_again(self) -> Decimal:
        return sum((part for _, part in self.from_sent), Decimal(0))


def split_return(
    db: Session,
    scope: Scope,
    payment: Any,
    amount: Decimal,
    out: list[Any],
    *,
    but: str = "",
) -> ReturnSplit:
    """``out``: the "asked" steps of this payment that are sent or with the bank.
    What was sent is never undone, so the customer answers for no more than the
    payment less what was sent and what was taken before."""
    if not isinstance(scope, TenantScope):
        return ReturnSplit(amount, (), Decimal(0))
    before = sum(
        (row[4] for row in _customers_parts(db, scope, payment.id, but=but)),
        Decimal(0),
    )
    sent = sum((Decimal(row.amount) for row in out), Decimal(0))
    customer = min(amount, max(payment.amount - before - sent, Decimal(0)))
    rest = amount - customer
    kept = models.PayBackPosting
    used: dict[UUID, Decimal] = {}
    for row in pay_back.excess_rows(db, scope, kept.settlement_id == payment.id):
        if row.asked_group_id is not None:
            used[row.asked_group_id] = used.get(row.asked_group_id, Decimal(0)) + (
                Decimal(row.amount)
            )
    from_sent: list[tuple[Any, Decimal]] = []
    for row in sorted(out, key=lambda r: str(r.posting_group_id)):
        part = min(
            rest, Decimal(row.amount) - used.get(row.posting_group_id, Decimal(0))
        )
        if part > 0:
            from_sent.append((row, part))
            rest -= part
    return ReturnSplit(customer, tuple(from_sent), rest)


def _post_excess(
    db: Session,
    scope: TenantScope,
    payment: Any,
    split: ReturnSplit,
    *,
    as_loss: bool,
    return_group_id: UUID | None,
    source_ref: str,
    occurred_at: datetime,
    actor_ref: str,
    movement_id: UUID | None = None,
) -> UUID | None:
    """One entry for each part of what was taken although paid back already.
    ``return_group_id``: the customer's entry of the same return; with none, the
    first of these is the return's entry. Returns the return's entry."""
    sent = pay_back.LOSS if as_loss else pay_back.OWED
    parts = [
        (sent, part, row.request_ref, row.posting_group_id)
        for row, part in split.from_sent
    ]
    if split.twice > 0:  # never the customer's debt
        parts.append((pay_back.LOSS, split.twice, source_ref, None))
    for number, (what, part, request_ref, asked) in enumerate(parts):
        group = _post_group(
            db,
            scope=scope,
            account_id=payment.billing_account_id,
            kind="credit_paid_back",
            currency=payment.currency,
            minor_units=payment.minor_units,
            source_ref=(
                source_ref
                if return_group_id is None
                else f"{source_ref}:excess:{number}"
            ),
            occurred_at=occurred_at,
            effects=(),
            projection_hint=ProjectionHint(
                pay_back=PayBackLine(
                    what,
                    part,
                    request_ref,
                    payment.id,
                    asked_group_id=asked,
                    return_group_id=return_group_id,
                )
            ),
        )
        return_group_id = return_group_id or group.id
    lost = sum((part for what, part, *_ in parts if what == pay_back.LOSS), Decimal(0))
    if lost and return_group_id is not None:
        # one record of a loss, in one list, however it was booked
        provider_losses.with_return(
            db,
            scope.tenant_id,
            posting_group_id=return_group_id,
            movement_id=movement_id,
            provider_type=payment.source_system.removeprefix("payments:"),
            reference=payment.source_settlement_key,
            currency=payment.currency,
            amount=lost,
            occurred_at=occurred_at,
            actor_ref=actor_ref,
        )
    return return_group_id


def gone_back_words(
    db: Session, scope: TenantScope, entries: tuple[GoneBackV1, ...]
) -> str:
    return ", ".join(
        f"{one.amount.currency.code} {one.amount.amount:,.2f} on "
        f"{day_words(company_day(db, scope.tenant_id, one.occurred_at))}"
        for one in entries
    )


def day_words(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _refuse_not_beside(
    db: Session,
    scope: Scope,
    settlement_id: UUID,
    source_ref: str,
    beside: tuple[UUID, ...],
) -> None:
    """``beside`` names the earlier entries the person saw; another set means
    this press was not answered against what stands now."""
    standing = gone_back(db, scope, settlement_id, but=source_ref)
    if {one.posting_group_id for one in standing} == set(beside):
        return
    if not standing:
        raise BillingRuleViolation(
            "taken_back_changed", "an earlier entry no longer stands: look again"
        )
    said = gone_back_words(db, cast(TenantScope, scope), standing)
    raise BillingRuleViolation(
        "taken_back_already",
        f"Already taken back of this payment: {said}. "
        "Say whether this is the same one.",
    )


def _undo_excess(
    db: Session,
    scope: TenantScope,
    change: ReversePostingGroupCommand,
    group_id: UUID,
) -> Any:
    """The reversal of one "owed" or "loss" entry, made once."""
    group = models.PostingGroup
    done = db.scalar(
        select(group).where(
            group.tenant_id == scope.tenant_id, group.reverses_group_id == group_id
        )
    )
    if done is not None:
        return done
    original = db.get_one(group, group_id)
    kept = models.PayBackPosting
    of_return = db.scalar(
        select(kept.return_group_id).where(
            kept.tenant_id == scope.tenant_id, kept.posting_group_id == group_id
        )
    )
    if of_return is not None:
        provider_losses.end_with_return(
            db, scope.tenant_id, of_return, change.occurred_at
        )
    return _post_group(
        db,
        scope=scope,
        account_id=original.billing_account_id,
        kind="reversal",
        currency=original.currency,
        minor_units=original.minor_units,
        source_ref=(
            change.source_ref
            if group_id == change.posting_group_id
            else f"{change.source_ref}:{group_id}"
        ),
        occurred_at=change.occurred_at,
        effects=(),
        reverses_group_id=group_id,
    )


#: Told, in the same save, that an entry that stands was undone and recorded
#: again: (db, tenant, settlement, the entry before, the entry now). Whoever
#: keeps the movement behind it writes the new one down.
ON_WORKED_AGAIN: Final[list[Callable[[Session, UUID, UUID, UUID, UUID], None]]] = []


def settlement_of(db: Session, scope: TenantScope, group_id: UUID) -> UUID | None:
    """The payment a return is of."""
    effect, kept = models.AllocationEffect, models.PayBackPosting
    return db.scalar(
        select(effect.settlement_id)
        .where(effect.tenant_id == scope.tenant_id, effect.posting_group_id == group_id)
        .limit(1)
    ) or db.scalar(
        select(kept.settlement_id).where(
            kept.tenant_id == scope.tenant_id, kept.posting_group_id == group_id
        )
    )


def return_failed(
    db: Session,
    scope: Scope,
    return_id: UUID,
    *,
    occurred_at: datetime,
    source_ref: str,
    reason: str,
    actor_ref: str,
    numbering: NumberingProvider,
    may_book_loss: bool = False,
    may_unbook_loss: bool = False,
    verifier: EarmarkCorrectionVerifier | None = None,
) -> Any:
    """The reversal of a return: a refund that failed, money won back, or an
    entry pressed by mistake. Where another return of the same payment stands
    with something owed or lost, each of those is worked out again under the
    account's lock and recorded whole, in the same save. So no loss is left that
    is not one, and nothing is there to spend that the provider holds. Where one
    of them can't be recorded again, the whole press is refused. Returns the
    reversal; the same press again answers with it."""
    if not isinstance(scope, TenantScope):
        return reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(return_id, occurred_at, source_ref),
            actor_ref=actor_ref,
        )
    plane = _models(scope)
    kept, group = models.PayBackPosting, models.PostingGroup
    settlement_id = settlement_of(db, scope, return_id)
    if settlement_id is None:
        raise BillingRuleViolation("not_found", "no such entry")
    passing.lock_for_bounce(db, scope, settlement_id)
    seen = _one(db, scope=scope, model=plane.settlement, row_id=settlement_id)
    _one(
        db,
        scope=scope,
        model=plane.account,
        row_id=seen.billing_account_id,
        lock=True,
    )
    done = db.scalar(
        select(group).where(
            group.tenant_id == scope.tenant_id, group.reverses_group_id == return_id
        )
    )
    if done is not None:
        if done.source_ref == source_ref:
            return done
        raise BillingRuleViolation("reversed_already", "this was reversed already")
    excess = pay_back.excess_rows(db, scope, kept.settlement_id == settlement_id)
    rework = any(row.return_group_id != return_id for row in excess)
    # every loss standing on this payment is taken back below
    if any(row.what == pay_back.LOSS for row in excess) and not may_unbook_loss:
        raise BillingRuleViolation(
            "loss_unbook_not_yours",
            "This also takes back our loss, which needs the right to take a "
            "payout's booking back",
        )
    undone = reverse_refund(
        db,
        scope,
        ReversePostingGroupCommand(return_id, occurred_at, source_ref),
        actor_ref=actor_ref,
    )
    again = [
        one
        for one in gone_back(db, scope, settlement_id)
        if rework and any(row.return_group_id == one.posting_group_id for row in excess)
    ]
    how: list[tuple[GoneBackV1, bool, bool, UUID | None]] = []
    for one in again:
        bounced = (
            db.scalar(
                select(models.BouncedMoney.id)
                .where(
                    models.BouncedMoney.tenant_id == scope.tenant_id,
                    models.BouncedMoney.posting_group_id == one.posting_group_id,
                )
                .limit(1)
            )
            is not None
        )
        lost = any(
            row.what == pay_back.LOSS and row.return_group_id == one.posting_group_id
            for row in excess
        )
        # read before it is undone: the same movement is recorded again
        movement = provider_losses.movement_of(
            db, scope.tenant_id, one.posting_group_id
        )
        how.append((one, bounced, lost, movement))
        reverse_refund(
            db,
            scope,
            ReversePostingGroupCommand(
                one.posting_group_id,
                occurred_at,
                f"{source_ref}:undo:{one.posting_group_id}",
            ),
            actor_ref=actor_ref,
        )
    # nothing is owed or lost on this payment now: what it marked is as before,
    # and what is recorded again below marks it again where that still holds
    if not pay_back.excess_rows(db, scope, kept.settlement_id == settlement_id):
        for told in pay_back.ON_RESTORED:
            told(db, scope.tenant_id, settlement_id)
    # all undone first: each is then answered against those before it
    for one, bounced, lost, movement in how:
        new_id = give_money_back(
            db,
            scope=scope,
            settlement_id=settlement_id,
            amount=one.amount,
            occurred_at=occurred_at,
            source_ref=f"{source_ref}:again:{one.posting_group_id}",
            reason=reason,
            actor_ref=actor_ref,
            numbering=numbering,
            verifier=verifier,
            never_came_in=bounced,
            already_gone=BANK_TOOK if bounced else GAVE_BACK,
            our_loss=lost,
            may_book_loss=may_book_loss,
            movement_id=movement,
        )
        for follow in ON_WORKED_AGAIN:
            follow(db, scope.tenant_id, settlement_id, one.posting_group_id, new_id)
    return undone


#: The words of ``already_gone``: the money left the provider's hands before
#: anybody pressed here.
BANK_TOOK: Final = "bank_took"
GAVE_BACK: Final = "gave_back"


def reverse_refund(
    db: Session, scope: Scope, change: ReversePostingGroupCommand, *, actor_ref: str
) -> Any:
    """The one exact reversal of a refund recorded by mistake. Money of a
    payment that has money set aside is set aside again, and whoever it is set
    aside for is told; refused where nobody here can tell them. Only the payer's
    own entry is reversed, never that of a part: the whole sum is then the
    payer's unused money."""
    plane = _models(scope)
    effect = plane.allocation
    beside_it: list[Any] = []
    if isinstance(scope, TenantScope):
        kept = models.PayBackPosting
        own = db.scalar(
            select(kept).where(
                kept.tenant_id == scope.tenant_id,
                kept.posting_group_id == change.posting_group_id,
                kept.what.in_((pay_back.OWED, pay_back.LOSS)),
            )
        )
        if own is not None and own.return_group_id != change.posting_group_id:
            raise BillingRuleViolation(
                "not_a_refund", "reverse the entry this belongs to"
            )
        beside_it = list(
            db.scalars(
                select(kept).where(
                    kept.tenant_id == scope.tenant_id,
                    kept.return_group_id == change.posting_group_id,
                    kept.posting_group_id != change.posting_group_id,
                )
            )
        )
        if own is not None:  # the return has no entry on the customer's money
            _one(
                db,
                scope=scope,
                model=plane.account,
                row_id=own.billing_account_id,
                lock=True,
            )
            first = _undo_excess(db, scope, change, own.posting_group_id)
            for row in beside_it:
                _undo_excess(db, scope, change, row.posting_group_id)
            return first
    settlements = [
        _one(db, scope=scope, model=plane.settlement, row_id=row)
        for row in db.execute(
            _where_scope(
                select(effect.settlement_id)
                .where(effect.posting_group_id == change.posting_group_id)
                .distinct(),
                scope,
                effect,
            )
        ).scalars()
    ]
    if any(passing.is_part(one) for one in settlements):
        raise BillingRuleViolation(
            "refund_of_a_part",
            "reverse the refund of who paid for this customer instead",
        )
    for settlement in settlements:
        _one(
            db,
            scope=scope,
            model=plane.account,
            row_id=settlement.billing_account_id,
            lock=True,
        )
    claimed = [
        (one.id, claim)
        for one in settlements
        if (claim := claim_on(db, scope, one.id)) is not None
    ]
    if not claimed:
        group = reverse_posting_group(db, scope=scope, command=change)
        for row in beside_it:  # what that return owed or lost goes with it
            _undo_excess(db, scope, change, row.posting_group_id)
        return group
    ((settlement_id, claim_id),) = claimed  # a refund is of one payment
    if not earmarks.ON_PUT_BACK or not isinstance(scope, TenantScope):
        raise BillingRuleViolation(
            "refund_of_set_aside_not_reversed",
            "money of this payment is set aside, so its refund can't be "
            "reversed; record the money as a new payment and set it aside again",
        )
    done = db.scalar(
        _where_scope(
            select(plane.group.id).where(
                plane.group.reverses_group_id == change.posting_group_id
            ),
            scope,
            plane.group,
        ).limit(1)
    )
    group = reverse_on_claim(db, scope, claim_id, change, actor_ref=actor_ref)
    for row in beside_it:
        _undo_excess(db, scope, change, row.posting_group_id)
    if done is None:  # told once: a repeat of the reversal says nothing again
        for tell in earmarks.ON_PUT_BACK:
            tell(
                db,
                scope.tenant_id,
                settlement_id,
                change.posting_group_id,
                group.id,
            )
    return group


def give_money_back(
    db: Session,
    *,
    scope: Scope,
    settlement_id: UUID,
    amount: Money,
    occurred_at: datetime,
    source_ref: str,
    reason: str,
    actor_ref: str,
    numbering: NumberingProvider,
    divided: Mapping[UUID, Money] | None = None,
    never_came_in: bool = False,
    verifier: EarmarkCorrectionVerifier | None = None,
    may_free_set_aside: bool = False,
    of_order: tuple[str, str, str] | None = None,
    unused_only: bool = False,
    to_be_paid: PayBackLine | None = None,
    of_a_part: bool = False,
    already_gone: str = "",
    beside: tuple[UUID, ...] | None = None,
    our_loss: bool = False,
    may_book_loss: bool = False,
    movement_id: UUID | None = None,
) -> UUID:
    """Refund part or all of one payment's money. Free unused money goes first;
    the shortage is taken from the invoices this payment pays, ``divided`` by the
    person, otherwise newest first. Money set aside goes last and only with
    ``may_free_set_aside``; without it the refund is refused. A refund of
    ``of_order``'s own money, set aside for that order only, needs no such right
    and takes it as unused money. For a prepaid customer each is credited by
    what left it, so it stays at nothing open. ``never_came_in`` is a payment that
    bounced or the provider took back: its used days are always charged.

    ``already_gone`` says the money has left the provider's hands already
    ("bank_took" with ``never_came_in``, "gave_back" without): asked pay-backs
    give way only where the unused money is not enough, what was passed on for
    others comes back only as far as the payer's own money is short, holds give
    way, and the person who records it sends the messages. ``beside`` are the ids
    of the earlier entries the person saw (``gone_back``); it is refused while
    others stand.

    Money that did not come in or left the provider never undoes what was sent
    back or is with the bank. What is then above the customer's part is our loss
    for a prepaid customer (``our_loss``, else refused), the customer's debt on
    "to be paid back" for one who pays after use (or our loss, ticked), and our
    loss where more is taken than the payment held. No VAT, no invoice.
    ``may_book_loss``: the person may book a loss at a provider. Returns the
    return's posting id: the customer's entry, else the first owed or lost."""
    if already_gone not in ("", BANK_TOOK, GAVE_BACK) or (
        already_gone and (already_gone == BANK_TOOK) != never_came_in
    ):
        raise BillingRuleViolation("already_gone_wrong", "that is not how it left")
    if already_gone and (of_order or unused_only or to_be_paid):
        raise BillingRuleViolation("already_gone_wrong", "that is not how it left")
    plane = _models(scope)
    seen = _one(db, scope=scope, model=plane.settlement, row_id=settlement_id)
    if passing.is_part(seen) and not of_a_part:
        raise BillingRuleViolation(
            "part_of_anothers", "this money goes back to whoever paid it"
        )
    # every account it may touch, a voluntary return's too, in one order
    if (never_came_in or already_gone) and not of_a_part:
        passing.lock_for_bounce(db, scope, settlement_id)
    _one(
        db,
        scope=scope,
        model=plane.account,
        row_id=seen.billing_account_id,
        lock=True,
    )

    def operation(session: Session) -> dict[str, object]:
        if beside is not None:
            _refuse_not_beside(session, scope, seen.id, source_ref, beside)
        if never_came_in and not of_a_part and not already_gone:
            passing.take_back_for_bounce(
                session,
                scope,
                seen.id,
                occurred_at=occurred_at,
                source_ref=source_ref,
                reason=reason,
                actor_ref=actor_ref,
                numbering=numbering,
                verifier=verifier,
            )
        money = amount
        _require_same_money(money, _money(seen.amount, seen.currency, seen.minor_units))
        split = ReturnSplit(money.amount, (), Decimal(0))
        as_loss = False
        left_us = (never_came_in or bool(already_gone)) and not of_a_part
        # credit asked back from this payment and not sent is not owed, but only
        # where the unused money is not enough
        if left_us and money.amount > seen.amount - _settlement_used(
            session, scope=scope, settlement_id=seen.id
        ):
            out = pay_back.withdraw_for_bounce(
                session, scope, settlement_id=seen.id, at=occurred_at
            )
            split = split_return(
                session, scope, seen, money.amount, out, but=source_ref
            )
            if split.customer < money.amount:
                prepaid = _is_prepaid(
                    session,
                    scope=scope,
                    account_id=seen.billing_account_id,
                    at=occurred_at,
                )
                if (split.twice > 0 or prepaid) and not our_loss:
                    raise BillingRuleViolation(
                        "loss_not_said",
                        "More would be taken than this payment still holds: "
                        "count it as our loss, or record nothing",
                    )
                as_loss = our_loss or prepaid
                if (as_loss or split.twice > 0) and not may_book_loss:
                    raise BillingRuleViolation(
                        "loss_not_yours",
                        "Counting it as our loss needs the right to book a payout",
                    )
                money = _money(split.customer, seen.currency, seen.minor_units)
        if already_gone and not of_a_part:
            own = (
                seen.amount
                - _settlement_used(session, scope=scope, settlement_id=seen.id)
                + sum(
                    (x for _, x in _paying(session, scope, settlement_id=seen.id)),
                    Decimal(0),
                )
            )
            if money.amount > own:
                passing.take_back_missing(
                    session,
                    scope,
                    seen.id,
                    money.amount - own,
                    already_gone=already_gone,
                    occurred_at=occurred_at,
                    source_ref=source_ref,
                    reason=reason,
                    actor_ref=actor_ref,
                    numbering=numbering,
                    verifier=verifier,
                )
        if money.amount <= 0:  # nothing of the customer's own money moves
            first = _post_excess(
                session,
                scope,
                seen,
                split,
                as_loss=as_loss,
                return_group_id=None,
                source_ref=source_ref,
                occurred_at=occurred_at,
                actor_ref=actor_ref,
                movement_id=movement_id,
            )
            if never_came_in:
                _record_bounce(
                    session,
                    scope,
                    seen,
                    amount,
                    [],
                    at=occurred_at,
                    posting_group_id=first,
                )
                for follow in AFTER_BOUNCE:
                    follow(session, scope.tenant_id, seen.billing_account_id)
            return {"posting_group_id": str(first)}
        unused = seen.amount - _settlement_used(
            session, scope=scope, settlement_id=seen.id
        )
        paying = _paying(session, scope, settlement_id=seen.id)
        claim_id = claim_on(session, scope, seen.id)
        # an owner giving back its own money knows it already
        set_aside_for = (
            targets_of_claim(session, scope, claim_id)
            if claim_id is not None and (never_came_in or of_order is None)
            else ()
        )
        if (
            unused_only
            and of_order is not None
            and (
                claim_id is None
                or not any(
                    (t.source_system, t.source_kind, t.source_fact_id) == of_order
                    for t in targets_of_claim(session, scope, claim_id)
                )
            )
        ):
            raise BillingRuleViolation(
                "refund_not_of_order", "this payment was not taken for this order"
            )
        # The order's own deposit is as free as unused money.
        held = (
            Decimal(0)
            if claim_id is None or _all_for(session, scope, claim_id, of_order)
            else held_of_claim(session, scope, claim_id)
        )
        shortage = max(money.amount - (unused - held), Decimal(0))
        # nothing says which of two would lose what: nothing is told twice
        if len(set_aside_for) > 1 and money.amount > unused - held:
            raise BillingRuleViolation(
                "set_aside_for_two",
                "This payment is set aside for more than one thing. Release "
                "that money first, or take back only what is free of it.",
            )
        if held > 0:
            loses = deposit_lost_by_refund(
                session, scope=scope, settlement_id=seen.id, amount=money
            )
            if loses is not None and not may_free_set_aside:
                named = ", ".join(f"{kind} {ident}" for kind, ident in loses.targets)
                raise BillingRuleViolation(
                    "refund_needs_set_aside",
                    f"only {loses.free.amount} {seen.currency} is free; the rest is "
                    f"set aside for {named or 'an order'} and giving it back needs "
                    "the right to free set-aside money",
                )
            shortage = min(shortage, sum((left for _, left in paying), Decimal(0)))
        if unused_only and shortage > 0:
            raise BillingRuleViolation(
                "refund_uses_invoices",
                f"{shortage} {seen.currency} of this pays invoices; giving that "
                "back needs a credit note",
            )
        taken: list[tuple[Any, Decimal]] = []
        if divided:
            if sum((m.amount for m in divided.values()), Decimal(0)) != shortage:
                raise BillingRuleViolation(
                    "refund_division_mismatch",
                    "the division must add up to what unused money does not cover",
                )
            for invoice_id, part in divided.items():
                taken += _take_back(
                    session,
                    scope,
                    [x for x in paying if x[0].document_id == invoice_id],
                    part.amount,
                    occurred_at=occurred_at,
                    source_ref=source_ref,
                    actor_ref=actor_ref,
                    verifier=verifier,
                )
        elif shortage > 0:
            taken = _take_back(
                session,
                scope,
                paying,
                shortage,
                occurred_at=occurred_at,
                source_ref=source_ref,
                actor_ref=actor_ref,
                verifier=verifier,
            )
        credited: list[tuple[UUID, UUID | None, Decimal]] = []
        if _is_prepaid(
            session,
            scope=scope,
            account_id=seen.billing_account_id,
            at=occurred_at,
        ):
            left: dict[UUID, Decimal] = {}
            for row, part in taken:
                left[row.document_id] = left.get(row.document_id, Decimal(0)) + part
            for invoice_id, part_sum in left.items():
                invoice = _one(
                    session,
                    scope=scope,
                    model=plane.document,
                    row_id=invoice_id,
                    lock=True,
                )
                # A claim ends only when all the money paid on it goes back.
                claimed = _end_waiting_claims(
                    session,
                    scope,
                    invoice,
                    whole=not _paying(session, scope, document_id=invoice.id),
                    source_ref=source_ref,
                    actor_ref=actor_ref,
                    occurred_at=occurred_at,
                )
                owed_back = _money(
                    part_sum + claimed, invoice.currency, invoice.minor_units
                )
                note_id: UUID | None = None
                # money already gone while nothing keeps the tax register: the
                # paid time is taken back now, the credit note by its job
                waits = never_came_in and credit_waits.kept(
                    session,
                    scope=scope,
                    invoice=invoice,
                    amount=owed_back.amount,
                    reason=reason,
                    source_ref=f"{source_ref}:credit:{invoice.id}",
                    at=occurred_at,
                )
                if already_gone == GAVE_BACK and tax_back.register_missing(
                    session, scope, invoice
                ):
                    # it never waits: said now, or recorded once tax is on
                    raise BillingRuleViolation(
                        "tax_off",
                        "Tax is switched off, so nothing keeps the tax register: "
                        "the credit note can't be written and nothing is recorded",
                    )
                if not waits:
                    note_id = _issue(
                        session,
                        scope,
                        invoice,
                        owed_back,
                        reason=reason,
                        actor_ref=actor_ref,
                        correlation_id=f"{source_ref}:credit:{invoice.id}",
                        occurred_at=occurred_at,
                        numbering=numbering,
                    )
                    open_left = _document_outstanding(
                        session, scope=scope, document=invoice
                    )
                    if open_left != 0:
                        raise BillingRuleViolation(
                            "prepaid_would_owe",
                            "a prepaid customer's invoice would be left open",
                        )
                if never_came_in and _must_wait(session, scope, invoice):
                    session.add(
                        models.PaidTimeWait(
                            tenant_id=invoice.tenant_id,
                            billing_account_id=invoice.billing_account_id,
                            document_id=invoice.id,
                            source_ref=source_ref,
                            recorded_at=occurred_at,
                        )
                    )
                    session.flush()
                else:
                    _record_paid_time(
                        session,
                        scope,
                        invoice,
                        at=occurred_at,
                        never_came_in=never_came_in,
                        source_ref=source_ref,
                    )
                credited.append((invoice_id, note_id, part_sum))
        if (
            never_came_in
            and not already_gone
            and taken
            and isinstance(scope, TenantScope)
            and not _is_prepaid(
                session,
                scope=scope,
                account_id=seen.billing_account_id,
                at=occurred_at,
            )
            and _chosen(session, scope, TELL_PAYS_LATER)
        ):
            _tell_pays_later(session, scope, seen, money, taken)
        if (
            to_be_paid is not None
            and of_order is None
            and claim_on(session, scope, seen.id) is not None
        ):
            raise BillingRuleViolation(
                "pay_back_set_aside", "money once set aside is not paid back"
            )
        refund = RefundCommand(
            settlement_id=seen.id,
            amount=money,
            occurred_at=occurred_at,
            source_ref=source_ref,
        )
        claim_id = claim_on(session, scope, seen.id)
        if never_came_in or already_gone:
            # the money is gone already: holds give way, and only as many as must
            free_of_payment = seen.amount - _settlement_used(
                session, scope=scope, settlement_id=seen.id
            )
            if claim_id is not None:
                free_of_payment -= held_of_claim(session, scope, claim_id)
            holds.let_go_for_shortage(
                session,
                scope,
                seen.billing_account_id,
                # a part was nobody's free money: no hold gives way for it
                Decimal(0)
                if passing.is_part(seen)
                else max(min(money.amount, free_of_payment), Decimal(0)),
            )
        group = (
            refund_settlement(
                session, scope=scope, command=refund, _pay_back=to_be_paid
            )
            if claim_id is None
            else _correction(
                session,
                scope,
                claim_id,
                refund,
                actor_ref=actor_ref,
                verifier=verifier,
                pay_back_line=to_be_paid,
            )
        )
        # the bounce hangs on exactly this entry, so that reversing it undoes it
        if never_came_in and isinstance(scope, TenantScope):
            _record_bounce(
                session,
                scope,
                seen,
                money,
                credited,
                at=occurred_at,
                posting_group_id=group.id,
            )
        if money.amount < amount.amount:
            _post_excess(
                session,
                scope,
                seen,
                split,
                as_loss=as_loss,
                return_group_id=group.id,
                source_ref=source_ref,
                occurred_at=occurred_at,
                actor_ref=actor_ref,
                movement_id=movement_id,
            )
        # what the order's money and invoices lost: never the free money,
        # also where it did not come in
        gone = max(money.amount - (unused - held), Decimal(0))
        if set_aside_for and gone > 0 and isinstance(scope, TenantScope):
            (t,) = set_aside_for  # two are refused above
            part = min(t.amount, Money.of(gone, t.amount.currency))
            lost = ((t.source_system, t.source_kind, t.source_fact_id, part, t.amount),)
            for tell in ON_TAKEN_BACK:
                tell(session, scope.tenant_id, seen.id, lost, group.id)
        if never_came_in and isinstance(scope, TenantScope):
            for follow in AFTER_BOUNCE:
                follow(session, scope.tenant_id, seen.billing_account_id)
        return {"posting_group_id": str(group.id)}

    outcome = _idempotent(
        db,
        scope=scope,
        operation_scope="billing.settlement.money_back",
        key=source_ref,
        fingerprint=fingerprint_of(
            {
                "settlement_id": settlement_id,
                "amount": amount.amount,
                "divided": {str(k): v.amount for k, v in (divided or {}).items()},
                "never_came_in": never_came_in,
            }
            | ({"already_gone": already_gone} if already_gone else {})
            | ({"our_loss": True} if our_loss else {})
            | ({"movement_id": str(movement_id)} if movement_id else {})
        ),
        operation=operation,
    )
    return UUID(str(outcome.result["posting_group_id"]))


__all__ = [
    "BANK_TOOK",
    "GAVE_BACK",
    "ON_WORKED_AGAIN",
    "CreditAmounts",
    "GivenBackV1",
    "GoneBackV1",
    "ReturnSplit",
    "given_back_of",
    "gone_back",
    "return_failed",
    "settlement_of",
    "split_return",
    "reverse_refund",
    "credit_amounts",
    "credit_invoice",
    "give_money_back",
    "paid_time",
    "record_waiting_paid_time",
]
