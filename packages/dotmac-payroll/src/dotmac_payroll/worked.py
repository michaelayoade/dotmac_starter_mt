"""What a payslip is worked out with, and the one working-out from it.

``Terms`` holds the amounts, rates, ways of counting and quantities a payslip
used. A new payslip fills them as it goes, from what applies by date; a payslip
made keeps them, and working it out again reads nothing that can have changed
since. ``work_out`` writes nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final, NamedTuple
from uuid import UUID

from dotmac_kernel.money import Currency, Money

from dotmac_payroll import service
from dotmac_payroll.contracts import EmployeeComponentInput
from dotmac_payroll.models import PayStructureRevision, PayStructureRule
from dotmac_payroll.records import Source

#: The kept form. A later form reads the earlier ones or says it can't.
FORM: Final = 1


class Refused(service.PayrollRuleViolation):
    pass


def round_money(value: Decimal, minor_units: int) -> Decimal:
    return service._round(value, minor_units)


def codes(text: str | None) -> set[str]:
    return {part.strip() for part in (text or "").split(",") if part.strip()}


def base_of(earlier: tuple[tuple[str, str, Decimal], ...], wanted: set[str]) -> Decimal:
    """The named components; with none named, every earning."""
    return sum(
        (
            amount
            for code, kind, amount in earlier
            if (code in wanted if wanted else kind == "earning")
        ),
        Decimal(0),
    )


@dataclass(frozen=True, slots=True)
class Band:
    up_to: Decimal | None
    percent: Decimal


@dataclass(frozen=True, slots=True)
class Relief:
    name: str
    method: str
    amount: Decimal | None
    percent: Decimal | None
    base_codes: str | None


@dataclass(frozen=True, slots=True)
class Rate:
    """One rate as it applied, with its bands and reliefs."""

    code: str
    from_day: date
    method: str
    percent: Decimal | None
    periods_a_year: int
    takes_reliefs: bool
    base_codes: str | None
    less_codes: str | None
    is_tax: bool
    bands: tuple[Band, ...] = ()
    reliefs: tuple[Relief, ...] = ()


def _relief(
    rate: Rate, relief: Relief, earlier: tuple[tuple[str, str, Decimal], ...]
) -> Decimal:
    """One relief for the span of the bands: a fixed amount, a percentage of its
    base, or the higher or lower of the two."""
    fixed, share = relief.amount, None
    if relief.percent is not None:
        wanted = codes(relief.base_codes)
        if missing := sorted(wanted - {code for code, _, _ in earlier}):
            raise Refused(f"Relief {relief.name} needs {missing} earlier.")
        share = base_of(earlier, wanted) * rate.periods_a_year * relief.percent / 100
    needed = {
        "fixed": (fixed,),
        "percent": (share,),
        "higher": (fixed, share),
        "lower": (fixed, share),
    }[relief.method]
    if any(value is None for value in needed):
        raise Refused(f"Relief {relief.name} is not filled in.")
    values = [value for value in needed if value is not None]
    return min(values) if relief.method == "lower" else max(values)


def rated(
    rate: Rate,
    earlier: tuple[tuple[str, str, Decimal], ...],
    *,
    less: Decimal = Decimal(0),
    tables: Callable[[], tuple[Sequence[Any], Sequence[Any]]] | None = None,
) -> Decimal:
    """``tables``: the bands and reliefs, when they are not on ``rate``; asked
    for only by a rate of bands.

    ``less`` comes off the base: pay of an earlier period that was wrong.
    ``earlier`` is ``(code, kind, amount)`` of the lines before this one. A
    named component that is not among them is a refusal, never a zero."""
    wanted, taken_off = codes(rate.base_codes), codes(rate.less_codes)
    have = {code for code, _, _ in earlier}
    if missing := sorted((wanted | taken_off) - have):
        raise Refused(f"Rate {rate.code} needs {missing} earlier in the structure.")
    base = base_of(earlier, wanted)
    base -= sum((a for code, _, a in earlier if code in taken_off), Decimal(0))
    base = max(base - less, Decimal(0))
    if rate.method == "percent":
        if rate.takes_reliefs:
            raise Refused(f"Rate {rate.code}: reliefs go with bands only.")
        if rate.percent is None:
            raise Refused(f"Rate {rate.code} has no percent.")
        return base * rate.percent / 100
    periods = rate.periods_a_year
    if periods < 1:
        raise Refused(f"Rate {rate.code} has no periods for its bands.")
    bands, reliefs = tables() if tables else (rate.bands, rate.reliefs)
    relief = sum((_relief(rate, one, earlier) for one in reliefs), Decimal(0))
    left = max(base * periods - relief, Decimal(0))
    floor, total = Decimal(0), Decimal(0)
    for band in bands:
        top = left if band.up_to is None else min(left, band.up_to)
        total += max(top - floor, Decimal(0)) * band.percent / 100
        if band.up_to is None:
            break
        floor = band.up_to
    return total / periods


@dataclass(frozen=True, slots=True)
class Agreed:
    amount: Decimal
    #: The contract reference, else the agreed amount's id.
    ref: str
    from_day: date


@dataclass(frozen=True, slots=True)
class Leave:
    """Leave this payslip pays."""

    days: Decimal
    month_days: int
    note: str


class SourceOf(NamedTuple):
    source: str
    rate_code: str | None


@dataclass(slots=True)
class Terms:
    proration: Decimal
    #: ``component code -> (source, rate code)`` of those that are worked out.
    sources: dict[str, SourceOf]
    #: The settings the quantities were counted by.
    settings: dict[str, bool] = field(default_factory=dict)
    final: bool = False
    #: What payslips of this month had paid already, by component.
    paid: dict[UUID, Decimal] = field(default_factory=dict)
    #: Gross pay of an earlier period that was wrong, taken off the tax base.
    wrong: Decimal = Decimal(0)
    encashed: Leave | None = None
    unused: Leave | None = None
    #: The month's figures, where this person's pay reads them.
    month: dict[str, Decimal] | None = None
    agreed: dict[str, Agreed] = field(default_factory=dict)
    rates: dict[str, Rate] = field(default_factory=dict)
    #: Differences of earlier months this payslip pays, by component.
    extra: dict[UUID, Decimal] = field(default_factory=dict)
    #: How many days the period counted.
    days_counted: int | None = None
    #: ``component code -> (amount, words)`` of what was taken for loans.
    loans: dict[str, tuple[Decimal, str]] = field(default_factory=dict)


#: ``(rule, gross of the earlier earnings, lines before)`` -> ``(value, words)``.
TakeLoans = Callable[
    [PayStructureRule, tuple[tuple[PayStructureRule, Decimal], ...]],
    tuple[Decimal, str],
]


@dataclass(slots=True)
class Used:
    """What the working-out met, for the refusals the caller makes."""

    taxed: bool = False
    encashed: bool = False
    unused: bool = False
    loans: bool = False


def earnings(done: Any, full: Any, sources: Mapping[str, Any]) -> Decimal:
    """The month's pay a day of leave is a part of: the earnings before this
    one, at their full rate. Money for leave is no part of it."""
    leave = (Source.LEAVE_PAID, Source.UNUSED_LEAVE)
    return sum(
        (
            raw
            for (rule, _), raw in zip(done, full, strict=True)
            if rule.component_kind == "earning"
            and getattr(sources.get(rule.component_code), "source", None) not in leave
        ),
        Decimal(0),
    )


def is_loans(terms: Terms, code: str) -> bool:
    return getattr(terms.sources.get(code), "source", None) == Source.LOANS


def less_paid(
    lines: Sequence[tuple[PayStructureRule, Decimal]],
    paid: Mapping[UUID, Decimal],
    terms: Terms,
) -> tuple[Decimal, ...]:
    """The month's figures less what was paid. A line of loans holds only what
    this payslip takes."""
    return tuple(
        value
        if is_loans(terms, rule.component_code)
        else value - paid.get(rule.component_id, Decimal(0))
        for rule, value in lines
    )


def work_out(
    revision: PayStructureRevision,
    terms: Terms,
    *,
    currency_code: str,
    minor_units: int,
    find_agreed: Callable[[str], Agreed | None],
    find_rate: Callable[[str], Rate],
    take_loans: TakeLoans,
    settle: service.Settle | None = None,
) -> tuple[service.WorkedOut, Used]:
    """Work one payslip out from ``terms``. Writes nothing."""
    used = Used()
    currency = Currency(currency_code, minor_units)
    paid = terms.paid

    def amount_of(
        rule: PayStructureRule,
        done: tuple[tuple[PayStructureRule, Decimal], ...],
        full: tuple[Decimal, ...],
    ) -> EmployeeComponentInput:
        code = rule.component_code
        source, rate_code = terms.sources.get(code) or (None, None)
        earlier = tuple((r.component_code, r.component_kind, a) for r, a in done)
        if source is None:
            agreed = find_agreed(code)
            if agreed is None:
                raise Refused(f"No agreed amount for {code}.")
            value = agreed.amount
            evidence = f"agreement:{agreed.ref} from {agreed.from_day}"
        elif rule.prorates:
            raise Refused(f"{code} is worked out: its rule must not prorate.")
        elif source == Source.RATE:
            rate = find_rate(rate_code or "")
            less = Decimal(0)
            if rate.is_tax and terms.wrong:
                gross = sum((a for _, k, a in earlier if k == "earning"), Decimal(0))
                if terms.wrong > gross:
                    raise Refused("The pay to correct is more than this period's pay.")
                less, used.taxed = terms.wrong, True
            value = rated(rate, earlier, less=less)
            evidence = f"rate:{rate.code} from {rate.from_day}"
        elif source == Source.LEAVE_PAID:
            if rule.component_kind != "earning":
                raise Refused(f"{code} must be an earning.")
            if used.encashed:
                raise Refused("Two components pay the same leave: keep one.")
            value = paid.get(rule.component_id, Decimal(0))
            if (leave := terms.encashed) is None:
                evidence = "no leave approved to be paid"
            else:
                used.encashed = True
                month = earnings(done, full, terms.sources)
                value += month * leave.days / leave.month_days
                evidence = (
                    f"leave paid {leave.days.normalize():f} days x "
                    f"{month:f} / {leave.month_days} {leave.note}"
                )
        elif source == Source.UNUSED_LEAVE:
            if rule.component_kind != "earning" or rule.prorates:
                raise Refused(f"{code} must be an earning that does not prorate.")
            if used.unused:
                raise Refused("Two components pay the same leave: keep one.")
            value = Decimal(0)
            if not terms.final:
                evidence = "no final pay"
            elif (leave := terms.unused) is None:
                evidence = "unused leave is not paid"
            else:
                used.unused = True
                month = earnings(done, full, terms.sources)
                value = month * leave.days / leave.month_days
                evidence = (
                    f"unused leave {leave.days.normalize():f} days x "
                    f"{month:f} / {leave.month_days} {leave.note}"
                )
                value += paid.get(rule.component_id, Decimal(0))
        elif source == Source.HOURS:
            # Only where hours paid too much can be taken back: kept with the
            # payslip, so it is worked out again the same way later.
            if not terms.settings.get("take_back_changed_days"):
                raise Refused("Pay by the hour is not in use yet.")
            agreed = find_agreed(code)
            if agreed is None:
                raise Refused(f"No agreed amount an hour for {code}.")
            if terms.month is None:
                raise Refused("Confirm their hours for the month first.")
            hours = terms.month["hours"]
            value = agreed.amount * hours
            evidence = f"{hours.normalize():f} hours x {agreed.amount:f}"
        else:
            if rule.settlement_mode != "internal_recovery":
                raise Refused(f"{code} takes loans: it must be a recovery.")
            used.loans = True
            value, evidence = take_loans(rule, done)
        return EmployeeComponentInput(
            component_id=rule.component_id,
            amount=Money(round_money(value, minor_units), currency),
            evidence_ref=evidence[:240],
        )

    worked = service.work_out_lines(
        revision,
        currency_code=currency_code,
        minor_units=minor_units,
        proration_factor=terms.proration,
        resolve_input=amount_of,
        settle=settle,
        after=terms.extra,
    )
    return worked, used


def again(
    revision: PayStructureRevision,
    terms: Terms,
    *,
    currency_code: str,
    minor_units: int,
) -> service.WorkedOut:
    """The payslip worked out from its kept terms alone."""

    def rate(code: str) -> Rate:
        if code not in terms.rates:
            raise Refused(f"The payslip kept no rate {code}.")
        return terms.rates[code]

    def loans(rule: PayStructureRule, done: object) -> tuple[Decimal, str]:
        return terms.loans.get(rule.component_code, (Decimal(0), "loans:none due"))

    def settle(
        lines: tuple[tuple[PayStructureRule, Decimal], ...],
    ) -> tuple[Decimal, ...]:
        left = less_paid(lines, terms.paid, terms)
        return tuple(max(value, Decimal(0)) for value in left)

    worked, _ = work_out(
        revision,
        terms,
        currency_code=currency_code,
        minor_units=minor_units,
        find_agreed=terms.agreed.get,
        find_rate=rate,
        take_loans=loans,
        settle=settle if terms.paid else None,
    )
    return worked


def _n(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _d(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _leave(value: Leave | None) -> list[object] | None:
    return None if value is None else [str(value.days), value.month_days, value.note]


def _leave_back(value: list[Any] | None) -> Leave | None:
    return None if value is None else Leave(Decimal(value[0]), value[1], value[2])


def kept(terms: Terms) -> dict[str, object]:
    """``terms`` as JSON."""
    return {
        "form": FORM,
        "proration": str(terms.proration),
        "sources": {code: list(one) for code, one in terms.sources.items()},
        "settings": dict(terms.settings),
        "final": terms.final,
        "paid": {str(key): str(value) for key, value in terms.paid.items()},
        "wrong": str(terms.wrong),
        "extra": {str(key): str(value) for key, value in terms.extra.items()},
        "days_counted": terms.days_counted,
        "encashed": _leave(terms.encashed),
        "unused": _leave(terms.unused),
        "month": None
        if terms.month is None
        else {key: str(value) for key, value in terms.month.items()},
        "agreed": {
            code: [str(one.amount), one.ref, one.from_day.isoformat()]
            for code, one in terms.agreed.items()
        },
        "rates": {
            code: {
                "from_day": rate.from_day.isoformat(),
                "method": rate.method,
                "percent": _n(rate.percent),
                "periods": rate.periods_a_year,
                "takes_reliefs": rate.takes_reliefs,
                "base_codes": rate.base_codes,
                "less_codes": rate.less_codes,
                "is_tax": rate.is_tax,
                "bands": [[_n(b.up_to), str(b.percent)] for b in rate.bands],
                "reliefs": [
                    [r.name, r.method, _n(r.amount), _n(r.percent), r.base_codes]
                    for r in rate.reliefs
                ],
            }
            for code, rate in terms.rates.items()
        },
        "loans": {
            code: [str(value), words] for code, (value, words) in terms.loans.items()
        },
    }


def read(said: Mapping[str, Any]) -> Terms:
    if said.get("form") != FORM:
        raise Refused("What this payslip was worked out with can't be read.")
    month = said["month"]
    return Terms(
        proration=Decimal(said["proration"]),
        sources={code: SourceOf(*one) for code, one in said["sources"].items()},
        settings=dict(said["settings"]),
        final=said["final"],
        paid={UUID(key): Decimal(value) for key, value in said["paid"].items()},
        wrong=Decimal(said["wrong"]),
        extra={UUID(k): Decimal(v) for k, v in said.get("extra", {}).items()},
        days_counted=said.get("days_counted"),
        encashed=_leave_back(said["encashed"]),
        unused=_leave_back(said["unused"]),
        month=None
        if month is None
        else {key: Decimal(value) for key, value in month.items()},
        agreed={
            code: Agreed(Decimal(one[0]), one[1], date.fromisoformat(one[2]))
            for code, one in said["agreed"].items()
        },
        rates={
            code: Rate(
                code=code,
                from_day=date.fromisoformat(one["from_day"]),
                method=one["method"],
                percent=_d(one["percent"]),
                periods_a_year=one["periods"],
                takes_reliefs=one["takes_reliefs"],
                base_codes=one["base_codes"],
                less_codes=one["less_codes"],
                is_tax=one["is_tax"],
                bands=tuple(Band(_d(b[0]), Decimal(b[1])) for b in one["bands"]),
                reliefs=tuple(
                    Relief(r[0], r[1], _d(r[2]), _d(r[3]), r[4]) for r in one["reliefs"]
                ),
            )
            for code, one in said["rates"].items()
        },
        loans={code: (Decimal(one[0]), one[1]) for code, one in said["loans"].items()},
    )
