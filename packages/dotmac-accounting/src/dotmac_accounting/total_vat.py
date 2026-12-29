"""The VAT that arrives with another application's daily totals (D-606).

The journal of a total books the tax as an amount; a return needs what it was
charged on and at which tax. Those figures are kept with the receipt of the
total and put in this application's tax register, apart from the journal: each
has its own outcome, and only what is still missing is tried again. While some
of a period's figures are not in the register, or a total is missing, its
return is not filed. Nor while a total is open that takes back what no total that
counts sells: its VAT is off the register, which never had it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Check, NothingInstalled, Partner, partner
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    get_spec,
    register_specs,
    resolve,
    resolve_value,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting.models import (
    ControlFigureReceived,
    ReceivedTotal,
    RefusedBooking,
)
from dotmac_accounting.posting_settings import DOMAIN
from dotmac_accounting.service import open_refusals

VAT_REGISTER_POINT: Final = "accounting.vat_register"
#: Why a restored sender's totals are not all read, asked for a period before its
#: return is filed and before its month closes; said by ``totals_flow``. Without it
#: no receipt names an application.
UNREAD: Final[list[Callable[[Session, UUID, date, date], str]]] = []
#: Which total up to a day, not in the ledger, takes back a sale no total that counts
#: holds; said by ``totals_flow`` as well.
NEVER_SOLD: Final[list[Callable[[Session, UUID, date], str]]] = []
#: Whether a sender was ended for good, said by whoever connects the senders.
#: Nobody said so: a silent sender stays reported. One question for the control
#: figures and for the VAT: "still sending?".
#: ``()``: not retired; else the day it was, ``(None,)`` where that is not known.
ENDED: Final[list[Callable[[Session, UUID, str], tuple[date | None, ...]]]] = []
#: The totals that have come and are in no entry, asked by a closing month;
#: said by ``control_figures``, which only an application taking totals loads.
STILL_BOOKING: Final[list[Callable[[Session, UUID, date], list[str]]]] = []


#: The connections the daily totals are on for, each with the day it was
#: switched on; said by ``totals_flow``.
RUNNING: Final[list[Callable[[Session, UUID], list[tuple[str, date | None]]]]] = []


#: The totals a control figure names that never came; said by
#: ``control_figures``.
NEVER_CAME: Final[list[Callable[[Session, UUID, date], list[str]]]] = []


#: What a connection told and was refused: ``(db, tenant_id, connection, list,
#: currency or "") -> words to add to a sentence that something hasn't come``; said by
#: ``control_figures``.
REFUSED: Final[list[Callable[[Session, UUID, str, str, str], str]]] = []
_TOTALS: Final = "daily_totals"
_FIGURES: Final = "control_figures"


#: The days of a period whose VAT stands otherwise in the ledger than in the register,
#: asked by a closing month only; said by ``totals_flow``.
APART: Final[list[Callable[[Session, UUID, date, date], list[Any]]]] = []


def _unread(db: Session, tenant_id: UUID, first: date, last: date) -> str:
    for asked in UNREAD:
        if said := asked(db, tenant_id, first, last):
            return said
    return ""


def _never_came(db: Session, tenant_id: UUID, last: date) -> list[str]:
    return [line for said in NEVER_CAME for line in said(db, tenant_id, last)]


def _because(
    db: Session, tenant_id: UUID, sender: str, resource: str, currency: str = ""
) -> str:
    return "".join(
        asked(db, tenant_id, sender, resource, currency) for asked in REFUSED
    )


def _ended(db: Session, tenant_id: UUID, sender: str) -> tuple[date | None, ...]:
    for said in ENDED:
        if found := said(db, tenant_id, sender):
            return found
    return ()


#: Why nothing of a total's message is taken, its VAT neither: a word this application
#: lacks, or a rest that can't be read; "": it is. Said by ``totals_flow``.
NOT_READ: Final[list[Callable[[object], str]]] = []


#: The keys of a journal line that say a tax was charged.
_TAX_KEYS: Final = frozenset({"tax_code_id", "treatment_code", "unkeyed_reason"})
_NO_FIGURES: Final = (
    "this total carries no VAT figures; the day's VAT is entered by hand"
)


def _pairs(value: object) -> dict[str, str]:
    found = {}
    for part in str(value or "").split(","):
        if not part.strip():
            continue
        theirs, equals, ours = part.partition("=")
        if not (equals and theirs.strip() and ours.strip()):
            raise ValueError("write each as THEIRS=OURS, separated by commas")
        found[theirs.strip()] = ours.strip()
    return found


TOTAL_TAX_WORDS: Final = SettingSpec(
    domain=DOMAIN,
    key="total_tax_words",
    value_type=SettingValueType("string"),
    default="",
    label="Another application's tax codes under other words here",
    description="THEIRS=OURS, separated by commas. Empty: the same word.",
    validator=_pairs,
)
register_specs([TOTAL_TAX_WORDS])


def words(db: Session, tenant_id: UUID) -> Mapping[str, str]:
    return _pairs(resolve(db, TOTAL_TAX_WORDS, tenant_id=tenant_id))


def said_vat(row: ReceivedTotal, content: Mapping[str, Any]) -> None:
    """Keep with the receipt what the total says of VAT."""
    figures = content.get("tax")
    row.figures = figures or None
    row.vat_placed = not figures
    charged = figures is None and any(
        name in _TAX_KEYS for line in content["lines"] for name, _ in line[4]
    )
    row.vat_note = _NO_FIGURES if charged else ""


def vat_of(row: ReceivedTotal) -> Decimal:
    """The VAT of its figures; one taken back counts the other way."""
    return sum(
        (-Decimal(f[8]) if f[6] else Decimal(f[8]) for f in row.figures or ()),
        Decimal(0),
    )


def register_name(row: ReceivedTotal) -> str:
    """What the register knows its total by: the sender's own, so that by a second
    connection it adds nothing."""
    return f"total:{row.total_id or f'{row.sender}:{row.currency}:{row.number}'}"


def tax_register() -> Any:
    """None: there is no tax register here."""
    try:
        return partner(VAT_REGISTER_POINT)
    except NothingInstalled:
        return None


def bring(
    db: Session, tenant_id: UUID, row: ReceivedTotal, wanted: bool, now: datetime
) -> tuple[bool, str]:
    """The register holds what ``row``'s total says of VAT, or nothing of it:
    what is missing is put in, or the exact opposite of what stands. Each time
    under a reference of its own, or the register would add nothing."""
    register = tax_register()
    if register is None:
        return False, "there is no tax register here"
    total = register_name(row)
    figures, put, taken = register.standing(db, tenant_id, total)
    if wanted == (put > taken):
        return True, ""
    if wanted:
        # the words its VAT was taken in under, as its entry
        mapped = words(db, tenant_id) if row.tax_words is None else row.tax_words
        figures = [[*f[:2], mapped.get(f[2], f[2]), *f[3:]] for f in row.figures or ()]
        ref, turn = total, put
    else:
        figures = [[*f[:6], not f[6], *f[7:]] for f in figures]
        ref, turn = f"{total}:left-out", taken
    return register.record(
        db,
        tenant_id,
        source_ref=f"{ref}:{turn + 1}" if turn else ref,
        figures=figures,
        now=now,
    )


def place(db: Session, tenant_id: UUID, row: ReceivedTotal, now: datetime) -> None:
    """Offer the register what has no outcome yet. Nothing is dropped."""
    if row.vat_placed or row.held or not row.figures:
        return
    if row.counts is False:
        return  # a person said it does not count
    if unread := next(filter(None, (asked(row.message) for asked in NOT_READ)), ""):
        placed, note = False, unread
    else:
        placed, note = bring(db, tenant_id, row, True, now)
    row.vat_placed = placed
    why = note if placed else f"VAT not in the register: {note}"
    row.vat_note = why[:500] if note else ""
    db.flush()


def put_in(db: Session, tenant_id: UUID, row: ReceivedTotal, now: datetime) -> str:
    """For a person's press: what ``row`` says of VAT stands in the register, or
    why not, "" where it does. Without a register it is noted, as in `place`."""
    if not row.figures:
        return ""
    row.vat_placed = False
    place(db, tenant_id, row, now)
    return "" if row.vat_placed or tax_register() is None else row.vat_note


def take_out(db: Session, tenant_id: UUID, row: ReceivedTotal, now: datetime) -> str:
    """What stands of ``row`` in the register, put there once more as taken back
    (D-2012). "": done, else why not."""
    done, note = bring(db, tenant_id, row, False, now)
    return "" if done else str(note)


def offer_vat_job(db: Session, scope: Any, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    placed = waiting = 0
    if tenant_id is not None:
        row = ReceivedTotal
        for found in db.scalars(
            select(row)
            .where(row.tenant_id == tenant_id, row.vat_placed.is_(False))
            .order_by(row.sender, row.currency, row.number)
        ).all():
            place(db, tenant_id, found, datetime.now(UTC))
            placed += found.vat_placed
            waiting += not found.vat_placed
    return JobOutcome(counters={"vat_placed": placed, "vat_waiting": waiting})


def _days_differ(db: Session, tenant_id: UUID) -> str:
    """The hand-over day here and the one each sender's newest control figure
    says; tax's setting, read by name."""
    domain = SettingDomain("tax")
    try:
        get_spec(domain, "returns_filed_from")
    except KeyError:
        return ""
    here = str(
        resolve_value(db, domain, "returns_filed_from", tenant_id=tenant_id) or ""
    )
    figure = ControlFigureReceived
    newest: dict[str, str | None] = {}
    for sender, content in db.execute(
        select(figure.sender, figure.content)
        .where(figure.tenant_id == tenant_id)
        .order_by(figure.received_at, figure.number)
    ):
        newest[sender] = content.get("vat_from", newest.get(sender))
    for there in newest.values():
        if there is not None and there != here:
            return (
                f"the sending application hands VAT over from {there or 'no day'}, "
                f"here it is {here or 'no day'}: set the same day in both"
            )
    return ""


