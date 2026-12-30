"""VAT that travels with a daily total, and who files the return.

Sales invoiced in an application without books reach the books as daily
totals. Their VAT goes with them, from the register here (`Sent`), and is put
in the register of the application that has the books (`Register`), which files
the one return (D-606). A word names a tax in both, never an id.

Figures travel as lists:
``[currency, day, code, treatment, rate, side, taken back, base, tax,
recoverable]``. Nothing is worked out again on the way.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.booking import has_books
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_zone
from dotmac_kernel.money_checks import MoneyRow, NotHere
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import get_spec, resolve, resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_tax import charged, service
from dotmac_tax._policy_queries import list_tax_rule_history
from dotmac_tax._policy_query_contracts import ListTaxRuleHistoryV1
from dotmac_tax.models import (
    StatutoryReportDefinition,
    TaxCode,
    TaxDetermination,
    TaxDeterminationLine,
    TaxDeterminationSent,
    TaxDeterminationSet,
    TaxFilingObligation,
    TaxJurisdiction,
    TaxReturnLine,
)
from dotmac_tax.periods import _MONTHS
from dotmac_tax.settings import (
    OWN_VAT_FILED_UNTIL,
    RETURNS_FILED_FROM,
    RETURNS_FILED_HERE,
)

#: Who says why a period can't be filed yet: ``ask(db, tenant_id, first, last)``.
FILING_BLOCKERS: Final = "tax.filing_blockers"
_FROM_TOTAL: Final = "total:"
WITHHELD_FROM_US: Final = service.WITHHELD_FROM_US


def _totals_on(db: Session, tenant_id: UUID) -> bool:
    """Billing's daily totals, read by name: tax imports nothing of billing."""
    domain = SettingDomain("billing")
    try:
        get_spec(domain, "daily_totals_on")
    except KeyError:
        return False
    return bool(resolve_value(db, domain, "daily_totals_on", tenant_id=tenant_id))


def handed_over_on(db: Session, tenant_id: UUID) -> date | None:
    """The day from which the accounting application files; None: none is set."""
    said = str(resolve(db, RETURNS_FILED_FROM, tenant_id=tenant_id) or "")
    return date.fromisoformat(said) if said else None


def files_here(db: Session, tenant_id: UUID, period: Any = None) -> str:
    """ "" where this application files the return of ``period``, else why not.
    One application files each period: the one that sends its VAT files the
    periods that ended before the hand-over day, the one with the books those
    that start on it or later. A period across the day is filed by neither."""
    filed = resolve(db, RETURNS_FILED_HERE, tenant_id=tenant_id)
    books = has_books()
    sends = not books and (not filed or _totals_on(db, tenant_id))
    day = handed_over_on(db, tenant_id) if period is not None else None
    if sends:
        if day is not None and period.period_end < day:
            return ""
        if not filed:
            return "tax returns are filed by the accounting application, not here"
        return (
            "this application sends its VAT to the accounting application, which "
            "files the return; set 'Tax returns are filed here' to off"
        )
    if not filed:
        return "tax returns are filed by the accounting application, not here"
    if books and day is not None and period.period_start < day:
        return (
            f"a period that starts before {day.isoformat()}, the hand-over day, "
            "is filed by the application that sends the VAT"
        )
    return ""


def check_filed_here(db: Any, tenant_id: UUID | None, value: object) -> None:
    """Both off would leave nobody filing; and the day fixes who files what."""
    if value or tenant_id is None:
        return
    if has_books() or not _totals_on(db, tenant_id):
        raise ValueError(
            "somebody must file the return: turn this off only in an application "
            "that sends daily totals, and turn those on first"
        )
    if handed_over_on(db, tenant_id) is None:
        raise ValueError("set the day VAT is handed over first")


