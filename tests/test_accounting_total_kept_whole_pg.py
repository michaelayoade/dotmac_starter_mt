# ruff: noqa: F811 - pytest fixtures imported from the sibling module
"""What Accounting refuses, keeps and says of a daily total of another application
(D-2253, D-2276, D-2277, D-2479), on PostgreSQL as ``app_user`` with nothing
replaced at that place: the receipt, the kept line, the notice, the ledger and the
VAT register are read back. "After the update" is the contract knowing the word.
Made-up amounts. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_accounting import (
    book_again,
    first_total,
    notices,
    posting_jobs,
    total_check,
    total_vat,
)
from dotmac_accounting.models import RefusedBooking
from dotmac_accounting.money_checks import KEPT_WHOLE
from dotmac_accounting.totals_flow import book_total
from dotmac_kernel import role_rights
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.exceptions import ConflictError
from dotmac_posting_contracts import (
    CATALOGUES,
    DAILY_TOTAL_WORDS,
    UnreadableTotal,
    daily_total,
)
from dotmac_template_studio.notice_service import Rule, save_rule
from dotmac_template_studio.notices import installed_channels, installed_notices

from tests.scenarios.journey import Held, carry_out
from tests.scenarios.named_for_notices import named_for, queued_to
from tests.scenarios.people import Cast
from tests.scenarios.roles import JOURNAL_POSTER
from tests.test_totals_after_restore_pg import (
    _at_once,
    _Books,
    _filing,
    _month_told,
    _refused_close,
    cast,  # noqa: F401
    database,  # noqa: F401
    world,  # noqa: F401
)

_SOLD = Decimal("107.50")


def _look(books: _Books) -> None:
    """The task that books the total told last."""
    with job_run("accounting:book_daily_total"), books.session() as db:
        book_total(
            db, books.queued[-1], SimpleNamespace(tenant_id=books.cast.organisation)
        )


def _job(books: _Books, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The job that books what was refused."""
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    with job_run("job:accounting.book_again"), books.session() as db:
        return book_again.book_again_job(
            db, SimpleNamespace(tenant_id=books.cast.organisation), None
        )


def _press(books: _Books, line: str) -> None:
    """ "Book again" as its page runs it, by somebody who may post."""
    with books.cast.staff("poster", JOURNAL_POSTER) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", UUID(line), key=f"k:{uuid4()}")


def _kept(books: _Books) -> str:
    """The one open line, of the whole total and with nothing booked."""
    ((amount, line),) = books.lines().items()
    assert amount == _SOLD
    assert books.receivable() == 0 and books.journals() == 0
    reason = books.reason(line)
    assert reason is not None and reason.startswith(KEPT_WHOLE)
    return line


def _told(cast: Cast) -> UUID:
    """Somebody who may book it, told by e-mail once the message is switched on."""
    held = Held()
    person = named_for(cast, held, f"walk:{held.run}", notices.TOTAL_UNKNOWN)
    notice = installed_notices()[notices.TOTAL_UNKNOWN]
    with cast.acting("administrator", "admin") as ctx:
        save_rule(
            ctx.db,
            ctx.tenant_id,
            notice,
            Rule(
                enabled=True,
                channels={"email": notice.default_template_slug},
                audiences=("staff",),  # those the total names, no role of the rule
                roles=(),
            ),
            channels=installed_channels(),
            actor_party_id=UUID(ctx.actor_id),
        )
        assert person in role_rights.active_with(ctx.db, ctx.tenant_id, notices.BOOKS)
    return person