def _filing_stops(db: Session, tenant_id: UUID, first: date, last: date) -> str:
    if differ := _days_differ(db, tenant_id):
        return differ
    row = ReceivedTotal
    until = (row.tenant_id == tenant_id, row.day.is_(None) | (row.day <= last))
    waiting = set(
        db.scalars(
            select(row.id).where(
                *until,
                (row.vat_placed.is_(False) & row.counts.is_not(False))
                | (row.held != ""),
            )
        )
    )
    listed = db.execute(
        select(row.id, row.listed).where(*until, row.listed.is_not(None))
    ).all()
    if listed:
        still = {
            str(one)
            for one in db.scalars(
                open_refusals(tenant_id)
                .where(RefusedBooking.id.in_({UUID(line) for _, line in listed}))
                .with_only_columns(RefusedBooking.id)
            )
        }
        waiting |= {one for one, line in listed if line in still}
    for open_in in NEVER_SOLD:
        if still_open := open_in(db, tenant_id, last):
            return still_open
    if waiting:
        return (
            f"{len(waiting)} daily total(s) have VAT that is not in the register "
            "yet, or are open after a restore of the sender"
        )
    if unread := _unread(db, tenant_id, first, last):
        return unread
    for sender, currency, low, high, count in db.execute(
        select(
            row.sender,
            row.currency,
            func.min(row.number),
            func.max(row.number),
            # a restored sender uses a number twice
            func.count(row.number.distinct()),
        )
        .where(row.tenant_id == tenant_id)
        .group_by(row.sender, row.currency)
    ):
        if high - low + 1 != count:
            return (
                f"a {currency} daily total from the sending application has not "
                "arrived: its VAT is missing"
                + _because(db, tenant_id, sender, _TOTALS, currency)
            )
    if missing := _not_all_here(db, tenant_id, first, last):
        return missing
    # a later number can reach the figure's highest, so no gap shows
    if lost := _never_came(db, tenant_id, last):
        more = f" (and {len(lost) - 1} more)" if len(lost) > 1 else ""
        return f"{lost[0]}: VAT is missing{more}"
    return ""