def check_handover_day(db: Any, tenant_id: UUID | None, value: object) -> None:
    """The day leaves no period, and no VAT, without a filer: it starts a period
    of every layout, and never moves past one that is filed."""
    if tenant_id is None:
        return
    if not value and not resolve(db, RETURNS_FILED_HERE, tenant_id=tenant_id):
        raise ValueError("the day stays while the returns are filed elsewhere")
    old = handed_over_on(db, tenant_id)
    new = date.fromisoformat(str(value)) if value else None
    if new == old:
        return
    period, layout = TaxFilingObligation, StatutoryReportDefinition
    if new is not None:
        for every in db.scalars(
            select(layout.filing_every)
            .where(
                layout.tenant_id == tenant_id,
                layout.status == "active",
                layout.filing_every.is_not(None),
            )
            .distinct()
        ):
            if (new.month - 1) % _MONTHS[every]:
                raise ValueError(
                    f"{new.isoformat()} is inside a return period of one {every}: "
                    "name the first day of a period"
                )
        if db.scalar(
            select(period.id)
            .where(
                period.tenant_id == tenant_id,
                period.period_start < new,
                period.period_end >= new,
            )
            .limit(1)
        ):
            raise ValueError(f"a return period runs across {new.isoformat()}")
    filed = [
        period.tenant_id == tenant_id,
        period.status.in_(("filed", "accepted", "closed")),
    ]
    if old is not None and new is not None:
        first, last = sorted((old, new))
        filed += [period.period_start < last, period.period_end >= first]
    elif old is not None:
        filed.append(period.period_end >= old)
    elif new is not None and not has_books():
        filed.append(period.period_end >= new)
    else:
        return
    if db.scalar(select(period.id).where(*filed).limit(1)):
        raise ValueError("a return filed here would change hands: name a later day")


