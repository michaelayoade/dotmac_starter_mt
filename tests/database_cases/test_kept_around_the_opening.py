"""D-2505, D-2506: what was kept while Accounting was off, and the books that begin
later. Written, never run.

The claim C of 25 (thousand) is of the 7th, its payment P of the 10th, taken back on
the 12th, paid again by Q on the 14th, all entered in that order while Accounting is
off. A set of opening balances of the 7th holds the debt, one of the 10th the money
paid. The rows are those of impact/starter-kept-bookings.md, section 9: each gives
the entries by name and day, and what stands on (travel, owed, bank, retained).

Real: the keeper, the ledger, its commands, the opening balances' own steps and the
button. Stand-in: only which of the two ledgers is bound, as switching Accounting off
binds the keeper.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

import pytest
from dotmac_accounting.money_checks import _still_to_come
from dotmac_accounting.posting_settings import CLOSED_PERIOD_POLICY, NEXT_OPEN_PERIOD
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from sqlalchemy import event

from tests.database_cases.kept_books import (
    PRESSER,
    Company,
    book_opening,
    last_month,
)
from tests.database_cases.shared import REFUSALS, Press, at_once, needs
from tests.scenarios.books import ACCOUNTANT, HEAD, open_year
from tests.scenarios.journey import act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import JOURNAL_POSTER


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("accounting")


@pytest.fixture
def company(cast: Cast) -> Company:
    return Company(cast)


def _kept(company: Company, *steps: str) -> None:
    for step in steps:
        if step == "C":
            company.claim("C", last_month(7))
        elif step == "P":
            company.pay("P", "C", last_month(10))
        elif step == "R":
            company.take_back("P", last_month(12))
        else:
            company.pay("Q", "C", last_month(14))


def _opened(company: Company, day: int) -> None:
    """The balances a person reads from the old books: from the 10th on, but not on
    the 12th and 13th, the bank has paid; before that the debt is open."""
    if day in (7, 12, 13):
        company.opening(last_month(day), owed=-25, retained=25)
    else:
        company.opening(last_month(day), bank=-25, retained=25)


#: Row 1: both entries of what was taken back, each on its own day.
WHOLE = [("C", 7), ("P", 10), ("P back", 12), ("Q", 14)]
ALL = ("C", "P", "R", "Q")


def _heard(refusal: BaseException | None) -> str:
    """The words of it: the text of an `ActionRefused` is only its code."""
    word = getattr(refusal, "word", None)
    return str(refusal) if word is None else str(word.default)


def _refused(work: Callable[[], None], said: str) -> None:
    with pytest.raises(REFUSALS) as caught:
        work()
    assert said in _heard(caught.value), repr(caught.value)


# ── the table ────────────────────────────────────────────────────────────────


def test_row_1_both_entries_each_on_its_own_day(company: Company) -> None:
    _kept(company, *ALL)
    assert company.stands() == (0, 0, 0, 0), "booked while no accounts were kept"
    company.press()
    assert company.entries() == WHOLE
    assert company.stands() == (25, 0, -25, 0)
    assert company.waiting() == 0
    # pressed again: nothing is booked a second time
    company.press()
    assert company.entries() == WHOLE


BACK = ("P against the opening", 12)
ENDS_RIGHT = (0, 0, -25, 25)


@pytest.mark.parametrize(
    ("day", "entries"),
    [
        pytest.param(7, WHOLE[1:], id="row 2"),
        pytest.param(10, [BACK, ("Q", 14)], id="row 3"),
        pytest.param(12, [("Q", 14)], id="row 6, the 12th"),
        pytest.param(13, [("Q", 14)], id="row 6, the 13th"),
        pytest.param(20, [], id="row 7"),
    ],
)
def test_rows_2_3_6_7_whatever_day_the_books_begin(
    company: Company, day: int, entries: list[tuple[str, int]]
) -> None:
    _kept(company, *ALL)
    _opened(company, day)
    company.press()
    assert company.entries() == entries
    assert company.stands() == ENDS_RIGHT
    assert company.waiting() == 0
    company.press()
    assert company.entries() == entries


def test_row_4_paid_before_and_given_back_after(company: Company) -> None:
    _kept(company, "C", "P", "R")
    _opened(company, 10)
    company.press()
    assert company.entries() == [BACK]
    assert company.stands() == (0, -25, 0, 25)


def test_only_an_entry_of_the_press_has_the_kept_order(company: Company) -> None:
    """D-2557: the other was booked at once, in whatever order it was told then; the
    press only finds it, and must not say more of it."""
    _kept(company, "C")
    company.claim("at once", last_month(8))
    company.book_at_once("at once")
    company.press()
    assert company.entries() == [("C", 7), ("at once", 8)]
    assert company.made_from_kept("C")
    assert not company.made_from_kept("at once")
    assert company.waiting() == 0


def test_row_5_the_same_in_two_presses(company: Company) -> None:
    _kept(company, "C", "P")
    _opened(company, 10)
    company.press()
    assert company.entries() == []
    assert company.stands() == ENDS_RIGHT
    _kept(company, "R")
    company.press()
    assert company.entries() == [BACK]
    assert company.stands() == (0, -25, 0, 25)
    _kept(company, "Q")
    company.press()
    assert company.entries() == [BACK, ("Q", 14)]
    assert company.stands() == ENDS_RIGHT


def test_row_8_a_taking_back_entered_after_the_set(company: Company) -> None:
    """Dated the 12th, but the balances of the 13th were booked before anybody
    entered it: they hold the money as paid."""
    _kept(company, "C", "P")
    company.opening(last_month(13), bank=-25, retained=25)
    _kept(company, "R")
    company.press()
    assert company.entries() == [BACK]
    assert company.stands() == (0, -25, 0, 25)
    # with Accounting on it is paid again
    company.pay("Q", "C", last_month(14), off=False)
    assert company.stands() == ENDS_RIGHT


def test_row_9_a_claim_never_paid_is_taken_back(company: Company) -> None:
    _kept(company, "C")
    company.take_back("C", last_month(12))
    _opened(company, 7)
    company.press()
    assert company.entries() == [("C against the opening", 12)]
    assert company.stands() == (0, 0, 0, 0)


def test_row_10_no_set_on_or_after_an_entry(company: Company) -> None:
    _kept(company, "C", "P", "R")
    company.press()
    assert company.entries() == WHOLE[:3]
    assert company.stands() == (25, -25, 0, 0)

    said = f"day before the first: 6 {last_month(7):%B %Y}"
    for name, day in (("tenth", 10), ("same day", 7)):
        _refused(
            partial(company.opening, last_month(day), name, bank=-25, retained=25),
            said,
        )
    assert company.stands() == (25, -25, 0, 0)
    company.opening(last_month(6), "sixth", bank=5, retained=-5)
    assert company.stands() == (25, -25, 5, -5)


def test_row_11_the_claim_was_booked_before_it_was_switched_off(
    company: Company,
) -> None:
    company.claim("C", last_month(7), off=False)
    _kept(company, "P", "R", "Q")
    company.press()
    assert company.entries() == WHOLE
    assert company.stands() == (25, 0, -25, 0)


def test_row_12_what_was_booked_is_reversed_not_booked_again(
    company: Company,
) -> None:
    company.claim("C", last_month(7), off=False)
    company.pay("P", "C", last_month(10), off=False)
    _kept(company, "R", "Q")
    company.press()
    assert company.entries() == WHOLE
    assert company.stands() == (25, 0, -25, 0)


def test_row_13_an_old_document_entered_once_the_books_run(company: Company) -> None:
    """The books begin with the year; a claim of 28 December is entered in January
    or later. It is booked in December."""
    december = date(last_month(1).year - 1, 12, 28)
    with company.cast.staff(company.admin, frozenset()) as ctx:
        open_year(ctx, company.held, december.year, company.key)
    company.opening(december.replace(day=31), bank=5, retained=-5)
    company.claim("C", december)
    company.press()
    assert company.entries() == [("C", 28)]
    assert company.stands() == (25, -25, 5, -5)


def test_row_14_a_set_taken_back_keeps_the_boundary(company: Company) -> None:
    _kept(company, *ALL)
    company.opening(last_month(10), bank=-20, retained=20)
    company.press()
    booked = [BACK, ("Q", 14)]
    assert company.entries() == booked
    company.opening_taken_back(last_month(10))
    company.press()
    assert company.entries() == booked, "nothing left to the opening comes back"
    company.opening(last_month(10), "corrected", bank=-25, retained=25)
    company.press()
    assert company.entries() == booked
    assert company.stands() == ENDS_RIGHT


@pytest.mark.parametrize("when", ["before the second", "after it", "both"])
def test_row_15_the_first_set_decides_not_the_press(
    company: Company, when: str
) -> None:
    company.opening(last_month(10), bank=5, retained=-5)
    company.claim("late", last_month(9))
    if when != "after it":
        company.press()
    company.opening(last_month(10), "second", owed=-3, travel=3)
    if when != "before the second":
        company.press()
    assert company.entries() == [("late", 9)]
    assert company.stands() == (28, -28, 5, -5)


# ── the day the books begin ──────────────────────────────────────────────────


def test_every_set_is_of_the_first_ones_day(company: Company) -> None:
    company.opening(last_month(10), bank=5, retained=-5)
    said = (
        f"The books begin on 11 {last_month(1):%B %Y}: opening balances are those "
        f"of 10 {last_month(1):%B %Y}."
    )
    for day in (9, 11):
        _refused(
            partial(company.opening, last_month(day), f"of {day}", owed=-1),
            said,
        )
    # taken back on its own day only, and its replacement is held to it too
    _refused(
        lambda: company.opening_taken_back(last_month(12)), "taken back on their own"
    )
    assert company.stands() == (0, 0, 5, -5)
    company.opening_taken_back(last_month(10))
    assert company.stands() == (0, 0, 0, 0)
    # with no set standing and nothing left to it, the day may be moved
    company.opening(last_month(9), "other", owed=-1, retained=1)
    assert company.stands() == (0, -1, 0, 1)


def _held(company: Company, day: int, name: str = "all") -> None:
    """The balances of the wrong day and, corrected, of the right one: the claim is
    owed, the cost is in what was earned before."""
    company.opening(last_month(day), name, owed=-25, retained=25)


def _typed_wrongly(company: Company, day: int) -> None:
    _held(company, day, "wrong")
    company.opening_taken_back(last_month(day), "wrong")


def test_a_wrong_first_day_can_be_moved(company: Company) -> None:
    """D-2559. The 10th was typed for the 20th; the claim of the 15th is in the
    balances of the 20th and is not booked beside them."""
    company.claim("C", last_month(15))
    _typed_wrongly(company, 10)
    _held(company, 20)
    company.press()
    assert company.entries() == []
    assert company.stands() == (0, -25, 0, 25)


def test_a_wrong_first_day_can_be_moved_to_an_earlier_one(company: Company) -> None:
    company.claim("C", last_month(15))
    _typed_wrongly(company, 20)
    company.opening(last_month(10), bank=5, retained=-5)
    company.press()
    assert company.entries() == [("C", 15)]
    assert company.stands() == (25, -25, 5, -5)


def test_a_refused_document_is_no_part_of_the_first_balances(
    company: Company,
) -> None:
    """D-2555: refused on the 8th for want of an account. The balances of the 10th
    hold it; booked again after them it would be owed twice."""
    company.refused("C", last_month(8))
    document = company.documents["C"][1]
    _refused(
        partial(_held, company, 10, "tenth"),
        f"expenses claim {document} of 8 {last_month(8):%B %Y} was refused",
    )
    assert company.stands() == (0, 0, 0, 0)
    # taken back in its module, it waits no more
    company.take_back("C", last_month(9), off=False)
    company.opening(last_month(10), owed=-25, retained=20)
    # one that is refused once the books run is theirs, whatever its day
    company.refused("late", last_month(8))
    company.opening(last_month(10), "second", bank=5)
    assert company.stands() == (0, -25, 5, 20)


def test_a_refused_total_is_no_part_of_the_first_balances(company: Company) -> None:
    """A daily total can't be taken back here: the sentence gives the other way
    out, and it goes."""
    company.refused("T", last_month(8), kind="daily_total", total=1)
    before = f"the day before it: 7 {last_month(7):%B %Y}."
    _refused(partial(_held, company, 10, "tenth"), before)
    company.opening(last_month(7), bank=5, retained=-5)
    assert company.stands() == (0, 0, 5, -5)


def test_a_document_refused_after_the_first_day_stops_nothing(
    company: Company,
) -> None:
    company.refused("C", last_month(11))
    company.opening(last_month(10), bank=5, retained=-5)
    assert company.stands() == (0, 0, 5, -5)


def _approved_journal(company: Company) -> None:
    """A journal by hand, 5 of travel from the bank, for the 8th; not posted."""
    cast, held, key = company.cast, company.held, f"{company.key}:journal"
    sides = (("own:travel", "5000.00", ""), ("own:bank", "", "5000.00"))
    with cast.acting(*ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:make",
            "journal",
            "journal",
            given={
                "posting_date": last_month(8).isoformat(),
                "description": "made up",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {"account_id": held.ids[name], "debit": debit, "credit": credit}
                    for name, debit, credit in sides
                ]
            },
        )
        act(ctx, held, f"{key}:send", "journal", "journal", "send_in")
    with cast.acting(*HEAD) as ctx:
        act(ctx, held, f"{key}:approve", "journal", "journal", "approve")


def _post_journal(company: Company, ctx: ListContext) -> None:
    key = f"{company.key}:journal:post"
    act(ctx, company.held, key, "journal", "journal", "post")


def test_a_journal_that_waited_while_the_books_began(company: Company) -> None:
    """D-2535: written for the 8th and approved, not posted. The balances of the
    10th were read from the old books, which have it; posted, it counts twice."""
    _approved_journal(company)
    company.opening(last_month(10), bank=-5, retained=5)

    def post() -> None:
        with company.cast.acting(*ACCOUNTANT) as ctx:
            _post_journal(company, ctx)

    _refused(post, f"The books begin on 11 {last_month(11):%B %Y}")
    assert company.stands() == (0, 0, -5, 5)


def test_a_first_day_moved_there_and_back(company: Company) -> None:
    company.claim("C", last_month(9))
    _typed_wrongly(company, 10)
    _held(company, 20, "second")
    company.opening_taken_back(last_month(20), "second")
    _held(company, 10)
    # held to that day again
    _refused(partial(company.opening, last_month(20), "third", bank=1), '"all" stands')
    company.press()
    assert company.entries() == []
    assert company.stands() == (0, -25, 0, 25)


def test_a_day_something_was_left_to_stays(company: Company) -> None:
    company.claim("C", last_month(7))
    _held(company, 10, "wrong")
    company.press()
    company.opening_taken_back(last_month(10), "wrong")
    _refused(partial(_held, company, 20), "has left documents to the")
    assert company.stands() == (0, 0, 0, 0)
    _held(company, 10, "again")
    company.press()
    assert company.entries() == []
    assert company.stands() == (0, -25, 0, 25)


def test_a_first_day_is_not_moved_over_an_entry(company: Company) -> None:
    """With Accounting on a claim was booked on the 15th."""
    _typed_wrongly(company, 10)
    company.claim("C", last_month(15), off=False)
    _refused(
        partial(_held, company, 20, "over it"),
        f"day before the first: 14 {last_month(14):%B %Y}",
    )
    company.opening(last_month(12), bank=5, retained=-5)
    assert company.stands() == (25, -25, 5, -5)


def test_a_press_between_two_first_days_keeps_the_old_one(company: Company) -> None:
    company.claim("C", last_month(15))
    _typed_wrongly(company, 10)
    company.press()
    assert company.entries() == [("C", 15)]
    _refused(
        partial(_held, company, 20),
        f"day before the first: 14 {last_month(14):%B %Y}",
    )
    assert company.stands() == (25, -25, 0, 0)


@pytest.mark.parametrize("edge", ["the year", "the month"])
def test_midnight_is_the_companys_own(company: Company, edge: str) -> None:
    """23:30 and 00:30 in Lagos are one UTC day. Two claims of those minutes, both
    entered before the balances of the last day: only the second is booked, on the
    1st."""
    first = last_month(1)
    if edge == "the year":
        first = first.replace(month=1)
    zone = ZoneInfo("Africa/Lagos")
    midnight = datetime(first.year, first.month, 1, tzinfo=zone)
    with company.cast.staff(company.admin, frozenset()) as ctx:
        open_year(ctx, company.held, first.year - 1, company.key)
        upsert_by_key(
            ctx.db,
            SettingDomain.display,
            "timezone",
            str(zone),
            tenant_id=ctx.tenant_id,
        )
        ctx.db.flush()
        half = timedelta(minutes=30)
        before, after = (
            company_day(ctx.db, ctx.tenant_id, at.astimezone(UTC))
            for at in (midnight - half, midnight + half)
        )
    assert (before, after) == (first - timedelta(days=1), first)
    company.claim("old year", before)
    company.claim("new year", after)
    company.opening(before, owed=-25, retained=25)
    company.press()
    assert company.entries() == [("new year", 1)]
    assert company.stands() == (25, -50, 0, 25)


# ── the money checks before the press ────────────────────────────────────────


@pytest.mark.parametrize("day", [0, 7, 10, 12, 20])
def test_the_checks_count_what_the_press_will_book(company: Company, day: int) -> None:
    """The control accounts add what is still kept to what the books hold: before
    the press that is what the press then books, on the account of what is owed."""
    _kept(company, *ALL)
    if day:
        _opened(company, day)
    owed = str(company.account("owed"))
    before = Decimal(company.stands()[1])
    with company.cast.staff(company.admin, frozenset()) as ctx:
        to_come = sum(
            (
                sign * (Decimal(debit) - Decimal(credit)) / 1000
                for order, _, sign in _still_to_come(ctx.db, ctx.tenant_id)
                for name, debit, credit, *_ in order.entry["lines"]
                if name == owed
            ),
            Decimal(0),
        )
    company.press()
    assert before + to_come == company.stands()[1] == 0
    with company.cast.staff(company.admin, frozenset()) as ctx:
        assert list(_still_to_come(ctx.db, ctx.tenant_id)) == []


# ── two at once, and broken off ──────────────────────────────────────────────


OPENER = frozenset(
    {
        "accounting.opening.book",
        "accounting.opening_set.read",
        "accounting.opening_line.read",
    }
)


def test_two_presses_at_once(company: Company) -> None:
    _kept(company, *ALL)
    one, two, waited = at_once(
        company.cast,
        Press("second presser", PRESSER, lambda ctx: company.pressed(ctx, "one")),
        Press("second other", PRESSER, lambda ctx: company.pressed(ctx, "two")),
    )
    assert (one.error, two.error, waited) == (None, None, True)
    assert company.entries() == WHOLE
    assert company.stands() == (25, 0, -25, 0)


def test_a_press_waits_for_the_opening_balances(company: Company) -> None:
    _kept(company, *ALL)
    company.draft(last_month(10), bank=-25, retained=25)
    one, two, waited = at_once(
        company.cast,
        Press(
            "second accountant",
            OPENER,
            lambda ctx: book_opening(ctx, company.held, company.key, "all"),
        ),
        Press("second presser", PRESSER, lambda ctx: company.pressed(ctx, "press")),
    )
    assert (one.error, two.error, waited) == (None, None, True)
    assert company.entries() == [BACK, ("Q", 14)]
    assert company.stands() == ENDS_RIGHT


def test_opening_balances_during_a_press_are_refused(company: Company) -> None:
    _kept(company, *ALL)
    company.draft(last_month(10), bank=-25, retained=25)
    one, two, _ = at_once(
        company.cast,
        Press("second presser", PRESSER, lambda ctx: company.pressed(ctx, "press")),
        Press(
            "second accountant",
            OPENER,
            lambda ctx: book_opening(ctx, company.held, company.key, "all"),
        ),
    )
    assert one.error is None
    # it waits for the months of the press, and then finds its entries; before
    # those are locked it is told that something is being booked
    assert isinstance(two.error, REFUSALS), repr(two.error)
    heard = _heard(two.error)
    first = f"already hold entries from 7 {last_month(7):%B %Y} on"
    assert first in heard or "is being booked just now" in heard, heard
    assert company.entries() == WHOLE
    assert company.stands() == (25, 0, -25, 0)


def test_a_journal_posted_while_the_opening_is_booked(company: Company) -> None:
    """D-2535: it waits for the months of the set, and then finds the books begun."""
    _approved_journal(company)
    company.draft(last_month(10), bank=-5, retained=5)
    one, two, waited = at_once(
        company.cast,
        Press(
            "second accountant",
            OPENER,
            lambda ctx: book_opening(ctx, company.held, company.key, "all"),
        ),
        Press("second poster", JOURNAL_POSTER, partial(_post_journal, company)),
    )
    assert (one.error, waited) == (None, True)
    assert isinstance(two.error, REFUSALS), repr(two.error)
    assert f"The books begin on 11 {last_month(11):%B %Y}" in _heard(two.error)
    assert company.stands() == (0, 0, -5, 5)


def test_an_opening_booked_while_a_journal_is_posted(company: Company) -> None:
    _approved_journal(company)
    company.draft(last_month(10), bank=-5, retained=5)
    one, two, _ = at_once(
        company.cast,
        Press("second poster", JOURNAL_POSTER, partial(_post_journal, company)),
        Press(
            "second accountant",
            OPENER,
            lambda ctx: book_opening(ctx, company.held, company.key, "all"),
        ),
    )
    assert one.error is None, repr(one.error)
    assert isinstance(two.error, REFUSALS), repr(two.error)
    heard = _heard(two.error)
    first = f"already hold entries from 8 {last_month(8):%B %Y} on"
    assert first in heard or "is being booked just now" in heard, heard
    assert company.stands() == (5, 0, -5, 0)


class _Broken(Exception):
    pass


_WRITES = ("journal_entries", "posted_ledger_lines", "booking_orders_sent")


@pytest.mark.parametrize("day", [0, 10])
def test_broken_off_after_any_write_nothing_is_left(company: Company, day: int) -> None:
    """Stopped after its first write, after its second, and so on until it runs
    through: each time nothing is saved, and the next press does all of it."""
    _kept(company, *ALL)
    if day:
        _opened(company, day)
    stood = company.stands()
    left = 0
    seen = 0

    def broken(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        nonlocal seen
        if statement.startswith("INSERT") and any(w in statement for w in _WRITES):
            seen += 1
            if seen == left:
                raise _Broken(statement[:60])

    event.listen(company.cast.engine, "after_cursor_execute", broken)
    try:
        while True:
            left, seen = left + 1, 0
            try:
                company.press("the one press")
            except _Broken:
                assert company.entries() == []
                assert company.stands() == stood
                continue
            break
    finally:
        event.remove(company.cast.engine, "after_cursor_execute", broken)
    assert left > len(_WRITES), "it was never broken off"
    assert company.entries() == (WHOLE if not day else [BACK, ("Q", 14)])
    assert company.waiting() == 0


# ── taken back with Accounting on, and dollars ───────────────────────────────


# ── a closed month ───────────────────────────────────────────────────────────


def test_what_is_dated_in_a_closed_month_waits_for_it(company: Company) -> None:
    """Entered while Accounting was off, for a month that was closed. As the
    company sets it, it waits: nothing of it is booked, and nothing is lost."""
    company.month("close")
    _kept(company, "C", "P")
    for _ in range(2):
        _refused(company.press, "period is soft_closed and rejects posting")
        assert company.entries() == []
        assert company.waiting() == 2
    company.month("reopen")
    company.press()
    assert company.entries() == [("C", 7), ("P", 10)]
    assert company.stands() == (25, 0, -25, 0)
    assert company.waiting() == 0


def test_what_is_dated_in_a_closed_month_goes_on_to_the_next(company: Company) -> None:
    """The other setting. Both entries of what was taken back stand on the first
    open day, never the taking back before what it takes back."""
    with company.cast.staff(company.admin, frozenset()) as ctx:
        upsert_by_key(
            ctx.db,
            CLOSED_PERIOD_POLICY.domain,
            CLOSED_PERIOD_POLICY.key,
            NEXT_OPEN_PERIOD,
            tenant_id=ctx.tenant_id,
        )
    company.month("close")
    _kept(company, *ALL)
    company.press()
    assert company.entries() == [("C", 1), ("P", 1), ("P back", 1), ("Q", 1)]
    assert company.stands() == (25, 0, -25, 0)
    assert company.waiting() == 0


def test_no_open_month_for_the_taking_back(company: Company) -> None:
    """Both entries or neither: the payment waits beside its taking back, by name,
    and the claim is booked."""
    _kept(company, "C", "P")
    # no year of these books has that day
    company.take_back("P", date(datetime.now(UTC).year + 1, 1, 5))
    for _ in range(2):
        company.press()
        assert company.entries() == [("C", 7)]
        assert company.waiting() == 1
    assert company.stands() == (25, -25, 0, 0)


def test_paid_and_taken_back_over_the_end_of_a_month(company: Company) -> None:
    """Each month has its own entry: the old one the claim and what was paid, this
    one both taken back."""
    this_month = datetime.now(UTC).date().replace(day=1)
    company.claim("C", last_month(27))
    company.pay("P", "C", last_month(28))
    company.take_back("P", this_month)
    company.take_back("C", this_month)
    company.press()
    assert company.dated() == [
        ("C", last_month(27)),
        ("P", last_month(28)),
        ("C back", this_month),
        ("P back", this_month),
    ]
    assert company.stands() == (0, 0, 0, 0)
    assert company.waiting() == 0


def test_taken_back_with_accounting_on_before_the_press(company: Company) -> None:
    """Kept while it was off; the press comes only after the taking back."""
    _kept(company, "C", "P")
    company.take_back("P", last_month(12), off=False)
    company.press()
    assert company.entries() == WHOLE[:3]
    assert company.stands() == (25, -25, 0, 0)
    assert company.waiting() == 0


def test_a_payment_dated_before_its_claim_follows_it(company: Company) -> None:
    """In dollars: the payment takes the claim's rate, 1,000, off what is owed and
    the difference to its own, 1,200, goes to currency losses."""
    company.claim("C", last_month(10), currency="USD", rate="1000")
    company.pay("P", "C", last_month(7), currency="USD", rate="1200")
    company.press()
    assert company.entries() == [("P", 7), ("P currency difference", 7), ("C", 10)]
    assert company.stands() == (25_000, 0, -30_000, 0)


def test_a_foreign_payment_and_its_taking_back(company: Company) -> None:
    """Row 1 in dollars at three rates: the currency difference of P is reversed
    with it in the same press, and only Q's is left."""
    company.claim("C", last_month(7), currency="USD", rate="1000")
    company.pay("P", "C", last_month(10), currency="USD", rate="1100")
    company.take_back("P", last_month(12))
    company.pay("Q", "C", last_month(14), currency="USD", rate="1200")
    company.press()
    assert company.stands() == (25_000, 0, -30_000, 0)
    assert company.waiting() == 0


