"""On a salary run, before anybody approves it: each person against the pay
before, which differ much, and who got no payslip."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.records import EntriesSection, Entry, EntryLink
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from dotmac_payroll import month
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayrollCalculation,
    PayrollRun,
)
from dotmac_payroll.ports import PAYSLIP_ROADS, PERSON_NUMBERS
from dotmac_payroll.records import Payslip
from dotmac_payroll.settings import (
    DIFFERS_PERCENT,
    NEEDS_PENSION_NUMBER,
    NEEDS_TAX_NUMBER,
)


def _names(ctx: ListContext, refs: set[str]) -> dict[str, str]:
    ids: dict[UUID, str] = {}
    for ref in refs:
        try:
            ids[UUID(ref)] = ref
        except ValueError:
            continue
    found = ctx.db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == ctx.tenant_id, Party.id.in_(set(ids))
        )
    ).all()
    return {ids[key]: name for key, name in found}


def _nets(ctx: ListContext, *where: Any) -> Any:
    return (
        select(Payslip, PayrollCalculation.net_amount)
        .join(
            PayrollCalculation,
            (PayrollCalculation.id == Payslip.calculation_id)
            & (PayrollCalculation.tenant_id == Payslip.tenant_id),
        )
        .join(
            PayrollRun,
            (PayrollRun.id == Payslip.run_id)
            & (PayrollRun.tenant_id == Payslip.tenant_id),
        )
        .where(Payslip.tenant_id == ctx.tenant_id, *where)
    )


def _before(ctx: ListContext, run: PayrollRun) -> tuple[Any, ...]:
    return (
        PayrollRun.status == "finalized",
        PayrollRun.currency_code == run.currency_code,
        Payslip.reversed_at.is_(None),
        Payslip.period_end < run.period_start,
    )


def rows(
    ctx: ListContext, run: PayrollRun, threshold: int
) -> list[tuple[str, bool, str, UUID | None]]:
    """``(person, differs much, what to say, payslip)``, those that differ first."""
    here = ctx.db.execute(_nets(ctx, Payslip.run_id == run.id)).all()
    refs = {slip.employee_ref for slip, _ in here}
    last: dict[str, tuple[date, Decimal]] = {}
    for slip, net in ctx.db.execute(
        _nets(ctx, Payslip.employee_ref.in_(refs), *_before(ctx, run)).order_by(
            Payslip.period_end
        )
    ):
        last[slip.employee_ref] = (slip.period_end, net)
    # Who is missing is only a question for a run of everybody.
    gone: list[tuple[str, Decimal]] = []
    if not any(slip.final_day or slip.reason for slip, _ in here):
        day = ctx.db.scalar(
            select(func.max(Payslip.period_end))
            .join(
                PayrollRun,
                (PayrollRun.id == Payslip.run_id)
                & (PayrollRun.tenant_id == Payslip.tenant_id),
            )
            .where(Payslip.tenant_id == ctx.tenant_id, *_before(ctx, run))
        )
        if day is not None:
            left = {ref for ref, _ in run.left_out or ()}
            gone = [
                (slip.employee_ref, net)
                for slip, net in ctx.db.execute(
                    _nets(ctx, Payslip.period_end == day, *_before(ctx, run))
                )
                if slip.employee_ref not in refs | left and not slip.final_day
            ]
    names = _names(ctx, refs | {ref for ref, _ in gone})
    places, currency = run.minor_units, run.currency_code

    def money(amount: Decimal) -> str:
        return f"{amount:,.{places}f}"

    found: list[tuple[str, bool, str, UUID | None]] = []
    for slip, net in here:
        name = names.get(slip.employee_ref, slip.employee_ref)
        was = last.get(slip.employee_ref)
        if was is None:
            found.append(
                (name, True, f"{currency} {money(net)}, first payslip", slip.id)
            )
            continue
        until, before = was
        change = net - before
        percent = abs(change) * 100 / abs(before) if before else None
        much = bool(change) and (percent is None or percent >= threshold)
        said = f"{currency} {money(net)}, {money(before)} to {until}"
        if change:
            said += f", {'+' if change > 0 else ''}{money(change)}"
            if percent is not None:
                said += f" ({percent:.1f}%)"
        found.append((name, much, said, slip.id))
    found.sort(key=lambda row: (not row[1], row[0]))
    found += [
        (
            names.get(ref, ref),
            True,
            f"none in this run, {currency} {money(net)} before",
            None,
        )
        for ref, net in gone
    ]
    return found


def _compared(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    threshold = int(resolve(ctx.db, DIFFERS_PERCENT, tenant_id=ctx.tenant_id))
    found = rows(ctx, run, threshold)
    return [
        Entry(
            f"{offset + index}",
            run.created_at,
            "",
            f"{name}: {said}",
            badge="Differs much" if much else None,
            tone="warning" if much else "neutral",
            link=EntryLink(kind="payslip", id=str(slip)) if slip else None,
        )
        for index, (name, much, said, slip) in enumerate(found[offset : offset + limit])
    ]


def _without(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    left = (run.left_out or [])[offset : offset + limit]
    names = _names(ctx, {ref for ref, _ in left})
    return [
        Entry(ref, run.created_at, "", f"{names.get(ref, ref)}: {why}")
        for ref, why in left
    ]


_WORDS = {
    "tax_number": "tax number",
    "pension_number": "pension number",
    "housing_number": "housing fund number",
}


def _unnumbered(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Before anybody approves: whose number a statutory file would lack."""
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    wanted = frozenset(
        name
        for name, spec in (
            ("tax_number", NEEDS_TAX_NUMBER),
            ("pension_number", NEEDS_PENSION_NUMBER),
        )
        if resolve(ctx.db, spec, tenant_id=ctx.tenant_id)
    )
    if not wanted:
        return []
    refs = frozenset(
        ctx.db.scalars(
            select(Payslip.employee_ref).where(
                Payslip.tenant_id == ctx.tenant_id, Payslip.run_id == run.id
            )
        )
    )
    found: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for source in active_contributions(PERSON_NUMBERS):
        if source.missing is not None:  # type: ignore[attr-defined]
            found.update(
                source.missing(ctx.db, ctx.tenant_id, refs, wanted)  # type: ignore[attr-defined]
            )
    names = _names(ctx, set(found))
    rows = sorted((names.get(ref, ref), *found[ref]) for ref in found)
    return [
        Entry(
            identity,
            run.created_at,
            "",
            f"{name}: no {', '.join(_WORDS[n] for n in lacking)}",
            tone="warning",
            link=EntryLink(kind=kind, id=identity),
        )
        for name, kind, identity, lacking in rows[offset : offset + limit]
    ]