def replaced(db: Session, tenant_id: UUID) -> set[str]:
    """The connections another one has taken over: of the same application, with
    a later figure, holding every total the old one received and every number
    per currency up to the old one's last figure's highest. Whoever can't be
    told so is still asked."""
    row, figure = ReceivedTotal, ControlFigureReceived
    application: dict[str, str] = {}
    totals: dict[str, set[str]] = {}
    numbers: dict[str, set[tuple[str, int]]] = {}
    for sender, of, currency, number, total in db.execute(
        select(
            row.sender, row.application, row.currency, row.number, row.total_id
        ).where(row.tenant_id == tenant_id)
    ):
        totals.setdefault(sender, set()).add(total or f"{currency}:{number}")
        numbers.setdefault(sender, set()).add((currency, number))
        if of:
            application[sender] = of
    latest: dict[str, tuple[datetime, dict]] = {}
    for sender, of, at, content in db.execute(
        select(figure.sender, figure.application, figure.received_at, figure.content)
        .where(figure.tenant_id == tenant_id)
        .order_by(figure.received_at, figure.number)
    ):
        latest[sender] = (at, content)
        if of:
            application[sender] = of

    def takes_over(new: str, old: str) -> bool:
        at, content = latest.get(old, (None, {}))
        return (
            new != old
            and application.get(new) == application[old]
            and new in latest
            and (at is None or latest[new][0] > at)
            and totals.get(old, set()) <= totals.get(new, set())
            and all(
                (currency, number) in numbers.get(new, set())
                for currency, high in dict(content.get("high", {})).items()
                for number in range(1, high + 1)
            )
        )

    return {
        old for old in application if any(takes_over(new, old) for new in application)
    }


def _spoke(db: Session, tenant_id: UUID, application: str | None = None) -> set[str]:
    """Every connection that has said anything, an empty figure too; of one
    ``application`` only."""
    found: set[str] = set()
    for of in (ReceivedTotal, ControlFigureReceived):
        query = select(of.sender).where(of.tenant_id == tenant_id)
        if application is not None:
            query = query.where(of.application == application)
        found |= set(db.scalars(query.distinct()))
    return found