def test_an_unknown_word_is_kept_told_and_booked_by_a_person(cast, monkeypatch) -> None:
    """107.50 with VAT of 7.50 says a word this application lacks. Neither half is
    taken; told again and looked at by the job nothing moves; the month stays open.
    After the update the VAT goes in by its job and the entry by a person."""
    person = _told(cast)  # before the tasks of these books are caught
    books = _Books(cast, monkeypatch)
    books.with_vat()

    books.told("a", 1, "100.00", "", vat="7.50", gross=True)
    line = _kept(books)
    assert "the word 'gross'" in (books.reason(line) or "")
    assert books.register() == (0, [])
    asked = (person, notices.TOTAL_UNKNOWN, f"{notices.TOTAL_UNKNOWN}:")
    assert queued_to(cast, *asked) == 1

    books.told("a", 1, "100.00", "", vat="7.50", gross=True)
    assert _kept(books) == line and queued_to(cast, *asked) == 1
    assert _job(books, monkeypatch)["booked"] == 0
    with pytest.raises(ConflictError, match="does not know the word 'gross'"):
        _press(books, line)
    assert _kept(books) == line
    _month_told(books, 1)
    assert _refused_close(books) != []

    known = {**DAILY_TOTAL_WORDS, "gross": True}
    monkeypatch.setattr(daily_total, "DAILY_TOTAL_WORDS", known)
    assert _job(books, monkeypatch)["booked"] == 0  # a person's to book
    assert _kept(books) == line
    books.place_vat()
    assert books.register()[0] == Decimal("7.50")
    _press(books, line)
    books.told("a", 1, "100.00", "", vat="7.50", gross=True)
    books.place_vat()
    assert (books.receivable(), books.vat_account()) == (_SOLD, Decimal("-7.50"))
    assert books.register()[0] == Decimal("7.50")
    assert books.journals() == 1 and books.lines() == {}


@pytest.mark.parametrize(
    ("wrong", "word"),
    [
        ("code", "names roles"),
        ("own id", "names a ledger account by its id"),
        ("two keys", "exactly one of"),
        ("owner", "what payroll books"),
        ("role", "the role deposit of billing"),
    ],
)
def test_what_names_no_role_of_the_contract_is_kept_on_every_road(
    cast, monkeypatch, wrong, word
) -> None:
    """The first booking, the job, "Book again" and "It is in the opening balance"."""
    books = _Books(cast, monkeypatch)
    own = str(books.held.ids["account:cash"])
    line = {
        "code": ["role:account_code", str(_SOLD), "0", [], [["code", "1200"]]],
        "own id": ["role:cash", str(_SOLD), "0", [], [["destination", own]]],
        "two keys": [
            "role:cash",
            str(_SOLD),
            "0",
            [],
            [["source", "x"], ["destination", "y"]],
        ],
        "role": ["role:deposit", str(_SOLD), "0", [], []],
    }.get(wrong, ["role:receivable", str(_SOLD), "0", [], []])
    sold = ["role:revenue", "0", str(_SOLD), [], [["revenue_class", "services"]]]
    said = {"owner": "payroll"} if wrong == "owner" else {}
    books.told("a", 1, str(_SOLD), "", lines=[line, sold], **said)

    kept = _kept(books)
    assert word in (books.reason(kept) or "")
    assert _job(books, monkeypatch)["booked"] == 0
    with pytest.raises(ConflictError, match=word):
        _press(books, kept)
    in_opening = {"invoice_day": books.day.isoformat(), "why": "listed there"}
    with pytest.raises(ConflictError, match=word), books.session() as db:
        book_again.paid_in_opening(books.context(db), kept, in_opening)
    assert _kept(books) == kept


def test_one_booked_before_it_was_asked_stays(cast, monkeypatch) -> None:
    """Under the first half a cash line could name an account's id. What stands is
    not listed when it is told again."""
    books = _Books(cast, monkeypatch)
    own = str(books.held.ids["account:cash"])
    lines = [
        ["role:cash", str(_SOLD), "0", [], [["destination", own]]],
        ["role:receivable", "0", str(_SOLD), [], []],
    ]
    with monkeypatch.context() as before:
        before.setattr(total_check, "not_taken", lambda *a: None)
        books.told("a", 1, str(_SOLD), "", lines=lines)
    assert books._balance("account:cash") == _SOLD and books.journals() == 1
    books.told("a", 1, str(_SOLD), "", lines=lines)
    assert books._balance("account:cash") == _SOLD and books.journals() == 1
    assert books.lines() == {}


