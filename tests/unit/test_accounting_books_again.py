"""What was refused is booked again (D-641), an opened month takes a person's
corrections (D-640), and a revaluation or signature does not outlive a later
posting (D-642, D-643)."""

# ruff: noqa: F811  (db is the imported fixture)
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import book_again, closing, commands, month_end
from dotmac_accounting import ledger as port
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    RefusedBooking,
)
from dotmac_accounting.money_checks import WAITS
from dotmac_accounting.posting_settings import HOLD, NEXT_OPEN_PERIOD
from dotmac_accounting.refused_entry import as_now, entry_from, kept_form
from dotmac_kernel import booking
from dotmac_kernel.booking import Line
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_daily_total import (  # noqa: F401
    _company,
    _message,
    _total,
    as_a_command,
    db,
)


def _ctx(db, scope):
    return SimpleNamespace(db=db, tenant_id=scope.tenant_id, actor_id="job:x", key="k")


def _refused(db, ledger, message, entry, total=1) -> RefusedBooking:
    ledger.not_booked(
        db,
        **message,
        entry=entry,
        reason="No account is set",
        actor_id="job:x",
        total=total,
    )
    return db.scalars(select(RefusedBooking)).one()


def test_the_entry_is_kept_whole() -> None:
    entry = _total(
        "12.50",
        Line(role="tax_due", credit=Decimal("7"), keys=(("tax_code_id", "t"),)),
        may_post_later=True,
    )
    kept = kept_form(entry, 4)
    assert kept["total"] == 4
    assert entry_from(kept) == entry