def latest_filed_day(db: Session, tenant_id: UUID) -> date:
    """The last day of the latest return period that is really over, by the
    shortest rhythm of the company's layouts; a month where it has none."""
    layout = StatutoryReportDefinition
    rhythms = db.scalars(
        select(layout.filing_every)
        .where(
            layout.tenant_id == tenant_id,
            layout.status == "active",
            layout.filing_every.is_not(None),
        )
        .distinct()
    )
    months = min((_MONTHS[every] for every in rhythms), default=1)
    today = datetime.now(company_zone(db, tenant_id)).date()
    running = date(today.year, (today.month - 1) // months * months + 1, 1)
    return running - timedelta(days=1)


def check_own_filed(db: Any, tenant_id: UUID | None, value: object) -> None:
    """A day still running or to come would take off VAT not yet recorded."""
    if not value or tenant_id is None:
        return
    latest = latest_filed_day(db, tenant_id)
    if date.fromisoformat(str(value)) > latest:
        raise ValueError(
            f"at the latest {latest.isoformat()}, the last day of a return "
            "period that is over"
        )


def _end_of(db: Session, tenant_id: UUID, day: date) -> datetime:
    """The first moment after ``day``, in the company's time."""
    return datetime.combine(
        day + timedelta(days=1), time(), company_zone(db, tenant_id)
    )


def own_filed_standing(db: Any, tenant_id: UUID) -> tuple[LocalizedText, dict] | None:
    """Said above the setting before it is saved: what is listed, and what the
    latest day that can be entered would take off the list."""
    try:
        listed = own_vat_without_return(db, tenant_id)
    except NotHere:
        return None
    if not listed:
        return None
    latest = latest_filed_day(db, tenant_id)
    end = _end_of(db, tenant_id, latest)
    sets = TaxDeterminationSet
    covered = db.execute(
        select(sets.currency_code, sets.tax_amount).where(
            sets.tenant_id == tenant_id,
            sets.id.in_([UUID(row.record) for row in listed]),
            func.coalesce(sets.written_at, sets.determined_at) < end,
        )
    ).all()
    sums: dict[str, Decimal] = {}
    for money, tax in covered:
        sums[money] = sums.get(money, Decimal(0)) + tax
    said = ", ".join(f"{money} {sums[money]:,.2f}" for money in sorted(sums))
    return (
        LocalizedText(
            "tax.own_vat_standing",
            "Own VAT in no return: {listed} entries. The latest day that can be "
            "entered below is {day}: it takes off the list what was recorded up "
            "to it, {covered} entries, tax {sums}. An earlier day takes off "
            "fewer.",
        ),
        {
            "listed": len(listed),
            "day": latest.isoformat(),
            "covered": len(covered),
            "sums": said or "none",
        },
    )


def own_vat_without_return(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Our own VAT in the books application dated before the hand-over day: no
    return here takes it, and the sender never had it. Listed until the setting
    says the sending application filed what was recorded up to a day."""
    day = handed_over_on(db, tenant_id)
    if day is None or not has_books():
        raise NotHere("VAT is not handed over to the books here")
    sets = TaxDeterminationSet
    said = str(resolve(db, OWN_VAT_FILED_UNTIL, tenant_id=tenant_id) or "")
    where = [
        sets.tenant_id == tenant_id,
        sets.occurred_on < day,
        ~sets.source_ref.startswith(_FROM_TOTAL),
        sets.transaction_side != WITHHELD_FROM_US,
        ~select(TaxReturnLine.id)
        .where(
            TaxReturnLine.tenant_id == tenant_id,
            TaxReturnLine.determination_set_id == sets.id,
        )
        .exists(),
    ]
    if said:
        # by when it was written, not by the invoice's typed time (D-960)
        end = _end_of(db, tenant_id, date.fromisoformat(said))
        where.append(func.coalesce(sets.written_at, sets.determined_at) >= end)
    return tuple(
        MoneyRow(str(row.id), row.determined_at, row.tax_amount)
        for row in db.scalars(select(sets).where(*where).order_by(sets.occurred_on))
    )


def may_file(
    db: Session, tenant_id: UUID, period: Any = None, *, blockers: bool = True
) -> None:
    """Asked when a return of ``period`` is prepared, approved, filed and
    corrected; ``blockers``: also what stops the filing of exactly this one."""
    why = files_here(db, tenant_id, period)
    if why:
        raise service.Refused(why)
    if period is None or not blockers:
        return
    for check in active_contributions(FILING_BLOCKERS):
        found = check.ask(db, tenant_id, period.period_start, period.period_end)
        if found:
            raise service.Refused(found)


def code_words(db: Session, tenant_id: UUID, ids: Iterable[str]) -> dict[str, str]:
    """The word of each of these tax codes, by the text of its id."""
    wanted = []
    for said in ids:
        try:
            wanted.append(UUID(said))
        except ValueError:
            continue
    if not wanted:
        return {}
    return {
        str(ident): code
        for ident, code in db.execute(
            select(TaxCode.id, TaxCode.code).where(
                TaxCode.tenant_id == tenant_id, TaxCode.id.in_(wanted)
            )
        )
    }


def take(
    db: Session,
    tenant_id: UUID,
    *,
    before: date,
    after: date | None,
    now: datetime,
) -> list[list[Any]]:
    """The VAT of the days before ``before`` that has not been sent, summed per
    currency, day, code, treatment, rate, side and direction, and marked sent in
    the caller's save: each entry of the register once. What is in a return
    filed here is never sent. Dated before the hand-over day it is sent only
    once a return of its period is filed here (typed later). Nothing is sent
    while no day is set. ``after``: days up to it went in totals without VAT
    and are entered by a person."""
    sets = TaxDeterminationSet
    day = handed_over_on(db, tenant_id)
    if day is None:
        return []
    where = [
        sets.tenant_id == tenant_id,
        sets.occurred_on < before,
        ~sets.source_ref.startswith(_FROM_TOTAL),
        ~select(TaxReturnLine.id)
        .where(
            TaxReturnLine.tenant_id == tenant_id,
            TaxReturnLine.determination_set_id == sets.id,
        )
        .exists(),
        ~select(TaxDeterminationSent.id)
        .where(
            TaxDeterminationSent.tenant_id == tenant_id,
            TaxDeterminationSent.determination_set_id == sets.id,
        )
        .exists(),
    ]
    period = TaxFilingObligation
    where.append(
        (sets.occurred_on >= day)
        | select(period.id)
        .join(
            StatutoryReportDefinition,
            (StatutoryReportDefinition.tenant_id == period.tenant_id)
            & (StatutoryReportDefinition.id == period.definition_id),
        )
        .where(
            period.tenant_id == tenant_id,
            period.status.in_(("filed", "accepted", "closed")),
            period.period_start <= sets.occurred_on,
            period.period_end >= sets.occurred_on,
            StatutoryReportDefinition.jurisdiction_id == sets.jurisdiction_id,
        )
        .exists()
    )
    if after is not None:
        where.append(sets.occurred_on > after)
    # before what is read below: a filing changes its period's row, so it is
    # waited for, and a save that read before it committed fails and runs again
    db.execute(
        select(period.id)
        .where(period.tenant_id == tenant_id)
        .order_by(period.id)
        .with_for_update()
    ).all()
    sums: dict[str, list[Decimal]] = {}
    less = charged.taking_back(db, tenant_id)
    for row in db.scalars(select(sets).where(*where).order_by(sets.id)):
        for part in row.components:
            rates = {line.rate for line in part.lines}
            rate = rates.pop() if len(rates) == 1 else None
            key = json.dumps(
                [
                    row.currency_code,
                    row.occurred_on.isoformat(),
                    code_words(db, tenant_id, [str(part.tax_code_id)])[
                        str(part.tax_code_id)
                    ],
                    part.treatment_code or "",
                    "" if rate is None else _text(rate),
                    row.transaction_side,
                    row.id in less,
                ]
            )
            held = sums.setdefault(key, [Decimal(0)] * 3)
            held[0] += part.base_amount
            held[1] += part.tax_amount
            held[2] += part.recoverable_amount
        db.add(
            TaxDeterminationSent(
                tenant_id=tenant_id, determination_set_id=row.id, sent_at=now
            )
        )
    db.flush()
    return [
        [*json.loads(key), *(_text(amount) for amount in sums[key])]
        for key in sorted(sums)
    ]


def _text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _rules(db: Session, tenant_id: UUID, code_id: UUID, side: str, on: date) -> list:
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
                rule.transaction_side == side
                and rule.effective_from <= on
                and (rule.effective_to is None or on <= rule.effective_to)
                and (over is None or on < over.effective_from)
            ):
                found.append(rule)
        cursor = page.next_cursor
        if cursor is None:
            return found


def _added_up(placed: Sequence[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """Figures of one call that are one tax here, though the sender knows two, are
    one amount (D-2365): one entry of the register says one code, day, side,
    treatment and rate, and a second one would be taken for a repetition."""
    found: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    for one in placed:
        jurisdiction, code, rule, day, side, back, *amounts, said = one
        at = (code.id, day, side, bool(back), rule.treatment_code, said)
        if at in found:
            held = found[at][6:9]
            amounts = [a + b for a, b in zip(held, amounts, strict=True)]
        found[at] = (jurisdiction, code, rule, day, side, back, *amounts, said)
    return list(found.values())


def record(
    db: Session,
    tenant_id: UUID,
    *,
    source_ref: str,
    figures: Sequence[Sequence[Any]],
    now: datetime,
) -> tuple[bool, str]:
    """Put another application's VAT in the register. All of it or none:
    ``(False, why)`` leaves nothing and may be tried again; ``(True, note)``,
    with the rates that differ from the rules here named in the note. Figures of
    this call that are one tax here are added up. The same ``source_ref`` again
    adds nothing."""
    placed = []
    differs = []
    for figure in figures:
        currency, day_said, word, treatment, rate, side, back = figure[:7]
        base, tax, recoverable = (Decimal(str(value)) for value in figure[7:10])
        day = date.fromisoformat(day_said)
        codes = db.execute(
            select(TaxCode, TaxJurisdiction)
            .join(TaxJurisdiction, TaxJurisdiction.id == TaxCode.jurisdiction_id)
            .where(
                TaxCode.tenant_id == tenant_id,
                TaxCode.code == word,
                TaxJurisdiction.currency_code == currency,
            )
        ).all()
        if len(codes) != 1:
            many = "no" if not codes else "more than one"
            return False, f"{many} tax code {word} in {currency} here"
        code, jurisdiction = codes[0]
        rules = [
            r
            for r in _rules(db, tenant_id, code.id, side, day)
            if r.treatment_code == treatment
        ]
        if not rules:
            return False, f"no published rule of {word} ({treatment}) on {day}"
        said = Decimal(rate) if rate else None
        same = [r for r in rules if said is not None and r.rate == said]
        rule = (same or rules)[0]
        if said is not None and not same:
            differs.append(f"{word} on {day}: sent at {rate}, {rule.rate} here")
        placed.append(
            (jurisdiction, code, rule, day, side, back, base, tax, recoverable, said)
        )
    for (
        jurisdiction,
        code,
        rule,
        day,
        side,
        back,
        base,
        tax,
        recoverable,
        said,
    ) in _added_up(placed):
        version = f"{side}:{'back' if back else 'sale'}:{rule.treatment_code}:"
        version += "banded" if said is None else _text(said)
        ref = f"{source_ref}:{code.code}:{day.isoformat()}"
        already = db.scalar(
            select(TaxDeterminationSet.id).where(
                TaxDeterminationSet.tenant_id == tenant_id,
                TaxDeterminationSet.source_ref == ref,
                TaxDeterminationSet.source_version == version[:100],
            )
        )
        if already is not None:
            continue
        set_id, part_id = uuid4(), uuid4()
        shared = {
            "tenant_id": tenant_id,
            "jurisdiction_id": jurisdiction.id,
            "occurred_on": day,
            "fact_kind": rule.fact_kind,
            "recognition_basis_code": rule.recognition_basis_code,
            "transaction_side": side,
            "currency_code": jurisdiction.currency_code,
            "minor_units": jurisdiction.minor_units,
            "source_ref": ref,
            "source_version": version[:100],
            "source_fingerprint": hashlib.sha256(
                f"{ref}|{version}|{base:f}|{tax:f}".encode()
            ).hexdigest(),
            "evidence_ref": source_ref,
            "counterparty_ref": None,
            "determined_at": now,
        }
        worked = said if said is not None else (rule.rate or Decimal(0))
        part = TaxDetermination(
            id=part_id,
            determination_set_id=set_id,
            component_sequence=rule.calculation_sequence,
            tax_code_id=code.id,
            rule_id=rule.id,
            rule_version=rule.version,
            treatment_code=rule.treatment_code,
            calculation_base_code=rule.calculation_base_code,
            inclusive=False,
            base_amount=base,
            tax_amount=tax,
            recoverable_amount=recoverable,
            non_recoverable_amount=tax - recoverable,
            **shared,
        )
        part.lines.append(
            TaxDeterminationLine(
                id=uuid4(),
                tenant_id=tenant_id,
                determination_id=part_id,
                sequence=1,
                taxable_amount=base,
                rate=worked,
                tax_amount=tax,
            )
        )
        row = TaxDeterminationSet(
            id=set_id,
            source_amount=base,
            net_amount=base,
            tax_amount=tax,
            gross_amount=base + tax,
            result_seal_state="building",
            contract_version=1,
            sent_back=bool(back),
            **shared,
        )
        row.components.append(part)
        charged._seal(db, row)
    return True, "; ".join(differs)


def standing(
    db: Session, tenant_id: UUID, total: str
) -> tuple[list[list[Any]], int, int]:
    """What stands in the register of another application's total ``total``, net,
    as figures of ``record``; and how often it was put in and taken out."""
    part, one = TaxDetermination, TaxDeterminationSet
    found = db.execute(
        select(
            one.evidence_ref,
            one.source_version,
            one.currency_code,
            one.occurred_on,
            one.transaction_side,
            TaxCode.code,
            part.treatment_code,
            part.base_amount,
            part.tax_amount,
            part.recoverable_amount,
        )
        .join(part, part.determination_set_id == one.id)
        .join(TaxCode, TaxCode.id == part.tax_code_id)
        .where(
            one.tenant_id == tenant_id,
            (one.evidence_ref == total)
            | one.evidence_ref.startswith(f"{total}:", autoescape=True),
        )
    ).all()
    refs = {row[0] for row in found}
    left_out = f"{total}:left-out"
    taken = sum(1 for ref in refs if ref.startswith(left_out))
    net: dict[tuple[str, ...], list[Decimal]] = {}
    for _ref, version, currency, day, side, code, treatment, *amounts in found:
        _side, way, _treatment, rate = version.split(":")
        at = (currency, day.isoformat(), code, treatment, rate, side)
        sums = net.setdefault(at, [Decimal(0)] * 3)
        for i, amount in enumerate(amounts):
            sums[i] += -amount if way == "back" else amount
    figures = []
    for (currency, day_said, code, treatment, rate, side), sums in sorted(net.items()):
        if not any(sums):
            continue
        back = (sums[0] or sums[1]) < 0
        said = "" if rate == "banded" else rate
        figures.append(
            [currency, day_said, code, treatment, said, side, back]
            + [str(abs(value)) for value in sums]
        )
    return figures, len(refs) - taken, taken


class _Sent:
    code_words = staticmethod(code_words)
    take = staticmethod(take)


class _Register:
    record = staticmethod(record)
    standing = staticmethod(standing)


__all__ = [
    "FILING_BLOCKERS",
    "check_filed_here",
    "check_handover_day",
    "code_words",
    "files_here",
    "handed_over_on",
    "may_file",
    "record",
    "take",
]