def _renumbered(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Numbers a posted salary run already used, changed since."""
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    refs = frozenset(
        ctx.db.scalars(
            select(Payslip.employee_ref).where(
                Payslip.tenant_id == ctx.tenant_id, Payslip.run_id == run.id
            )
        )
    )
    used = dict(
        ctx.db.execute(
            select(Payslip.employee_ref, func.max(PayrollRun.finalized_at))
            .join(
                PayrollRun,
                (PayrollRun.id == Payslip.run_id)
                & (PayrollRun.tenant_id == Payslip.tenant_id),
            )
            .where(
                Payslip.tenant_id == ctx.tenant_id,
                Payslip.employee_ref.in_(refs),
                PayrollRun.id != run.id,
                PayrollRun.status == "finalized",
            )
            .group_by(Payslip.employee_ref)
        ).all()
    )
    found: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for source in active_contributions(PERSON_NUMBERS):
        if source.changed is None:  # type: ignore[attr-defined]
            continue
        for ref, (kind, identity, numbers) in source.changed(  # type: ignore[attr-defined]
            ctx.db, ctx.tenant_id, frozenset(used)
        ).items():
            since = tuple(name for name, when in numbers if _later(when, used[ref]))
            if since:
                found[ref] = (kind, identity, since)
    names = _names(ctx, set(found))
    rows = sorted((names.get(ref, ref), *found[ref]) for ref in found)
    return [
        Entry(
            identity,
            run.created_at,
            "",
            f"{name}: {', '.join(_WORDS.get(n, n) for n in since)} changed",
            tone="warning",
            link=EntryLink(kind=kind, id=identity),
        )
        for name, kind, identity, since in rows[offset : offset + limit]
    ]


def _later(one: Any, other: Any) -> bool:
    """Times from the database, with or without their zone."""
    return one.replace(tzinfo=None) > other.replace(tzinfo=None)


def _changed_within(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """People whose pay structure changed after the period began. The whole
    period is worked out on the one in force on its last day."""
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    earlier = aliased(EmployeePayAssignment)
    rows = ctx.db.execute(
        select(Payslip.id, Payslip.employee_ref, EmployeePayAssignment.effective_from)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(
            EmployeePayAssignment,
            EmployeePayAssignment.id == PayrollCalculation.assignment_id,
        )
        .where(
            PayrollCalculation.tenant_id == ctx.tenant_id,
            PayrollCalculation.run_id == run.id,
            EmployeePayAssignment.effective_from > run.period_start,
            # somebody who joined in the period has no earlier pay to change from
            select(earlier.id)
            .where(
                earlier.tenant_id == ctx.tenant_id,
                earlier.employee_ref == Payslip.employee_ref,
                earlier.effective_to >= run.period_start,
                earlier.effective_to < EmployeePayAssignment.effective_from,
            )
            .exists(),
        )
        .order_by(EmployeePayAssignment.effective_from, Payslip.id)
        .limit(limit)
        .offset(offset)
    ).all()
    wanted: set[UUID] = set()
    for _, ref, _day in rows:
        try:
            wanted.add(UUID(ref))
        except ValueError:
            continue
    names = {
        str(party): name
        for party, name in ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id, Party.id.in_(wanted)
            )
        ).all()
    }
    return [
        Entry(
            str(slip),
            ctx.now,
            "",
            f"{names.get(ref, ref)}: changed on {day}; "
            "the whole period is on the new pay",
            link=EntryLink(kind="payslip", id=str(slip)),
        )
        for slip, ref, day in rows
    ]


def _by_mail(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Whose payslip will leave by e-mail, and where to, before it goes."""
    roads = active_contributions(PAYSLIP_ROADS)
    if not roads:
        return []
    run_id = UUID(record_id)
    refs = ctx.db.scalars(
        select(PayrollCalculation.employee_ref)
        .where(
            PayrollCalculation.tenant_id == ctx.tenant_id,
            PayrollCalculation.run_id == run_id,
        )
        .order_by(PayrollCalculation.employee_ref)
    ).all()
    found = [
        (ref, said)
        for ref in refs
        for road in roads
        if (said := road.goes_to(ctx.db, ctx.tenant_id, ref, run_id))  # type: ignore[attr-defined]
    ]
    shown = found[offset : offset + limit]
    wanted: set[UUID] = set()
    for ref, _ in shown:
        try:
            wanted.add(UUID(ref))
        except ValueError:
            continue
    names = {
        str(party): name
        for party, name in ctx.db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == ctx.tenant_id, Party.id.in_(wanted)
            )
        ).all()
    }
    return [
        Entry(ref, ctx.now, "", f"{names.get(ref, ref)}: {said}") for ref, said in shown
    ]