def test_a_kept_entry_is_worded_again_by_its_owner(db, monkeypatch) -> None:
    """D-1465: refused while nobody gave the tax's word, so it names the id."""
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    monkeypatch.setattr(book_again, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(book_again, "own_ledger", lambda: ledger)
    monkeypatch.setattr(booking, "_REWORDS", {})
    entry = _total(
        "12.50",
        Line(role="tax_due", credit=Decimal("7"), keys=(("tax_code_id", "an-id"),)),
    )
    row = _refused(db, ledger, _message(scope), entry, total=None)
    assert as_now(db, row) == entry  # nobody to ask: as it was kept

    def word(db, tenant_id, kept):
        lines = tuple(
            replace(x, keys=(("tax_code_id", "std"),)) if x.keys else x
            for x in kept.lines
        )
        return replace(kept, lines=lines)

    booking.rewords(row.owner, word)
    planned = book_again._plan(_ctx(db, scope), row, None, by_job=True)
    keys = [x.keys for x in planned.entry.lines if x.keys]
    assert keys == [(("tax_code_id", "std"),)]
    assert entry_from(row.entry) == entry  # what was kept is not rewritten


def test_a_rewording_of_more_than_a_taxs_name_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(booking, "_REWORDS", {})
    taxed = Line(
        role="tax_due",
        credit=Decimal("7"),
        keys=(("tax_code_id", "an-id"), ("treatment_code", "standard")),
    )
    entry = _total("12.50", taxed)
    others = tuple(x for x in entry.lines if x != taxed)
    for wrong in (
        replace(entry, day=entry.day + timedelta(days=1)),
        replace(entry, lines=(*others, replace(taxed, credit=Decimal("8")))),
        replace(entry, lines=(*others, replace(taxed, role="other"))),
        replace(
            entry,
            lines=(
                *others,
                replace(taxed, keys=(("tax_code_id", "std"), ("treatment_code", "x"))),
            ),
        ),
        replace(entry, lines=others),
    ):
        booking.rewords("billing", lambda db, tenant, kept, said=wrong: said)
        with pytest.raises(ValueError, match="more than the name of a tax"):
            booking.worded(None, uuid4(), "billing", entry)


def test_what_was_refused_is_booked_once(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    monkeypatch.setattr(book_again, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(book_again, "own_ledger", lambda: ledger)
    row = _refused(db, ledger, _message(scope), _total(), total=None)
    planned = book_again._plan(_ctx(db, scope), row, None, by_job=True)
    assert planned.call is not None
    # as the command books it, under the identity of the first try
    ledger.book(
        db,
        tenant_id=row.tenant_id,
        owner=row.owner,
        kind=row.document_kind,
        document_id=planned.call[1].document_id,
        entry=planned.entry,
        actor_id="job:x",
    )
    assert row.settled_at is not None
    again = book_again._plan(_ctx(db, scope), row, None, by_job=True)
    assert again.call is None  # it stands: only the note would be left
    assert book_again._sent(_ctx(db, scope), again) == ""
    assert len(db.scalars(select(JournalEntry)).all()) == 1


def test_what_takes_back_too_much_is_undone_and_stays_listed(db, monkeypatch) -> None:
    """L2: it is booked, asked about and raised, so that who called undoes it: all of
    "Book again", one line of the month button and of the job."""
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    monkeypatch.setattr(book_again, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(book_again, "own_ledger", lambda: ledger)
    ctx, asked = _ctx(db, scope), []

    def one_booked(db, tenant_id, row) -> str:
        asked.append(row)
        return "Number 3 would take back document b"

    door = SimpleNamespace(
        one_booked=one_booked,
        without_its_sale=lambda db, tenant_id, row: "",
        not_taken=lambda db, tenant_id, row: None,
    )
    monkeypatch.setattr(book_again, "CLAIMS", [door])
    said = {}

    def books(ctx, command, value, key) -> None:
        # as the command books it: gone again with what is undone
        said["entry"] = ledger.book(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=value.owner,
            kind=value.document_kind,
            document_id=value.document_id,
            entry=value.entry,
            actor_id="job:x",
        )

    monkeypatch.setattr(book_again, "run_command", books)
    row = _refused(db, ledger, _message(scope), _total())
    planned = book_again._plan(ctx, row, None, by_job=True)
    with pytest.raises(ConflictError, match="take back document b"):
        with db.begin_nested():
            book_again._sent(ctx, planned)
    assert said["entry"] and asked == [row]
    assert db.scalars(select(JournalEntry)).all() == []

    door.one_booked = lambda db, tenant_id, row: ""
    assert book_again._sent(ctx, book_again._plan(ctx, row, None, by_job=True)) == ""
    assert len(db.scalars(select(JournalEntry)).all()) == 1


def test_a_waiting_payment_and_an_old_row_are_said(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    monkeypatch.setattr(book_again, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(book_again, "own_ledger", lambda: ledger)
    row = _refused(db, ledger, _message(scope), _total())
    row.reason = f"{WAITS} posting x"
    assert "looks again by itself" in book_again._plan(
        _ctx(db, scope), row, None, by_job=False
    )
    row.reason, row.entry = "No account is set", None
    assert book_again._plan(_ctx(db, scope), row, None, by_job=False) == (
        book_again._NOT_KEPT
    )


def test_a_new_reason_keeps_when_it_was_first_refused(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    row = _refused(db, ledger, _message(scope), _total())
    first = row.refused_at
    book_again._keep_why(db, row, "Another reason")
    assert (row.reason, row.refused_at) == ("Another reason", first)


def _refused_second(db, ledger, message) -> RefusedBooking:
    ledger.not_booked(
        db, **message, entry=_total(), reason="No account is set", actor_id="job:x"
    )
    return db.scalars(
        select(RefusedBooking).where(
            RefusedBooking.document_id == str(message["document_id"])
        )
    ).one()


def _september(scope, august) -> FiscalPeriod:
    return FiscalPeriod(
        tenant_id=scope.tenant_id,
        fiscal_year_id=august.fiscal_year_id,
        period_number=9,
        name="September",
        start_date=date(2026, 9, 1),
        end_date=date(2026, 9, 30),
        status="OPEN",
    )


def _opened(db, monkeypatch, *, staff: bool, when: datetime):
    august = db.scalars(select(FiscalPeriod)).one()
    august.status, august.reopen_token = "REOPENED", uuid4()
    db.flush()
    monkeypatch.setattr(port, "staff_asking", lambda _: staff)
    monkeypatch.setattr(
        port,
        "reopening_of",
        stand_in(
            port.reopening_of,
            lambda *_: SimpleNamespace(id=uuid4(), actor_ref="p", occurred_at=when),
        ),
    )
    return august


def test_a_person_takes_the_mark_of_an_opened_month(db, monkeypatch) -> None:
    scope, *_ = _company(db, monkeypatch)
    august = _opened(db, monkeypatch, staff=True, when=datetime.now(UTC))
    token, said = port.opened_mark(db, scope.tenant_id, date(2026, 8, 19))
    assert token == august.reopen_token and "reopening" in said
    monkeypatch.setattr(port, "staff_asking", lambda _: False)
    assert port.opened_mark(db, scope.tenant_id, date(2026, 8, 19)) == (None, "")


def test_a_job_takes_it_only_for_what_waited(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    message = _message(scope)
    row = _refused(db, ledger, message, _total())
    row.month_closed = True
    db.flush()
    document = (message["owner"], message["kind"], message["document_id"])
    day = date(2026, 8, 19)
    august = _opened(
        db, monkeypatch, staff=False, when=datetime.now(UTC) + timedelta(1)
    )
    token, _ = port._reopened_for(db, scope.tenant_id, *document, day, day)
    assert token == august.reopen_token
    before = datetime.now(UTC) - timedelta(1)
    monkeypatch.setattr(
        port,
        "reopening_of",
        stand_in(
            port.reopening_of,
            lambda *_: SimpleNamespace(id=uuid4(), actor_ref="p", occurred_at=before),
        ),
    )
    assert port._reopened_for(db, scope.tenant_id, *document, day, day) == (None, "")


def test_a_total_of_an_opened_month_goes_on_unless_staff(db, monkeypatch) -> None:
    scope, *_ = _company(db, monkeypatch)
    august = _opened(db, monkeypatch, staff=False, when=datetime.now(UTC))
    db.add(_september(scope, august))
    db.flush()
    monkeypatch.setattr(commands, "resolve_strict", lambda *a, **k: NEXT_OPEN_PERIOD)
    monkeypatch.setattr(commands, "staff_asking", lambda _: False)
    day = date(2026, 8, 19)
    assert commands._posting_day(db, scope.tenant_id, day) == date(2026, 9, 1)
    monkeypatch.setattr(commands, "staff_asking", lambda _: True)
    assert commands._posting_day(db, scope.tenant_id, day) == day


def _revaluation(monkeypatch, *answers):
    monkeypatch.setattr(
        port,
        "_functional_currency",
        stand_in(port._functional_currency, lambda *_: "NGN"),
    )
    monkeypatch.setattr(
        closing,
        "_revalued_accounts",
        stand_in(closing._revalued_accounts, lambda *_: [uuid4()]),
    )
    said = iter(answers)
    db = SimpleNamespace(scalar=lambda query: next(said))
    return month_end._Revaluation().open_in(
        db, uuid4(), date(2026, 3, 1), date(2026, 3, 31)
    )


def test_a_revaluation_counts_until_something_is_posted(monkeypatch) -> None:
    booked = datetime.now(UTC)
    assert _revaluation(monkeypatch, uuid4(), uuid4(), booked, None) == []
    ((said, *_),) = _revaluation(monkeypatch, uuid4(), uuid4(), booked, uuid4())
    assert "take it back and book it again" in said


@pytest.mark.parametrize(
    ("status", "policy", "moves"),
    [
        ("LOCKED", HOLD, True),
        ("SOFT_CLOSED", HOLD, False),
        ("SOFT_CLOSED", NEXT_OPEN_PERIOD, True),
    ],
)
def test_a_payment_of_a_locked_month_is_booked_on(
    db, monkeypatch, status, policy, moves
) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    august = db.scalars(select(FiscalPeriod)).one()
    db.add(_september(scope, august))
    august.status = status
    db.flush()
    monkeypatch.setattr(port, "resolve_strict", lambda *a, **k: policy)
    day = ledger.books_on(db, scope.tenant_id, _total())
    assert day == (date(2026, 9, 1) if moves else None)


def test_one_faulty_row_takes_no_other_with_it(db, monkeypatch) -> None:
    scope, _, _, ledger, _ = _company(db, monkeypatch)
    row = _refused(db, ledger, _message(scope), _total())
    other = _refused_second(db, ledger, _message(scope))
    row.entry = {"total": None}  # unreadable
    db.flush()

    def planned(ctx, one, key, *, by_job):
        entry_from(one.entry) if one.id == row.id else None
        return book_again._Try(one, _total(), None)

    monkeypatch.setattr(book_again, "_plan", planned)
    monkeypatch.setattr(book_again, "_sent", lambda ctx, one: "")
    monkeypatch.setattr(book_again, "lock_together", lambda *_: None)
    done = book_again._all(_ctx(db, scope), [row, other], lambda _: None, by_job=True)
    assert done == (1, 1) and "fault" in row.reason


def test_a_years_closing_leaves_kept_figures(db, monkeypatch) -> None:
    from dotmac_accounting.period_state import PERIOD_STATES

    asked: list = []
    said = SimpleNamespace(scalar=lambda query: asked.append(str(query)))
    for dataset in ("accounting.profit_and_loss", "accounting.trial_balance"):
        PERIOD_STATES.target.reopened_at(
            said, uuid4(), date(2026, 1, 1), date(2026, 12, 31), dataset
        )
    assert "reverses_journal_id" in asked[0]
    assert "reverses_journal_id" not in asked[1]