def test_broken_off_before_the_save_nothing_is_kept_and_the_next_look_keeps_it(
    cast, monkeypatch
) -> None:
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "107.50", "", book=False, gross=True)
    with (
        pytest.raises(RuntimeError, match="broken off"),
        job_run("accounting:book_daily_total"),
        books.session() as db,
    ):
        book_total(db, books.queued[-1], SimpleNamespace(tenant_id=cast.organisation))
        raise RuntimeError("broken off")
    assert books.lines() == {}
    _look(books)
    _kept(books)


def test_two_looks_at_once_keep_one_line(cast, monkeypatch) -> None:
    """The slower one may be refused by the rule of one line for each total; its next
    look finds that line."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "107.50", "", book=False, gross=True)
    answers = _at_once(lambda: _look(books), lambda: _look(books))
    assert None in answers
    line = _kept(books)
    _look(books)
    assert _kept(books) == line


@pytest.mark.parametrize(
    "said",
    [
        {"settles": [[0, "billing", "posting", str(uuid4())]] * 2},
        {"settles": [[2, "billing", "posting", str(uuid4())]]},
        {"may_post_later": "false"},
    ],
    ids=["twice", "no such line", "no yes or no"],
)
def test_a_total_that_can_be_read_two_ways_is_refused_whole(
    cast, monkeypatch, said
) -> None:
    """D-2427, D-2479. 107.50 with VAT of 7.50: neither half is taken and nothing is
    kept, so its number is missing: the sender's next total goes on, and the close
    names the one that is not here."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    with pytest.raises(UnreadableTotal):
        books.told("a", 1, "100.00", "", vat="7.50", **said)
    books.place_vat()
    assert books._receipts("a") == [] and books.lines() == {}
    assert books.receivable() == 0 and books.journals() == 0
    assert books.register() == (0, [])

    books.told("b", 2, "200.00", "", vat="15.00")
    assert books.receivable() == Decimal("215.00")
    assert books.register()[0] == Decimal("15.00")
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    named = {
        "number": 1,
        "owner": "billing",
        "day": books.day.isoformat(),
        "currency": "NGN",
        "lines": [["role:receivable", "107.50", "0", [], []]],
    }
    books.closing_figure(last, 2, totals=(named,))
    never = "total billing NGN #1 is named by its control figure and was never received"
    assert any(never in one for one in _refused_close(books))
    assert never in _filing(books)

    books.told("a", 1, "100.00", "", vat="7.50")  # the sender put it right
    assert books.receivable() == Decimal("322.50")
    assert books.register()[0] == Decimal("22.50")
    assert not any(never in one for one in books.close_says())


def test_the_sides_of_a_refused_total_are_asked_before_it_is_kept(
    cast, monkeypatch
) -> None:
    """Read as a shape, but its two sides differ: no entry can be made of it."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    lines = [
        ["role:receivable", "107.50", "0", [], []],
        ["role:revenue", "0", "100.00", [], [["revenue_class", "services"]]],
    ]
    with pytest.raises(ValueError):
        books.told("a", 1, "100.00", "", vat="7.50", lines=lines)
    books.place_vat()
    assert books._receipts("a") == [] and books.register() == (0, [])


def test_an_unknown_word_with_a_rest_that_cannot_be_read_is_named(
    cast, monkeypatch
) -> None:
    """The word may say how the rest is read, so it is kept; the close names it by
    its number and says why, and the register gets nothing."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told(
        "a", 1, "100.00", "", vat="7.50", book=False, gross=True, may_post_later="no"
    )
    assert books.receipt("a") == ("", None)
    with pytest.raises(UnreadableTotal):
        _look(books)
    books.place_vat()
    assert books.register() == (0, []) and books.journals() == 0
    _month_told(books, 1)
    said = " | ".join(_refused_close(books))
    assert "total billing NGN #1 has come and can't be read" in said

    known = {**DAILY_TOTAL_WORDS, "gross": True}  # the update: the rest is no better
    monkeypatch.setattr(daily_total, "DAILY_TOTAL_WORDS", known)
    books.place_vat()
    assert books.register() == (0, []) and books.journals() == 0
    said = " | ".join(_refused_close(books))
    assert "total billing NGN #1 has come and can't be read" in said