def _own_loans(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Payroll's own sight of the month close's line, for the run's days."""
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    lines: list[Entry] = []
    for did, find in month.OWN_LOAN_STEPS:
        loans = find(ctx.db, ctx.tenant_id, run.period_start, run.period_end)
        lines += [
            Entry(f"{did}:{n}", ctx.now, "", words)
            for n, words in enumerate(month.loan_lines(did, loans))
        ]
        if ctx.can(month.LOAN_READ):
            lines += [
                Entry(
                    f"{did}:{loan}",
                    ctx.now,
                    "",
                    words,
                    link=EntryLink(kind="payroll.loan", id=loan),
                )
                for words, loan in month.loan_names(ctx.db, ctx.tenant_id, did, loans)
            ]
    return lines[offset : offset + limit]


def _own_accounts(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    run = ctx.db.get(PayrollRun, UUID(record_id))
    if run is None or run.tenant_id != ctx.tenant_id:
        return []
    days = (run.period_start, run.period_end)
    lines = [
        Entry(key, ctx.now, "", words)
        for key, words, _ in month.account_report(
            ctx.db, ctx.tenant_id, *days, named=False
        )
    ]
    if ctx.can(month.ACCOUNT_READ):
        lines += [
            Entry(
                key,
                ctx.now,
                "",
                words,
                link=EntryLink(kind="payroll.pay_account", id=row),
            )
            for key, words, row in month.account_report(
                ctx.db, ctx.tenant_id, *days, named=True
            )
        ]
    return lines[offset : offset + limit]


SECTIONS = (
    EntriesSection(
        "changed_within",
        LocalizedText("payroll.section.changed_within", "Pay changed in the period"),
        _changed_within,
        read="payroll.run.read",
    ),
    EntriesSection(
        "renumbered",
        LocalizedText("payroll.section.renumbered", "Numbers changed"),
        _renumbered,
        read="payroll.run.read",
    ),
    EntriesSection(
        "unnumbered",
        LocalizedText("payroll.section.unnumbered", "Numbers missing"),
        _unnumbered,
        read="payroll.run.read",
    ),
    EntriesSection(
        "left_out",
        LocalizedText("payroll.section.left_out", "No payslip"),
        _without,
        read="payroll.run.read",
    ),
    EntriesSection(
        "compared",
        LocalizedText("payroll.section.compared", "Against the pay before"),
        _compared,
        read="payroll.run.read",
        page_size=100,
    ),
    EntriesSection(
        "own_loans",
        LocalizedText("payroll.section.own_loans", "Own loans"),
        _own_loans,
        read="payroll.run.read",
    ),
    EntriesSection(
        "own_accounts",
        LocalizedText("payroll.section.own_accounts", "Pay accounts approved alone"),
        _own_accounts,
        read="payroll.run.read",
    ),
    EntriesSection(
        "by_mail",
        LocalizedText("payroll.section.by_mail", "Payslips by e-mail"),
        _by_mail,
        read="payroll.run.read",
        page_size=100,
    ),
)
