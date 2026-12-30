"""Tax somebody charged us, put in the register and taken back.

A supplier's bill says its own tax: it is not worked out here. What goes in the
register is the part that may be deducted, at the share the rate in force says;
the rest is cost, and whoever books the bill books it as cost. Called by the
module that books the bill, in the same save, and nothing is posted here.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_tax import service
from dotmac_tax._policy_queries import list_tax_rule_history
from dotmac_tax._policy_query_contracts import ListTaxRuleHistoryV1
from dotmac_tax.charged_signs import RELEASED, counts_the_other_way, taking_back
from dotmac_tax.models import (
    StatutoryReportDefinition,
    TaxDetermination,
    TaxDeterminationLine,
    TaxDeterminationSet,
    TaxFilingObligation,
    TaxRule,
)
from dotmac_tax.settings import CHARGED_OVER

_VERSION: Final = "1"
_TAKEN: Final = "taken_back"
#: A taking back that was itself undone.
_AGAIN: Final = "counts_again"
_FILED: Final = ("filed", "accepted", "closed")


@dataclass(frozen=True, slots=True)
class ChargedTax:
    """What one line of somebody's bill to us says. ``source_ref`` names the
    line for good, as in ``payables.supplier_bill_line:<id>``."""

    source_ref: str
    tax_code_id: UUID
    day: date
    base: Money
    tax: Money
    evidence_ref: str
    counterparty_ref: str | None = None
    #: The day whose rate holds, where it is not ``day``: tax that waited is
    #: claimed on the day it is paid, at the rate of the bill's day.
    rate_day: date | None = None
    #: A part of a line whose whole tax was checked against its rate when the
    #: bill was booked: rounding of the part refuses nothing.
    accepted: bool = False


def _rule(db: Session, tenant_id: UUID, code_id: UUID, on: date):
    """The rate in force for tax charged to us: exactly one share and one
    deductible part, or a refusal."""
    found = []
    cursor = None
    while True:
        page = list_tax_rule_history(
            db,
            tenant_id=tenant_id,
            request=ListTaxRuleHistoryV1(tax_code_id=code_id, cursor=cursor),
        )
        for entry in page.items:
            rule, over = entry.rule, entry.supersession
            if (
                rule.transaction_side == "input"
                and rule.calculation_method == "percentage"
                and not rule.inclusive
                and rule.rate is not None
                and rule.effective_from <= on
                and (rule.effective_to is None or on <= rule.effective_to)
                and (over is None or on < over.effective_from)
            ):
                found.append(rule)
        cursor = page.next_cursor
        if cursor is None:
            break
    if len({(r.rate, r.recoverable_rate) for r in found}) != 1:
        raise service.Refused(
            "this tax needs one published rate for purchases on that day"
        )
    return found[0]


def _share(rule, tax: Money) -> Money:
    exponent = Decimal(1).scaleb(-tax.currency.minor_units)
    part = (tax.amount * rule.recoverable_rate).quantize(exponent, ROUND_HALF_UP)
    return Money.of(part, tax.currency)


def deductible(
    db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date, tax: Money
) -> Money:
    """The part of ``tax`` that may be deducted; the rest is cost."""
    return _share(_rule(db, tenant_id, tax_code_id, day), tax)


def _seal(db: Session, row: TaxDeterminationSet) -> None:
    db.add(row)
    db.flush()
    row.result_fingerprint = service._result_content_fingerprint(row)
    row.result_seal_state = "sealed"
    db.flush()


def _found(db: Session, tenant_id: UUID, source_ref: str, version: str):
    return db.scalar(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.source_ref == source_ref,
            TaxDeterminationSet.source_version == version,
        )
    )


def record_charged(
    db: Session, *, tenant_id: UUID, charged: ChargedTax, now: datetime
) -> Money:
    """Put a bill line's tax in the register. Returns what may be deducted;
    nothing is recorded when that is nothing. The same line twice is once."""
    said = charged.tax
    if said.amount < 0 or charged.base.currency != said.currency:
        raise service.Refused("the tax and what it is charged on differ")
    code = service._code(db, tenant_id, charged.tax_code_id)
    jurisdiction = service._jurisdiction(db, tenant_id, code.jurisdiction_id)
    if said.currency.code != jurisdiction.currency_code:
        raise service.Refused(
            f"tax of this kind is registered in {jurisdiction.currency_code}"
        )
    rule = _rule(db, tenant_id, code.id, charged.rate_day or charged.day)
    part = _share(rule, said)
    fingerprint = hashlib.sha256(
        "|".join(
            (
                str(code.id),
                charged.day.isoformat(),
                f"{charged.base.amount:f}",
                f"{said.amount:f}",
            )
        ).encode()
    ).hexdigest()
    already = _found(db, tenant_id, charged.source_ref, _VERSION)
    if already is not None:
        if already.source_fingerprint != fingerprint:
            raise service.RefusedConflict("this line is registered with other figures")
        # a part taken back leaves the name in use; all of it does not
        gone = _found(db, tenant_id, charged.source_ref, _TAKEN) is not None
        if gone or not any(any(v) for v in _left(db, already).values()):
            raise service.RefusedConflict("taken back: this line needs a new name")
        return part
    # more than the rate gives would be claimed back without ground
    expected = charged.base.amount * rule.rate
    over = Decimal(resolve(db, CHARGED_OVER, tenant_id=tenant_id))
    if not charged.accepted and said.amount - expected > over:
        raise service.Refused("the tax is more than its rate gives")
    if part.amount <= 0:
        return part
    set_id, component_id = uuid4(), uuid4()
    shared = {
        "tenant_id": tenant_id,
        "jurisdiction_id": jurisdiction.id,
        "occurred_on": charged.day,
        "fact_kind": rule.fact_kind,
        "recognition_basis_code": rule.recognition_basis_code,
        "transaction_side": "input",
        "currency_code": jurisdiction.currency_code,
        "minor_units": jurisdiction.minor_units,
        "source_ref": charged.source_ref,
        "source_version": _VERSION,
        "source_fingerprint": fingerprint,
        "evidence_ref": charged.evidence_ref,
        "counterparty_ref": charged.counterparty_ref,
        "determined_at": now,
    }
    component = TaxDetermination(
        id=component_id,
        determination_set_id=set_id,
        component_sequence=rule.calculation_sequence,
        tax_code_id=code.id,
        rule_id=rule.id,
        rule_version=rule.version,
        treatment_code=rule.treatment_code,
        calculation_base_code=rule.calculation_base_code,
        inclusive=False,
        base_amount=charged.base.amount,
        tax_amount=part.amount,
        recoverable_amount=part.amount,
        non_recoverable_amount=Decimal(0),
        **shared,
    )
    component.lines.append(
        TaxDeterminationLine(
            id=uuid4(),
            tenant_id=tenant_id,
            determination_id=component_id,
            sequence=1,
            taxable_amount=charged.base.amount,
            rate=rule.rate,
            tax_amount=part.amount,
        )
    )
    row = TaxDeterminationSet(
        id=set_id,
        source_amount=charged.base.amount,
        net_amount=charged.base.amount,
        tax_amount=part.amount,
        gross_amount=charged.base.amount + part.amount,
        result_seal_state="building",
        contract_version=1,
        **shared,
    )
    row.components.append(component)
    _seal(db, row)
    return part


_SET_FIELDS: Final = (
    "jurisdiction_id",
    "fact_kind",
    "recognition_basis_code",
    "transaction_side",
    "currency_code",
    "minor_units",
    "source_ref",
    "source_fingerprint",
    "evidence_ref",
    "counterparty_ref",
)
_COMPONENT_FIELDS: Final = (
    "component_sequence",
    "tax_code_id",
    "rule_id",
    "rule_version",
    "treatment_code",
    "inclusive",
)


@dataclass(frozen=True, slots=True)
class TakenPart:
    """What a credit note takes off one tax of one sale."""

    tax_code_id: UUID
    base: Money
    tax: Money


def _mirror(
    db: Session,
    first: TaxDeterminationSet,
    *,
    version: str,
    day: date,
    now: datetime,
    amounts: dict[UUID, tuple[Decimal, Decimal, Decimal]],
    other_way: bool = True,
    fingerprint: str = "",
) -> None:
    """A second entry of ``first``, counted the other way (or, where a taking
    back is undone, the same way again): per tax its base, tax and deductible
    part."""
    set_id = uuid4()
    shared = {name: getattr(first, name) for name in _SET_FIELDS}
    shared |= {
        "tenant_id": first.tenant_id,
        "occurred_on": day,
        "source_version": version,
        "determined_at": now,
    }
    if fingerprint:
        shared["source_fingerprint"] = fingerprint
    # several taxes of one sale stand on the same money: it is counted once
    base = max(item[0] for item in amounts.values())
    tax = sum((item[1] for item in amounts.values()), Decimal(0))
    row = TaxDeterminationSet(
        id=set_id,
        takes_back_id=first.id if other_way else None,
        source_amount=base,
        net_amount=base,
        tax_amount=tax,
        gross_amount=base + tax,
        result_seal_state="building",
        contract_version=1,
        **shared,
    )
    for old in first.components:
        if old.tax_code_id not in amounts:
            continue
        taken_base, taken, part = amounts[old.tax_code_id]
        component_id = uuid4()
        component = TaxDetermination(
            id=component_id,
            determination_set_id=set_id,
            calculation_base_code="source_amount",
            base_amount=taken_base,
            tax_amount=taken,
            recoverable_amount=part,
            non_recoverable_amount=taken - part,
            **{name: getattr(old, name) for name in _COMPONENT_FIELDS},
            **shared,
        )
        component.lines.append(
            TaxDeterminationLine(
                id=uuid4(),
                tenant_id=first.tenant_id,
                determination_id=component_id,
                sequence=1,
                taxable_amount=taken_base,
                rate=old.lines[0].rate,
                tax_amount=taken,
            )
        )
        row.components.append(component)
    _seal(db, row)


def _earlier(db: Session, first: TaxDeterminationSet) -> list[TaxDeterminationSet]:
    """What has been taken off this entry and still counts."""
    taken = db.scalars(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == first.tenant_id,
            TaxDeterminationSet.takes_back_id == first.id,
        )
    ).all()
    # a credit note that was itself voided no longer takes anything
    undone = set(
        db.scalars(
            select(TaxDeterminationSet.source_version).where(
                TaxDeterminationSet.tenant_id == first.tenant_id,
                TaxDeterminationSet.source_ref == first.source_ref,
                TaxDeterminationSet.source_version.startswith(f"{_AGAIN}:"),
            )
        )
    )
    return [done for done in taken if _again(done.source_version) not in undone]


def _left(
    db: Session, first: TaxDeterminationSet
) -> dict[UUID, tuple[Decimal, Decimal, Decimal]]:
    """Per tax of this entry: the base, tax and deductible part still there."""
    earlier = _earlier(db, first)
    out = {}
    for old in first.components:
        left = [old.base_amount, old.tax_amount, old.recoverable_amount]
        for done in earlier:
            for c in done.components:
                if c.tax_code_id == old.tax_code_id:
                    left[0] -= c.base_amount
                    left[1] -= c.tax_amount
                    left[2] -= c.recoverable_amount
        out[old.tax_code_id] = (left[0], left[1], left[2])
    return out


def _first_locked(
    db: Session, tenant_id: UUID, source_ref: str
) -> TaxDeterminationSet | None:
    return db.scalar(
        select(TaxDeterminationSet)
        .where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.source_ref == source_ref,
            TaxDeterminationSet.source_version == _VERSION,
        )
        .with_for_update()
    )


def take_back_charged(
    db: Session,
    *,
    tenant_id: UUID,
    source_ref: str,
    day: date,
    now: datetime,
    once_ref: str = "",
) -> None:
    """The booking is reversed: a second entry, dated ``day``, that every figure
    counts the other way, of whatever is still there. Nothing where nothing was
    registered or nothing is left; once only."""
    first = _first_locked(db, tenant_id, source_ref)
    if first is None or _found(db, tenant_id, source_ref, _TAKEN) is not None:
        return
    # ``once_ref``: a taking back that ``count_charged_again`` can undo
    version = f"{_TAKEN}:{first.source_version}:{once_ref}" if once_ref else _TAKEN
    if once_ref and _found(db, tenant_id, source_ref, version) is not None:
        return
    left = {code: v for code, v in _left(db, first).items() if any(v)}
    if left:
        _mirror(db, first, version=version, day=day, now=now, amounts=left)


def take_back_charged_part(
    db: Session,
    *,
    tenant_id: UUID,
    source_ref: str,
    once_ref: str,
    day: date,
    base: Money,
    tax: Money,
    now: datetime,
) -> Money:
    """A supplier's credit note takes a part of one booked line out, dated its
    own day. ``base`` and ``tax`` are the note's own figures; returns the
    deductible part of that tax, by the rule the line was registered under,
    which is what the caller books on the tax account. Nothing registered:
    nothing taken. The same ``once_ref`` again is once; with other figures it
    is refused."""
    nothing = Money.of(Decimal(0), tax.currency)
    first = _first_locked(db, tenant_id, source_ref)
    if first is None:
        return nothing
    if first.transaction_side != "input":
        raise service.Refused("this is not tax that was charged to us")
    if base.currency.code != first.currency_code or tax.currency != base.currency:
        raise service.Refused("it was registered in another currency")
    if base.amount < 0 or tax.amount < 0:
        raise service.Refused("what is taken back is not below nothing")
    if day < first.occurred_on:
        raise service.Refused("it can't be taken back before its day")
    version = f"{_TAKEN}:{first.source_version}:{once_ref}"
    if not once_ref or len(version) > 100:
        raise service.Refused("say which document takes it back")
    said = hashlib.sha256(f"{base.amount:f}|{tax.amount:f}".encode()).hexdigest()
    done = _found(db, tenant_id, source_ref, version)
    if done is not None:
        if done.source_fingerprint != said:
            raise service.RefusedConflict("this document took back other figures")
        return Money.of(done.tax_amount, tax.currency)
    (old,) = first.components
    left_base, _, left_share = _left(db, first)[old.tax_code_id]
    if base.amount > left_base:
        raise service.Refused("more than is left of what was charged")
    rule = db.get(TaxRule, old.rule_id)
    share = min(_share(rule, tax).amount, left_share)
    unit = Decimal(1).scaleb(-tax.currency.minor_units)
    # the last part also takes what rounding left, never tax it doesn't say
    if base.amount == left_base and left_share - share <= unit:
        share = left_share
    if share <= 0:
        return nothing
    _mirror(
        db,
        first,
        version=version,
        day=day,
        now=now,
        amounts={old.tax_code_id: (base.amount, share, share)},
        fingerprint=said,
    )
    return Money.of(share, tax.currency)


def take_back_withheld(
    db: Session,
    *,
    tenant_id: UUID,
    source_ref: str,
    once_ref: str,
    day: date,
    tax: Money,
    now: datetime,
) -> None:
    """Part of what was withheld is given back: ``tax`` of it stops counting,
    with the same share of its base, dated ``day``. Once per ``once_ref``;
    ``count_charged_again`` undoes it. Nothing where nothing was registered."""
    first = _first_locked(db, tenant_id, source_ref)
    if first is None or tax.amount <= 0:
        return
    if first.transaction_side != "withholding":
        raise service.Refused("this is not tax that was withheld")
    version = f"{_TAKEN}:{first.source_version}:{once_ref}"
    if not once_ref or len(version) > 100:
        raise service.Refused("say which document takes it back")
    if _found(db, tenant_id, source_ref, version) is not None:
        return
    left = {code: v for code, v in _left(db, first).items() if v[1] > 0}
    total = sum((v[1] for v in left.values()), Decimal(0))
    if tax.amount > total:
        raise service.Refused("more than is left of what was withheld")
    unit = Decimal(1).scaleb(-tax.currency.minor_units)
    amounts, rest = {}, tax.amount
    for number, (code, (base, held, share)) in enumerate(sorted(left.items()), 1):
        taken = (
            rest
            if number == len(left)
            else (tax.amount * held / total).quantize(unit, ROUND_HALF_UP)
        )
        rest -= taken
        amounts[code] = (
            (base * taken / held).quantize(unit, ROUND_HALF_UP),
            taken,
            (share * taken / held).quantize(unit, ROUND_HALF_UP),
        )
    _mirror(db, first, version=version, day=day, now=now, amounts=amounts)


def first_unfiled_day(
    db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date
) -> date:
    """``day``, or the first day after it that no filed return of this tax
    covers."""
    code = service._code(db, tenant_id, tax_code_id)
    rows = db.execute(
        select(TaxFilingObligation, StatutoryReportDefinition)
        .join(
            StatutoryReportDefinition,
            StatutoryReportDefinition.id == TaxFilingObligation.definition_id,
        )
        .where(
            TaxFilingObligation.tenant_id == tenant_id,
            StatutoryReportDefinition.jurisdiction_id == code.jurisdiction_id,
            TaxFilingObligation.status.in_(_FILED),
            TaxFilingObligation.period_end >= day,
        )
        .order_by(TaxFilingObligation.period_start)
    ).all()
    for period, definition in rows:
        if period.period_start <= day and any(
            box.tax_code_id == tax_code_id for box in definition.boxes
        ):
            day = max(day, period.period_end + timedelta(days=1))
    return day


def hold_periods(db: Session, *, tenant_id: UUID) -> None:
    """Every filing period of the company, held until the save ends. A save that
    will book on the ledger and then claim tax holds them before its first
    booking: filing holds its period and then books on the same accounts, so
    the other order stops one of the two."""
    db.execute(
        select(TaxFilingObligation.id)
        .where(TaxFilingObligation.tenant_id == tenant_id)
        .order_by(TaxFilingObligation.id)
        .with_for_update()
    ).all()


def held_unfiled_day(
    db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date
) -> date:
    """``first_unfiled_day`` for a claim made in this save. The periods it could
    fall in are held until the save ends, and the one it falls in is touched: a
    return being filed at the same moment is waited for, or waits and sees the
    claim."""
    periods = db.scalars(
        select(TaxFilingObligation)
        .where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.period_end >= day,
        )
        .order_by(TaxFilingObligation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    day = first_unfiled_day(db, tenant_id=tenant_id, tax_code_id=tax_code_id, day=day)
    for period in periods:
        if period.status not in _FILED and (
            period.period_start <= day <= period.period_end
        ):
            flag_modified(period, "status")
    db.flush()
    return day


@dataclass(frozen=True, slots=True)
class Standing:
    """What one booked line of tax charged to us still has in the register."""

    day: date
    base: Money
    tax: Money


def charged_standing(
    db: Session, *, tenant_id: UUID, source_ref: str
) -> Standing | None:
    """None where the line was never registered."""
    first = _found(db, tenant_id, source_ref, _VERSION)
    if first is None:
        return None
    left = _left(db, first).values()
    money = currency(first.currency_code)
    return Standing(
        day=first.occurred_on,
        base=Money.of(sum((x[0] for x in left), Decimal(0)), money),
        tax=Money.of(sum((x[2] for x in left), Decimal(0)), money),
    )


def count_charged_again(
    db: Session,
    *,
    tenant_id: UUID,
    source_ref: str,
    once_ref: str,
    day: date,
    now: datetime,
    was_unpaid: bool = False,
) -> None:
    """The supplier's credit ``once_ref`` was itself reversed. ``was_unpaid``: see
    ``count_again``."""
    first = _found(db, tenant_id, source_ref, _VERSION)
    if first is not None:
        count_again(
            db,
            tenant_id=tenant_id,
            determination_set_id=first.id,
            once_ref=once_ref,
            day=day,
            now=now,
            was_unpaid=was_unpaid,
        )


def _again(taken_version: str) -> str:
    return _AGAIN + taken_version.removeprefix(_TAKEN)


def count_again(
    db: Session,
    *,
    tenant_id: UUID,
    determination_set_id: UUID,
    once_ref: str,
    day: date,
    now: datetime,
    was_unpaid: bool = False,
) -> None:
    """The credit note ``once_ref`` was itself voided: what it took off this
    sale counts again, dated ``day``. Once; nothing where it took nothing.

    ``was_unpaid``: ``once_ref`` is no document. The tax was worked out for a
    planned day and taken out on that same day, because the money hadn't left.
    It may have left earlier, so ``day`` may be earlier: the two entries of the
    planned day are nothing together, and no month gets a minus."""
    first = db.scalar(
        select(TaxDeterminationSet)
        .where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.id == determination_set_id,
        )
        .with_for_update()
    )
    if first is None:
        raise service.Refused("this sale is not in the tax register")
    version = f"{_TAKEN}:{first.source_version}:{once_ref}"
    taken = _found(db, tenant_id, first.source_ref, version)
    back = _again(version)
    if taken is None or _found(db, tenant_id, first.source_ref, back) is not None:
        return
    if len(back) > 100:
        raise service.Refused("say which document takes it back")
    never_counted = was_unpaid and taken.occurred_on == first.occurred_on
    if day < taken.occurred_on and not never_counted:
        raise service.Refused("it can't count again before it was taken")
    _mirror(
        db,
        first,
        version=back,
        day=day,
        now=now,
        amounts={
            c.tax_code_id: (c.base_amount, c.tax_amount, c.recoverable_amount)
            for c in taken.components
        },
        other_way=False,
    )


def take_back_sale(
    db: Session,
    *,
    tenant_id: UUID,
    determination_set_id: UUID,
    once_ref: str,
    day: date,
    now: datetime,
    parts: tuple[TakenPart, ...] | None = None,
) -> None:
    """Take a sale's tax out of the register, dated ``day``: the own day of the
    void or credit note, so it falls in that period and a filed return stays as
    filed. ``parts`` none: whatever of the sale is still there (a void).
    Otherwise a credit note's figures, never more than was charged. The same
    ``once_ref`` again changes nothing; with other figures it is refused."""
    first = db.scalar(
        select(TaxDeterminationSet)
        .where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.id == determination_set_id,
        )
        .with_for_update()
    )
    if (
        first is None
        or first.transaction_side != "output"
        or first.takes_back_id
        or first.source_version.startswith(_AGAIN)
    ):
        raise service.Refused("this sale is not in the tax register")
    if day < first.occurred_on:
        raise service.Refused("a sale can't be taken back before its day")
    version = f"{_TAKEN}:{first.source_version}:{once_ref}"
    if not once_ref or len(version) > 100:
        raise service.Refused("say which document takes it back")
    earlier = db.scalars(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.takes_back_id == first.id,
        )
    ).all()
    # a credit note that was voided no longer takes anything
    undone = set(
        db.scalars(
            select(TaxDeterminationSet.source_version).where(
                TaxDeterminationSet.tenant_id == tenant_id,
                TaxDeterminationSet.source_ref == first.source_ref,
                TaxDeterminationSet.source_version.startswith(f"{_AGAIN}:"),
            )
        )
    )
    asked: dict[UUID, tuple[Decimal, Decimal]] = {}
    for part in parts or ():
        if part.base.currency.code != first.currency_code or (
            part.tax.currency != part.base.currency
        ):
            raise service.Refused("the sale is in another currency")
        if part.base.amount < 0 or part.tax.amount < 0:
            raise service.Refused("what is taken back is not below nothing")
        base, tax = asked.get(part.tax_code_id, (Decimal(0), Decimal(0)))
        asked[part.tax_code_id] = (base + part.base.amount, tax + part.tax.amount)
    for done in earlier:
        if done.source_version == version:
            said = {
                c.tax_code_id: (c.base_amount, c.tax_amount) for c in done.components
            }
            if parts is not None and said != asked:
                raise service.RefusedConflict("this document took back other figures")
            return
    earlier = [done for done in earlier if _again(done.source_version) not in undone]
    exponent = Decimal(1).scaleb(-first.minor_units)
    amounts: dict[UUID, tuple[Decimal, Decimal, Decimal]] = {}
    for old in first.components:
        left = [old.base_amount, old.tax_amount, old.recoverable_amount]
        for done in earlier:
            for c in done.components:
                if c.tax_code_id == old.tax_code_id:
                    left[0] -= c.base_amount
                    left[1] -= c.tax_amount
                    left[2] -= c.recoverable_amount
        if parts is None:
            if left[0] or left[1]:
                amounts[old.tax_code_id] = (left[0], left[1], left[2])
            continue
        if old.tax_code_id not in asked:
            continue
        base, tax = asked.pop(old.tax_code_id)
        if base > left[0] or tax > left[1]:
            raise service.Refused("more than is left of what was charged")
        share = left[2]
        if tax != left[1]:  # the last part takes what remains, to the last unit
            share = (old.recoverable_amount * tax / old.tax_amount).quantize(
                exponent, ROUND_HALF_UP
            )
            share = min(share, left[2], tax)
        amounts[old.tax_code_id] = (base, tax, share)
    if asked:
        raise service.Refused("the sale did not carry this tax")
    if amounts:
        _mirror(db, first, version=version, day=day, now=now, amounts=amounts)


__all__ = [
    "RELEASED",
    "Standing",
    "charged_standing",
    "held_unfiled_day",
    "ChargedTax",
    "TakenPart",
    "count_again",
    "count_charged_again",
    "counts_the_other_way",
    "deductible",
    "record_charged",
    "take_back_charged",
    "take_back_charged_part",
    "take_back_sale",
    "take_back_withheld",
    "taking_back",
]
