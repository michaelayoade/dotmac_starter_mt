"""One day's kept bookings as one total, where accounting is not installed.

What is kept and not yet sent (`booking.kept_not_sent`), of whatever module, is
summed per day, currency, rate and owning module by account or role. The total names its
members and is stored in the same save that marks them sent, so a document is in
exactly one total. A document in another currency than the company's is not
summed: it goes by itself, with its own rate, under its own identity, with what
it pays off, so that the books can hold it and work out the currency difference
(D-366). A taking back names the totals it takes back from. A day is totalled
once it is over. Nothing is worked out a
second time. A total never changes; the accounting application reads it through
the integrator and books it (``book_daily_total``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import KeptOrder, has_books, kept_not_sent, mark_sent
from dotmac_kernel.display import company_day
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    get_spec,
    register_specs,
    resolve,
    resolve_value,
)
from dotmac_posting_contracts import DAILY_TOTAL_WORDS, TAX_CODE_ID
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import control_figure, models, vat_sent

#: One message: above this nothing is sent and the run says so.
MAX_LINES: Final = 500


def _somebody_files(db: Any, tenant_id: UUID | None, value: object) -> None:
    """With the totals off, this application must file its own returns. Tax's
    setting is read by name: billing imports nothing of tax here."""
    if value or tenant_id is None:
        return
    domain = SettingDomain("tax")
    try:
        get_spec(domain, "returns_filed_here")
    except KeyError:
        return
    if not resolve_value(db, domain, "returns_filed_here", tenant_id=tenant_id):
        raise ValueError(
            "nobody would file the tax return: set 'Tax returns are filed here' "
            "to on first"
        )


DAILY_TOTALS_ON = SettingSpec(
    domain=SettingDomain("billing"),
    key="daily_totals_on",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Make a daily total for the accounting application",
    write_check=_somebody_files,
)
register_specs([DAILY_TOTALS_ON])


class DailyTotalRefused(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _worded(lines: list[Any], said: dict[str, str]) -> list[Any]:
    """Orders kept before taxes went by their word still name the id."""
    return [
        [
            account,
            debit,
            credit,
            dimensions,
            [
                [name, said.get(value, value) if name == TAX_CODE_ID else value]
                for name, value in keys
            ],
        ]
        for account, debit, credit, dimensions, keys in lines
    ]


def _without_vat(db: Session, tenant_id: UUID) -> date | None:
    """The last day that went in a total made without VAT figures: those days
    are entered by a person, nothing of them is sent later by itself."""
    total = models.DailyTotalMade
    days = [
        day
        for day, content in db.execute(
            select(total.day, total.content)
            .where(total.tenant_id == tenant_id)
            .execution_options(yield_per=100)
        )
        if "tax" not in content
    ]
    return max(days, default=None)


def total_content(orders: Sequence[KeptOrder]) -> tuple[list[Any], list[Any]]:
    """The summed lines and the members of one total. The two sides stay apart;
    a taking back counts with its sides swapped."""
    sums: dict[str, list[Decimal]] = {}
    for order in orders:
        # What a line pays off has no place in a sum: see ``single_content``.
        for account, debit, credit, dimensions, keys, *_ in order.entry["lines"]:
            sides = (Decimal(debit), Decimal(credit))
            if order.part == "end":
                sides = (sides[1], sides[0])
            side = "debit" if sides[0] else "credit"
            key = json.dumps([account, dimensions, keys, side])
            held = sums.setdefault(key, [Decimal(0), Decimal(0)])
            held[0] += sides[0]
            held[1] += sides[1]
    lines = []
    for key in sorted(sums):
        account, dimensions, keys, _ = json.loads(key)
        debit, credit = sums[key]
        lines.append([account, _text(debit), _text(credit), dimensions, keys])
    members = sorted(
        [order.owner, order.kind, str(order.order_id), order.part] for order in orders
    )
    return lines, members


def single_content(order: KeptOrder) -> tuple[list[Any], dict[str, Any]]:
    """One foreign document by itself: its own lines, unsummed, and in ids only
    what it is and what its lines pay off."""
    lines: list[Any] = []
    settles: list[Any] = []
    for index, line in enumerate(order.entry["lines"]):
        account, debit, credit, dimensions, keys, *paid = line
        if order.part == "end":
            debit, credit = credit, debit
        lines.append([account, debit, credit, dimensions, keys])
        if paid and order.part == "book":
            settles.append([index, *paid[0]])
    said: dict[str, Any] = {}
    # a taking back is not the document: it must not book under its identity
    if order.part == "book":
        said["document"] = [order.kind, str(order.document_id)]
    else:
        # the receiver takes back what it booked beside the document too: its
        # currency difference (D-611)
        said["undoes"] = [order.kind, str(order.document_id)]
    if settles:
        said["settles"] = settles
    return lines, said


def _pays_off(order: KeptOrder) -> bool:
    return any(len(line) > 5 for line in order.entry["lines"])


def _taken_back_from(
    db: Session, tenant_id: UUID, currency: str, orders: Sequence[KeptOrder]
) -> list[int]:
    """The numbers of the totals that held what is now taken back."""
    sought = {
        (order.owner, str(order.order_id)) for order in orders if order.part == "end"
    }
    if not sought:
        return []
    total = models.DailyTotalMade
    numbers: set[int] = set()
    for number, content in db.execute(
        select(total.number, total.content)
        .where(total.tenant_id == tenant_id, total.currency == currency)
        .order_by(total.number.desc())
        .execution_options(yield_per=100)
    ):
        for owner, _, order_id, part in content["members"]:
            if part == "book" and (owner, order_id) in sought:
                sought.discard((owner, order_id))
                numbers.add(number)
        if not sought:
            break
    return sorted(numbers)


def _day_of(order: KeptOrder) -> date:
    if order.part == "end":
        assert order.ended_on is not None
        return order.ended_on
    return date.fromisoformat(order.entry["day"])


def make_daily_totals(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Total every day that is over and has something unsent; a day without
    documents makes none. A document that comes in later makes a further total
    for its day, under the next number. Returns how many totals were made. The
    caller commits."""
    today = company_day(db, tenant_id, now)
    groups: dict[tuple[date, bool, str, str, str, str], list[KeptOrder]] = {}
    for order in kept_not_sent(db, tenant_id):
        day = _day_of(order)
        # a taking back of what this app's own books hold waits for them, and is
        # not said to others, who never had it
        if day < today and order.entry["lines"] and not order.here:
            rate = order.entry.get("rate") or ""
            # a rate is said only of another currency: each of those by itself
            alone = f"{order.order_id}:{order.part}" if rate else ""
            # what pays off comes after what it pays off, to be booked after it
            after = bool(rate) and _pays_off(order)
            key = (day, after, order.entry["currency"], rate, order.owner, alone)
            groups.setdefault(key, []).append(order)
    made = 0
    # the VAT of those days, each entry of the register once; None: no register
    register = vat_sent.facts()
    figures = (
        None
        if register is None
        else register.take(
            db, tenant_id, before=today, after=_without_vat(db, tenant_id), now=now
        )
    )
    vat: dict[tuple[date, str], list[list[Any]]] = {}
    for figure in figures or ():
        vat.setdefault((date.fromisoformat(figure[1]), figure[0]), []).append(figure)
    for (day, _, currency, rate, owner, alone), orders in sorted(groups.items()):
        lines, members = total_content(orders)
        said: dict[str, Any] = {}
        if alone:
            lines, said = single_content(orders[0])
        if any(order.may_post_later for order in orders):
            said["may_post_later"] = True  # a sale is in it
        if len(lines) > MAX_LINES:
            raise DailyTotalRefused("too_many_lines")
        words = vat_sent.words(
            db,
            tenant_id,
            {v for line in lines for n, v in line[4] if n == TAX_CODE_ID},
        )
        lines = _worded(lines, words)
        if figures is not None:
            # said with the day's first total in the company's own currency
            said["tax"] = [] if rate else vat.pop((day, currency), [])
        earlier = _taken_back_from(db, tenant_id, currency, orders)
        if earlier:
            said["takes_back"] = earlier
        _store(db, tenant_id, owner, day, currency, rate, lines, members, said, now)
        mark_sent(db, tenant_id, orders)
        made += 1
    # VAT of a day with nothing else to send still goes, in a total of its own
    for (day, currency), rows in sorted(vat.items()):
        _store(db, tenant_id, "billing", day, currency, "", [], [], {"tax": rows}, now)
        made += 1
    return made