# ── D-2510: the rate a debt stands at once its payment was given back ─────────


def _dollars(
    company: Company, name: str, day: int, rate: str, amount: str = "25000"
) -> None:
    company.pay(
        name,
        "C",
        last_month(day),
        currency="USD",
        rate=rate,
        amount=Decimal(amount),
    )


#: What Q leaves in the books when it is paid at another rate.
PAID_AGAIN = [BACK, ("Q", 14), ("Q currency difference", 14)]


def _claimed(company: Company) -> None:
    company.claim("C", last_month(7), currency="USD", rate="1000")


@pytest.mark.parametrize("others", [False, True], ids=["alone", "another debt"])
def test_row_3_in_dollars(company: Company, others: bool) -> None:
    """Paid at 1,100 in the opening balances and given back after them: the debt
    stands at 1,100, not at the 1,500 of another debt in those balances."""
    _claimed(company)
    _dollars(company, "P", 10, "1100")
    company.take_back("P", last_month(12))
    _dollars(company, "Q", 14, "1200")
    # an account stands in one set only: the first has the other side of both
    left = 15_000 if others else 0
    company.opening(last_month(10), bank=-27_500, retained=27_500 + left)
    if others:
        company.opening(last_month(10), "usd", currency="USD", rate="1500", owed=-10)
    company.press()
    assert company.entries() == PAID_AGAIN
    assert company.stands() == (0, -left, -30_000, 27_500 + left)
    assert company.waiting() == 0