def _latest(db: Session, tenant_id: UUID, sender: str) -> dict[str, Any] | None:
    """What the connection's newest control figure says."""
    figure = ControlFigureReceived
    return db.scalar(
        select(figure.content)
        .where(figure.tenant_id == tenant_id, figure.sender == sender)
        .order_by(figure.received_at.desc(), figure.number.desc())
        .limit(1)
    )


def _owes_nothing(first: date, day: date, gone: date | None) -> bool:
    """A connection a person retired on ``gone`` owes nothing for a period that
    begins after its last figure's ``day`` and after the day it was retired: it may
    have sold until then. Never where that day is not known."""
    return gone is not None and first > max(day, gone)


def retired_before(db: Session, tenant_id: UUID, application: str, first: date) -> bool:
    """Every connection the application spoke by was retired for good and owes
    nothing from ``first`` on (F1). One only switched off, or without a control
    figure, still owes."""
    asked = _spoke(db, tenant_id, application) - replaced(db, tenant_id)
    for sender in asked:
        latest = _latest(db, tenant_id, sender)
        retired = _ended(db, tenant_id, sender)
        if not (
            latest
            and retired
            and _owes_nothing(first, date.fromisoformat(latest["day"]), retired[0])
        ):
            return False
    return bool(asked)


def _not_all_here(db: Session, tenant_id: UUID, first: date, last: date) -> str:
    """Each sending connection has said, by its control figure, that nothing
    more is to come up to the end of the period. A connection that is
    `replaced` is not asked."""
    row = ReceivedTotal
    highest: dict[tuple[str, str], int] = {}
    for sender, currency, number in db.execute(
        select(row.sender, row.currency, row.number).where(row.tenant_id == tenant_id)
    ):
        at = (sender, currency)
        highest[at] = max(number, highest.get(at, 0))
    spoke = _spoke(db, tenant_id)
    for sender in sorted(spoke - replaced(db, tenant_id)):
        latest = _latest(db, tenant_id, sender)
        missing = (
            "the sending application's control figure for the end of the "
            "period has not arrived: more VAT may still come"
        )
        if latest is None:
            return missing + _because(db, tenant_id, sender, _FIGURES)
        day = date.fromisoformat(latest["day"])
        if day < last:
            retired = _ended(db, tenant_id, sender)
            if not retired:
                return missing + _because(db, tenant_id, sender, _FIGURES)
            gone = retired[0]
            if not _owes_nothing(first, day, gone):
                on = "a day not known" if gone is None else gone.isoformat()
                return (
                    f"the sending connection was retired on {on} and its last "
                    f"control figure goes up to {day.isoformat()}: what it sold "
                    "after that is not said"
                )
            if any(
                dict(latest["high"]).get(currency, 0) < number
                for (name, currency), number in highest.items()
                if name == sender
            ):
                return (
                    "the sending connection is retired and totals came after "
                    f"its last control figure of {day.isoformat()}"
                )
        for currency, number in dict(latest["high"]).items():
            if highest.get((sender, currency), 0) < number:
                return (
                    f"the {currency} daily totals up to number {number} have not "
                    "all arrived: VAT is missing"
                    + _because(db, tenant_id, sender, _TOTALS, currency)
                )
    for asked in RUNNING:
        for connection, day in asked(db, tenant_id):
            # one switched on after the period owes nothing for it
            if connection not in spoke and (day is None or day <= last):
                on = "" if day is None else f", on since {day.isoformat()},"
                return (
                    f"a sending connection{on} has sent no daily total and no "
                    "control figure: what was sold by it is not said"
                    + _because(db, tenant_id, connection, _TOTALS)
                )
    return ""


FILING_CHECK: Final = Check("accounting_total_vat", _filing_stops)


class _TotalVat:
    """Listed with its month, never a stop: what of a total's VAT a person has
    to look at."""

    code = "accounting_total_vat"
    label = "VAT of daily totals to look at"
    right = "accounting.report.read"
    level = None

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[tuple[str, str, str]]:
        row = ReceivedTotal
        differ = _days_differ(db, tenant_id)
        return ([(differ, "", "")] if differ else []) + [
            (f"{day.isoformat()} {currency} total {number}: {note}", "", "")
            for day, currency, number, note in db.execute(
                select(row.day, row.currency, row.number, row.vat_note)
                .where(
                    row.tenant_id == tenant_id,
                    row.vat_note != "",
                    row.day.between(first, last),
                )
                .order_by(row.day, row.number)
            )
        ]


MONTH_ITEM: Final = Partner("accounting_total_vat", _TotalVat())

__all__ = [
    "FILING_CHECK",
    "MONTH_ITEM",
    "TOTAL_TAX_WORDS",
    "VAT_REGISTER_POINT",
    "bring",
    "offer_vat_job",
    "place",
    "put_in",
    "register_name",
    "said_vat",
    "take_out",
    "tax_register",
    "vat_of",
    "words",
]