def test_an_unknown_role_gives_its_vat_and_a_line_the_close_names(
    cast, monkeypatch
) -> None:
    """D-2427. 100,000 that holds VAT of 6,976.74, and a role this application lacks:
    what is read gives its VAT, the entry waits for the update and a person. After it
    ledger and register say the same, and the VAT is in once."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    vat, owed = Decimal("6976.74"), Decimal("100000.00")

    def without_revenue() -> dict[str, object]:
        data = dict(CATALOGUES["billing"]())
        data["roles"] = [one for one in data["roles"] if one["role"] != "revenue"]
        return data

    with monkeypatch.context() as before:
        before.setattr(total_check, "CATALOGUES", {"billing": without_revenue})
        books.told("a", 1, "93023.26", "", vat=str(vat))
        books.place_vat()
        ((amount, line),) = books.lines().items()
        assert amount == owed
        assert "the role revenue of billing" in (books.reason(line) or "")
        assert books.register()[0] == vat and len(books.register()[1]) == 1
        assert (books.receivable(), books.vat_account()) == (0, 0)
        assert books.journals() == 0
        with pytest.raises(ConflictError, match="the role revenue of billing"):
            _press(books, line)
        _month_told(books, 1)
        said = " | ".join(_refused_close(books))
        assert "#1 is not booked" in said and "the role revenue" in said

    assert _job(books, monkeypatch)["booked"] == 0  # a person's to book
    _press(books, line)
    books.place_vat()
    assert (books.receivable(), books.vat_account()) == (owed, -vat)
    assert books.register()[0] == vat and len(books.register()[1]) == 1
    assert books.journals() == 1 and books.lines() == {}
    assert books.close_says() == []
    books.month("close")


def test_tax_added_later_is_asked_for_and_puts_the_vat_in_once(
    cast, monkeypatch
) -> None:
    """Without Tax: 107.50 is booked with 7.50 owed and nothing in a register, and
    the check says so. With it: 7.50, once, and the check is silent."""
    books = _Books(cast, monkeypatch)
    books.with_vat()

    def says() -> list[tuple[str, Decimal | None]]:
        with books.session() as db:
            rows = first_total.CHECK.rows(db, cast.organisation)
            return [(one.record, one.amount) for one in rows]

    assert says() == []  # no connection carries totals
    running = [lambda *a: [("sub", None)]]
    monkeypatch.setattr(total_vat, "RUNNING", running)
    missing = [record for record, _ in says()]
    assert any("billing: withholding receivable" in one for one in missing)
    assert not any("billing: receivable" in one for one in missing)  # it is set

    with monkeypatch.context() as without:
        without.setattr(total_vat, "tax_register", lambda: None)
        books.told("a", 1, "100.00", "", vat="7.50")
        ((record, amount),) = says()  # the first is booked: no roles any more
        assert "1 NGN daily total(s) carry VAT and Tax is not installed" in record
        assert amount == Decimal("7.50")
        assert (books.receivable(), books.vat_account()) == (_SOLD, Decimal("-7.50"))
    assert books.register() == (0, [])
    for _ in range(2):
        books.place_vat()
        assert books.register()[0] == Decimal("7.50") and len(books.register()[1]) == 1
    assert says() == []
    assert (books.receivable(), books.vat_account()) == (_SOLD, Decimal("-7.50"))