def test_a_payment_that_stands_in_the_opening_is_no_part_of_it(
    company: Company,
) -> None:
    _claimed(company)
    _dollars(company, "P1", 8, "1100", "15000")
    _dollars(company, "P2", 10, "1100", "10000")
    company.take_back("P2", last_month(12))
    _dollars(company, "Q", 14, "1200", "10000")
    company.opening(last_month(10), bank=-27_500, retained=27_500)
    company.press()
    assert company.stands() == (0, 0, -28_500, 27_500)


@pytest.mark.parametrize("rate", ["1100", "1500"])
def test_a_debt_at_two_rates_is_refused(company: Company, rate: str) -> None:
    """15,000 of it is in the balances at 1,500 and 10,000 was put back."""
    _claimed(company)
    _dollars(company, "P", 10, rate, "10000")
    company.take_back("P", last_month(12))
    _dollars(company, "Q", 14, "1200")
    paid = int(rate) * 10
    company.opening(last_month(10), bank=-paid, retained=paid + 22_500)
    company.opening(last_month(10), "usd", currency="USD", rate="1500", owed=-15)
    before = company.stands()
    if rate == "1500":
        company.press()
        assert company.stands() == (0, 0, -30_000, 37_500)
        return
    _refused(company.press, "more than one rate")
    assert company.entries() == []
    assert company.stands() == before