def _store(
    db: Session,
    tenant_id: UUID,
    owner: str,
    day: date,
    currency: str,
    rate: str,
    lines: list[Any],
    members: list[Any],
    said: dict[str, Any],
    now: datetime,
) -> None:
    total = models.DailyTotalMade
    # The unique rule on the number refuses a second run at the same time.
    last = db.scalar(
        select(func.max(total.number)).where(
            total.tenant_id == tenant_id, total.currency == currency
        )
    )
    number = (last or 0) + 1
    content = {
        "number": number,
        "owner": owner,  # whose roles the lines name
        "day": day.isoformat(),
        "currency": currency,
        "rate": rate or None,
        "lines": lines,
        "members": members,
        **said,
    }
    if set(content) - DAILY_TOTAL_WORDS.keys():
        raise DailyTotalRefused("unknown_word")
    db.add(
        total(
            tenant_id=tenant_id,
            number=number,
            day=day,
            currency=currency,
            content=content,
            checksum=fingerprint_of(content),
            made_at=now,
        )
    )
    db.flush()


def get_daily_totals(
    db: Session, tenant_id: UUID, *, currency: str, after: int = 0, limit: int = 50
) -> tuple[dict[str, Any], ...]:
    """The totals after number ``after``, in order: what the other app reads."""
    total = models.DailyTotalMade
    rows = db.scalars(
        select(total)
        .where(
            total.tenant_id == tenant_id,
            total.currency == currency,
            total.number > after,
        )
        .order_by(total.number)
        .limit(max(1, min(limit, 500)))
    )
    return tuple({**row.content, "checksum": row.checksum} for row in rows)


def daily_total_job(db: Session, scope: Any, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    # an app with its own books sends nothing on: what they refused stays theirs
    if (
        tenant_id is None
        or has_books()
        or not resolve(db, DAILY_TOTALS_ON, tenant_id=tenant_id)
    ):
        return JobOutcome(counters={"totals": 0})
    # A total made without the register would count its day as one a person
    # enters, and its VAT would never be sent: every day waits, with the control
    # figure, whose tax lines would not be worded either.
    if vat_sent.switched_off():
        return JobOutcome(counters={"totals": 0, "waits_for_tax": 1})
    before = kept_not_sent(db, tenant_id)
    high = control_figure.highest_totals(db, tenant_id)
    made = make_daily_totals(db, tenant_id, context.started_at)
    rows, failed = control_figure.make_control_figure_apart(
        db, tenant_id, context.started_at, before, high
    )
    return JobOutcome(
        counters={
            "totals": made,
            "control_figures": rows,
            "control_figures_failed": int(failed),
        }
    )