def test_a_payment_waits_for_the_taking_back_before_it(company: Company) -> None:
    _claimed(company)
    _dollars(company, "P", 10, "1100")
    company.opening(last_month(10), bank=-27_500, retained=27_500)
    company.press()
    company.take_back("P", last_month(12))

    def pay() -> None:
        company.pay("Q", "C", last_month(14), off=False, currency="USD", rate="1200")

    _refused(pay, "Book what was kept")
    company.press()
    pay()
    assert company.entries() == PAID_AGAIN
    assert company.stands() == (0, 0, -30_000, 27_500)


def test_a_taking_back_entered_after_the_set_waits_too(company: Company) -> None:
    """Rows 5 and 8 together, in dollars. Dated the 12th, before the balances of the
    13th, but entered after them: they hold the debt as paid. Until the press the
    next payment is refused, and does not take the 1,520 of another debt; 25,000
    dollars at 1,550 would be 750 thousand off."""
    _claimed(company)
    _dollars(company, "P", 10, "1550")
    company.opening(last_month(13), bank=-38_750, retained=53_950)
    company.opening(last_month(13), "usd", currency="USD", rate="1520", owed=-10)
    company.press()
    company.take_back("P", last_month(12))

    def pay() -> None:
        company.pay("Q", "C", last_month(14), off=False, currency="USD", rate="1600")

    _refused(pay, "Book what was kept")
    assert company.entries() == []
    company.press()
    pay()
    assert company.entries() == PAID_AGAIN
    assert company.stands() == (0, -15_200, -40_000, 53_950)
