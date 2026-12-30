# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""Daily totals of a restored sender put right by the real buttons (D-2057, MF01),
on PostgreSQL as ``app_user``: ledger and VAT register each time, and two people,
or a person and an arriving total, at once, each in a session of its own. Made-up
amounts. Written new, not run.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import dotmac_durable_timers
import pytest
from dotmac_accounting import (
    book_again,
    control_figures,
    ledger,
    month_end,
    posting_jobs,
    total_vat,
    totals_flow,
    totals_restore,
)
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    ReceivedTotal,
    RefusedBooking,
)
from dotmac_accounting.posting_settings import (
    HAND_ON_MODULE_ACCOUNTS,
    MONTH_VAT_CONTROL,
)
from dotmac_accounting.total_vat import TOTAL_TAX_WORDS, offer_vat_job
from dotmac_accounting.totals_flow import book_total, queue_total
from dotmac_integration.models import TenantSourceMark
from dotmac_kernel import commands as road
from dotmac_kernel.action_preview import PreviewAsked, asking, calculated
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import job_run, set_audit_actor
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_posting_contracts import daily_total
from dotmac_tax import returns, service
from dotmac_tax.models import TaxDeterminationSet, TaxFilingObligation, TaxReturn
from dotmac_tax.settings import RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON
from sqlalchemy import func, null, select, update

from tests.scenarios.books import (
    HEAD,
    book_pay_back,
    book_sale_vat,
    open_account,
    open_books,
    use_for,
)
from tests.scenarios.conftest import world  # noqa: F401
from tests.scenarios.invoiced import _tax
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER, JOURNAL_POSTER, SETUP, TAX_OFFICER
from tests.scenarios.test_vat_return import _definition, _NextMonth
from tests.test_every_kind import database  # noqa: F401

ACTOR = str(uuid4())


class _Books:
    """Books with what a sender told before and after its restore."""

    def __init__(self, cast: Cast, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cast, self.connection, self.queued = cast, uuid4(), []
        monkeypatch.setattr(road, "_permitted", lambda *args: True)
        monkeypatch.setattr(
            dotmac_durable_timers,
            "enqueue_task",
            lambda db, **kw: self.queued.append(kw["args"]),
        )
        self.held = Held()
        with cast.staff("setup", SETUP) as ctx:
            open_books(ctx, self.held, f"walk:{self.held.run}:books")
            # the head of finance says what an account is for, and opens none
            for name in ("vat_due", "to_be_paid_back", "wrong"):
                open_account(ctx, self.held, name, "owed")
        today = datetime.now(UTC).date()
        self.day = (today.replace(day=1) - timedelta(days=1)).replace(day=9)

    def session(self):  # type: ignore[no-untyped-def]
        return tenant_session(self.cast.engine, self.cast.organisation)

    def with_vat(self) -> None:
        """VAT of 7.5% on a sale, in force before the days told here."""
        key = f"walk:{self.held.run}:vat"
        with self.cast.acting(*HEAD) as ctx:
            _tax(ctx, self.held, key, since=self.day.replace(day=1).isoformat())
            book_sale_vat(ctx, self.held, "std", key)

    def taxed(self, word: str = "std") -> list[list[str]]:
        """What chooses the account of a VAT line: its code, and the day its
        documents were issued, without which the ledger refuses it."""
        return [["tax_code_id", word], ["document_issued_on", self.day.isoformat()]]

    def told(
        self,
        row_id: str,
        number: int,
        amount: str,
        mark: str,
        *,
        book: bool = True,
        vat: str = "",
        **more: object,
    ) -> None:
        """``more``: other content, said instead of or beside this."""
        content = {
            "number": number,
            "owner": "billing",
            "members": [["billing", "posting", row_id, "book"]],
            "day": self.day.isoformat(),
            "currency": "NGN",
            "lines": [
                ["role:receivable", amount, "0", [], []],
                ["role:revenue", "0", amount, [], [["revenue_class", "services"]]],
            ],
        }
        if vat:  # ``amount`` is the base: owed is base and VAT
            content["lines"][0][1] = str(Decimal(amount) + Decimal(vat))
            content["lines"].append(
                [
                    "role:output_tax_settled",
                    "0",
                    vat,
                    [],
                    self.taxed(),
                ]
            )
            content["tax"] = [
                [
                    "NGN",
                    self.day.isoformat(),
                    "std",
                    "standard_rated",
                    "0.075",
                    "output",
                    False,
                    amount,
                    vat,
                    "0",
                ]
            ]
        content |= more
        record = SimpleNamespace(
            tenant_id=self.cast.organisation,
            installation_id=self.connection,
            payload={
                "id": row_id,
                "record": content,
                "source_application": "sub",
                "restore": mark,
            },
        )
        before = len(self.queued)
        with self.session() as db:
            queue_total(db, record)
        if book and len(self.queued) > before:
            with job_run("accounting:book_daily_total"), self.session() as db:
                book_total(
                    db,
                    self.queued[-1],
                    SimpleNamespace(tenant_id=self.cast.organisation),
                )

    def closing_figure(
        self, day: date, highest: int, *, mark: str = "", totals: tuple = ()
    ) -> None:
        """The sender's control figure: up to ``day`` nothing more is to come than
        its naira totals up to number ``highest``. Without it nothing is filed and no
        month closes. ``totals``: those it names."""
        body = {
            "number": 1,
            "piece": [1, 1],
            "owner": "billing",
            "day": day.isoformat(),
            "high": {"NGN": highest},
            "receivable_role": "receivable",
            "tax_roles": [],
            "totals": list(totals),
            "moved": [],
            "documents": [],
            "owed": [],
            "tax": [],
            "without_order": [],
        }
        body["checksum"] = fingerprint_of(body)
        record = SimpleNamespace(
            tenant_id=self.cast.organisation,
            installation_id=self.connection,
            payload={"record": body, "source_application": "sub", "restore": mark},
        )
        with self.session() as db:
            control_figures.receive(db, record)

    def restored(self, mark: str = "after") -> None:
        """Restored and confirmed; once more under another ``mark``."""
        later = datetime.now(UTC) + timedelta(minutes=1)
        with self.session() as db:
            row = db.scalar(
                select(TenantSourceMark).where(
                    TenantSourceMark.tenant_id == self.cast.organisation,
                    TenantSourceMark.application == "sub",
                )
            )
            if row is None:
                row = TenantSourceMark(
                    tenant_id=self.cast.organisation, application="sub"
                )
                db.add(row)
            row.mark, row.mark_since, row.confirmed_at = mark, later, later

    def line(self, row_id: str) -> str:
        """The open line that lists this total."""
        (listed,) = {row.listed for row in self._receipts(row_id)}
        assert listed is not None and self.reason(listed), row_id
        return listed

    def reason(self, line: str) -> str | None:
        """What an open line says; none where it is closed."""
        with self.session() as db:
            return db.scalar(
                select(RefusedBooking.reason).where(
                    RefusedBooking.tenant_id == self.cast.organisation,
                    RefusedBooking.id == UUID(line),
                    RefusedBooking.settled_at.is_(None),
                )
            )

    def _receipts(self, row_id: str) -> list[ReceivedTotal]:
        with self.session() as db:
            found = db.scalars(
                select(ReceivedTotal).where(
                    ReceivedTotal.tenant_id == self.cast.organisation,
                    ReceivedTotal.told_id == row_id,
                )
            ).all()
            db.expunge_all()
            return list(found)

    def lines(self) -> dict[Decimal, str]:
        with self.session() as db:
            return {
                line.amount: str(line.id)
                for line in db.scalars(
                    select(RefusedBooking).where(
                        RefusedBooking.tenant_id == self.cast.organisation,
                        RefusedBooking.settled_at.is_(None),
                    )
                )
            }

    def context(self, db) -> ListContext:  # type: ignore[no-untyped-def]
        set_audit_actor(db, actor_type="user", actor_id=ACTOR)
        return ListContext(
            db=db,
            tenant_id=self.cast.organisation,
            actor=None,
            actor_id=ACTOR,
            now=datetime.now(UTC),
            audience=STAFF,
            key=str(uuid4()),
        )

    def said(self, action: str) -> int:
        with self.session() as db:
            return db.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(
                    AuditEvent.tenant_id == self.cast.organisation,
                    AuditEvent.action == action,
                )
            )

    def receipt(self, row_id: str) -> tuple[str, int | None]:
        """(why it is held, the n of its own entry)."""
        with self.session() as db:
            row = db.scalars(
                select(ReceivedTotal).where(
                    ReceivedTotal.tenant_id == self.cast.organisation,
                    ReceivedTotal.told_id == row_id,
                )
            ).one()
            return row.held, row.entry_n

    def receivable(self) -> Decimal:
        return self._balance("account:receivable")

    def vat_account(self) -> Decimal:
        return self._balance("own:vat_due")

    def _balance(self, account: str) -> Decimal:
        with self.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            return balance(ctx, self.held.ids[account])

    def journals(self) -> int:
        """The entries made of daily totals."""
        with self.session() as db:
            return db.scalar(
                select(func.count())
                .select_from(JournalEntry)
                .where(
                    JournalEntry.tenant_id == self.cast.organisation,
                    JournalEntry.source_document_kind == "daily_total",
                )
            )

    def _month(self, db) -> FiscalPeriod:  # type: ignore[no-untyped-def]
        return db.scalars(
            select(FiscalPeriod).where(
                FiscalPeriod.tenant_id == self.cast.organisation,
                FiscalPeriod.start_date <= self.day,
                FiscalPeriod.end_date >= self.day,
            )
        ).one()

    def close_says(self) -> list[str]:
        """What the two required checks have open at the close of the month."""
        with self.cast.staff("controller", CONTROLLER) as ctx:
            return month_end.open_controls(ctx.db, self._month(ctx.db))

    def month(self, action: str, **more: object) -> None:
        with self.cast.app_key(), self.cast.staff("controller", CONTROLLER) as ctx:
            carry_out(
                ctx,
                FiscalPeriod,
                action,
                self._month(ctx.db).id,
                key=f"{self.held.run}:{action}:{uuid4()}",
                **more,
            )

    def entries(self) -> set[tuple]:
        """What the month of the totals holds; a reversal adds none there."""
        first = self.day.replace(day=1)
        last = datetime.now(UTC).date().replace(day=1)
        with self.session() as db:
            return set(
                db.execute(
                    select(
                        JournalEntry.number,
                        JournalEntry.posting_date,
                        JournalEntry.total_debit,
                    ).where(
                        JournalEntry.tenant_id == self.cast.organisation,
                        JournalEntry.posting_date >= first,
                        JournalEntry.posting_date < last,
                    )
                ).all()
            )

    def place_vat(self) -> None:
        """The job that puts in the register what has no outcome yet."""
        with job_run("accounting:book_daily_total"), self.session() as db:
            offer_vat_job(db, None, SimpleNamespace(tenant_id=self.cast.organisation))

    def register(self) -> tuple[Decimal, list[str]]:
        """(VAT in the register, one taken back counted the other way; the
        source of each entry)."""
        with self.session() as db:
            sets = db.scalars(
                select(TaxDeterminationSet).where(
                    TaxDeterminationSet.tenant_id == self.cast.organisation
                )
            ).all()
            net = sum(
                (-s.tax_amount if s.sent_back else s.tax_amount for s in sets),
                Decimal(0),
            )
            return net, [s.source_ref for s in sets]

    def total_id(self, row_id: str) -> str:
        with self.session() as db:
            return db.scalars(
                select(ReceivedTotal.total_id).where(
                    ReceivedTotal.tenant_id == self.cast.organisation,
                    ReceivedTotal.told_id == row_id,
                )
            ).one()


@pytest.fixture
def cast(world, database: dict[str, str]):  # type: ignore[no-untyped-def]
    made = Cast(world, database)
    yield made
    made.close()


def _at_once(*asks: Callable[[], object]) -> list[object]:
    start = threading.Barrier(len(asks))
    answers: list[object] = [None] * len(asks)

    def run(at: int, ask: Callable[[], object]) -> None:
        start.wait(timeout=10)
        try:
            answers[at] = ask()
        except Exception as error:  # shown by the assertion
            answers[at] = error

    threads = [
        threading.Thread(target=run, args=(at, ask)) for at, ask in enumerate(asks)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    return answers


_SHOWN = {
    "book_again": (book_again.book_again, book_again.book_again_shown),
    "take_out": (book_again.take_out, book_again.take_out_shown),
}


def _press(books: _Books, action: str, line: str, seal: str, key: str = "") -> str:
    """The button as its page runs it: the turn, then what was shown. ``key``: of
    the form, where the same one is sent more than once."""
    do, shown = _SHOWN[action]
    with books.session() as db:
        ctx = books.context(db)
        ctx = replace(ctx, key=key or ctx.key)
        book_again.turn(ctx, line)
        with asking(seal), calculated(ctx, action, line, {}, shown):
            do(ctx, line, {})
    return "done"


def _shown(books: _Books, action: str, line: str):  # type: ignore[no-untyped-def]
    with pytest.raises(PreviewAsked) as asked:
        _press(books, action, line, "")
    return asked.value.preview


def _done(books: _Books, action: str, line: str):  # type: ignore[no-untyped-def]
    """Shown, then confirmed. Returns what was shown."""
    preview = _shown(books, action, line)
    assert _press(books, action, line, preview.seal) == "done"
    return preview.worked


def _say(books: _Books, line: str, counts: str, which: str = "") -> None:
    said = {"counts": counts, "why": "compared", "which": which}
    with books.session() as db:
        ctx = books.context(db)
        book_again.turn(ctx, line)
        book_again.does_it_count(ctx, line, said)


def _judge(books: _Books) -> None:
    with job_run("accounting:book_daily_total"), books.session() as db:
        totals_restore.judge(db, books.cast.organisation)


def _all_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sender's lists are read to their end: what was not told is gone."""
    monkeypatch.setattr(totals_restore, "_connected", lambda *a: {uuid4()})
    monkeypatch.setattr(totals_restore, "_read_to_end", lambda *a: True)


def _stand(books: _Books, owed: str, vat: str) -> None:
    """The ledger and the register say the same."""
    assert books.receivable() == Decimal(owed)
    assert books.vat_account() == -Decimal(vat)
    assert books.register()[0] == Decimal(vat)


def _changed(books: _Books) -> None:
    """107.50 booked before the restore; the sender now says 129 for that day."""
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    _stand(books, "107.50", "7.50")
    books.restored()
    books.told("new", 1, "120.00", "after", vat="9.00")
    _stand(books, "107.50", "7.50")  # nothing moves by itself
    assert set(books.lines()) == {Decimal("107.50"), Decimal("129")}


@pytest.mark.parametrize(
    ("action", "row_id"), [("take_out", "old"), ("book_again", "new")]
)
def test_107_50_becomes_129_whichever_line_is_pressed(
    cast, monkeypatch, action, row_id
) -> None:
    """The accountant's difference of 21.50, by two ordinary entries."""
    books = _Books(cast, monkeypatch)
    _changed(books)
    shown = _done(books, action, books.line(row_id))
    totals = dict(shown.totals)
    assert totals["VAT in the register"] == Decimal("1.50")
    assert Decimal("21.50") in totals.values()
    assert Decimal("-20.00") in totals.values()
    _stand(books, "129.00", "9.00")
    assert not books.lines() and books.journals() == 2
    assert books.receipt("old") == ("", 0) and books.receipt("new") == ("", 1)
    assert books.said("booking.totals_put_right") == 1
    with books.session() as db:
        said = db.scalars(
            select(AuditEvent.details).where(
                AuditEvent.tenant_id == books.cast.organisation,
                AuditEvent.action == "booking.totals_put_right",
            )
        ).one()
        # two totals that are both NGN 1: the receipt tells them apart (D-2296)
        ids = {
            row.told_id: f"NGN 1 of {books.day}, receipt {row.id}"
            for row in db.scalars(
                select(ReceivedTotal).where(
                    ReceivedTotal.tenant_id == books.cast.organisation
                )
            )
        }
        assert said == {"out": [ids["old"]], "book": [ids["new"]]}
        back = db.scalars(
            select(JournalEntry).where(
                JournalEntry.tenant_id == books.cast.organisation,
                JournalEntry.reverses_journal_id.is_not(None),
            )
        ).one()
        assert back.entry_date == books.day  # its sale day, for the figure by day


def test_a_second_press_and_a_lost_answer_post_nothing(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _changed(books)
    line = books.line("new")
    seal = _shown(books, "book_again", line).seal
    assert _press(books, "book_again", line, seal) == "done"
    held = books.entries()
    for again in (line, line):
        with pytest.raises(ConflictError):
            _press(books, "book_again", again, seal)
    _judge(books)
    books.place_vat()
    assert books.entries() == held and not books.lines()
    _stand(books, "129.00", "9.00")


def test_the_same_form_sent_again_posts_nothing(cast, monkeypatch) -> None:
    """The same key and the same seal: at once, and after 107.50 went, came back by
    a press of its own and was lost once more. Then it is a new question."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    line, key = books.line("old"), str(uuid4())
    seal = _shown(books, "take_out", line).seal
    assert _press(books, "take_out", line, seal, key) == "done"
    _stand(books, "0", "0")
    with pytest.raises(ConflictError, match="Nothing is left"):
        _press(books, "take_out", line, seal, key)
    _stand(books, "0", "0")
    assert books.said("booking.totals_put_right") == 1

    books.told("old", 1, "100.00", "after", vat="7.50")
    _done(books, "book_again", books.line("old"))
    books.restored("again")
    _judge(books)
    assert books.line("old") == line
    with pytest.raises((ConflictError, PreviewAsked)):
        _press(books, "take_out", line, seal, key)
    _stand(books, "107.50", "7.50")
    assert books.receipt("old")[1] == 2


def test_a_press_nobody_was_shown_does_nothing(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _changed(books)
    line = books.line("old")
    with pytest.raises(ConflictError), books.session() as db:
        book_again.take_out(books.context(db), line, {})
    _stand(books, "107.50", "7.50")


@pytest.mark.parametrize(
    "said",
    [
        {"owner": "somebody_else"},
        {
            "lines": [
                ["role:receivable", "129.00", "0", [], []],
                ["role:no_such_role", "0", "129.00", [], []],
            ]
        },
    ],
)
def test_a_total_these_books_do_not_take_stops_the_whole_group(
    cast, monkeypatch, said
) -> None:
    """The old one stays too: never half a group, never a part of a total."""
    books = _Books(cast, monkeypatch)
    books.told("old", 1, "107.50", "")
    books.restored()
    books.told("new", 1, "129.00", "after", **said)
    for action, row_id in (("take_out", "old"), ("book_again", "new")):
        with pytest.raises(ConflictError, match="can't be booked"):
            _press(books, action, books.line(row_id), "")
    assert books.receivable() == Decimal("107.50") and books.journals() == 1


def test_one_that_cannot_be_read_stops_no_other(cast, monkeypatch) -> None:
    """D-2491. 107.50 of one day is told as 129 with a word unknown here and a rest
    that can't be read; 53.75 of the next day is told as 64.50. All four are listed and
    the second day is put right; the first waits for the update and is then booked."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    first, second = books.day, books.day + timedelta(days=1)
    books.told("old", 1, "100.00", "", vat="7.50")
    books.day = second
    books.told("next", 2, "50.00", "", vat="3.75")
    _stand(books, "161.25", "11.25")
    books.restored()
    books.day = first
    odd = {"gross": True, "may_post_later": "no"}
    books.told("bad", 1, "120.00", "after", vat="9.00", **odd)
    books.day = second
    books.told("made", 2, "60.00", "after", vat="4.50")
    _judge(books)
    amounts = {Decimal("107.50"), Decimal("129"), Decimal("53.75"), Decimal("64.50")}
    assert set(books.lines()) == amounts
    line = books.line("bad")
    why = "It can't be read here: may_post_later of a daily total is no yes or no"
    assert why in (books.reason(line) or "")

    _done(books, "book_again", books.line("made"))
    _stand(books, "172.00", "12.00")
    for action, row_id in (("take_out", "old"), ("book_again", "bad")):
        with pytest.raises(ConflictError, match="can't be read here"):
            _press(books, action, books.line(row_id), "")
    _month_told(books, 2, "after")
    said = " | ".join(_refused_close(books))
    assert "(129.00) counts and can't be read here" in said
    _stand(books, "172.00", "12.00")

    # the update knows the word, and by it how the rest is read
    known = {**daily_total.DAILY_TOTAL_WORDS, "gross": True}
    monkeypatch.setattr(daily_total, "DAILY_TOTAL_WORDS", known)
    monkeypatch.setattr(
        daily_total,
        "_yes_or_no",
        stand_in(daily_total._yes_or_no, lambda value, word: value in (True, "yes")),
    )
    _judge(books)
    assert set(books.lines()) == {Decimal("107.50"), Decimal("129")}
    assert books.line("bad") != line
    _done(books, "book_again", books.line("bad"))
    _stand(books, "193.50", "13.50")
    assert books.lines() == {}


def test_one_that_cannot_be_read_and_does_not_count_leaves_what_stood(
    cast, monkeypatch
) -> None:
    """D-2491: two words, and the day is as it was before the restore."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    books.restored()
    odd = {"gross": True, "may_post_later": "no"}
    books.told("bad", 1, "120.00", "after", vat="9.00", **odd)
    old = books.line("old")
    _say(books, books.line("bad"), "no")
    assert set(books.lines()) == {Decimal("107.50")}
    _say(books, old, "yes")
    assert books.lines() == {} and books.journals() == 1
    _stand(books, "107.50", "7.50")


def test_two_presses_at_once_do_it_once(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _changed(books)
    old, new = books.line("old"), books.line("new")
    out, into = (
        _shown(books, action, line).seal
        for action, line in (("take_out", old), ("book_again", new))
    )
    answers = _at_once(
        lambda: _press(books, "take_out", old, out),
        lambda: _press(books, "book_again", new, into),
    )
    assert answers.count("done") == 1, answers
    other = next(one for one in answers if one != "done")
    assert isinstance(other, ConflictError | PreviewAsked), answers
    _stand(books, "129.00", "9.00")
    assert books.journals() == 2 and not books.lines()


def test_a_fault_halfway_leaves_nothing_half(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _changed(books)
    line = books.line("new")
    seal = _shown(books, "book_again", line).seal
    with monkeypatch.context() as broken:  # after the entries, at the register
        broken.setattr(totals_flow, "take_out", lambda *a: "the register is shut")
        with pytest.raises(ConflictError, match="Nothing was done"):
            _press(books, "book_again", line, seal)
    _stand(books, "107.50", "7.50")
    assert books.journals() == 1 and len(books.lines()) == 2
    assert books.receipt("old")[1] == 1
    _done(books, "book_again", line)
    _stand(books, "129.00", "9.00")


def test_vat_the_register_refuses_stops_the_whole_press(cast, monkeypatch) -> None:
    """A4 (Codex 1): 107.50 with 7.50 becomes 129 with 9 at a code that Tax does
    not know here. The old VAT stays, for the new can't come in."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    books.restored()
    figure = ["NGN", books.day.isoformat(), "nowhere", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "120.00", "9.00", "0"]]
    books.told("new", 1, "120.00", "after", vat="9.00", tax=tax)
    for action, row_id in (("take_out", "old"), ("book_again", "new")):
        line = books.line(row_id)
        seal = _shown(books, action, line).seal
        with pytest.raises(ConflictError, match="no tax code nowhere"):
            _press(books, action, line, seal)
        _stand(books, "107.50", "7.50")
    assert books.journals() == 1 and len(books.lines()) == 2


def test_an_ordinary_booking_still_notes_the_vat_and_tries_again(
    cast, monkeypatch
) -> None:
    books = _Books(cast, monkeypatch)
    books.with_vat()
    figure = ["NGN", books.day.isoformat(), "nowhere", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "100.00", "7.50", "0"]]
    books.told("a", 1, "100.00", "", vat="7.50", tax=tax)
    assert books.receivable() == Decimal("107.50")
    assert books.register()[0] == 0
    with books.session() as db:
        waits = db.scalar(
            select(ReceivedTotal.vat_note).where(
                ReceivedTotal.tenant_id == cast.organisation,
                ReceivedTotal.vat_placed.is_(False),
            )
        )
    assert "no tax code nowhere" in waits


def test_gone_back_and_gone_again_ends_at_nothing(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("old"))
    _stand(books, "0", "0")

    books.told("old", 1, "100.00", "after", vat="7.50")  # the sender has it
    _stand(books, "0", "0")
    _done(books, "book_again", books.line("old"))
    _stand(books, "107.50", "7.50")
    assert books.receipt("old") == ("", 2)

    books.restored("again")
    _judge(books)
    _done(books, "take_out", books.line("old"))
    _stand(books, "0", "0")
    assert books.receipt("old") == ("", 0) and not books.lines()


def test_two_restores_after_each_other(cast, monkeypatch) -> None:
    """107.50, then 129, then after a second restore 107.50 by other documents."""
    books = _Books(cast, monkeypatch)
    _changed(books)
    _done(books, "book_again", books.line("new"))
    books.restored("again")
    books.told("third", 1, "100.00", "again", vat="7.50")
    _stand(books, "129.00", "9.00")
    _done(books, "take_out", books.line("new"))
    _stand(books, "107.50", "7.50")
    assert not books.lines()
    assert [books.receipt(one)[1] for one in ("old", "new", "third")] == [0, 0, 1]


def test_a_word_never_leaves_out_the_vat_of_a_booked_one(cast, monkeypatch) -> None:
    """N1 (D-2397): USD 107.50 is in the ledger with VAT of 7.50; its total of VAT only
    was never taken, for no tax code is in USD here. After a restore the naira total
    of that day comes as 129. "No" to the VAT in USD would open the filing with 7.50
    in the ledger and none in the register: refused, its line stays."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    invoice, day = str(uuid4()), books.day.isoformat()
    dollars = {
        "currency": "USD",
        "rate": "1500",
        "document": ["invoice", invoice],
        "members": [["billing", "invoice", invoice, "book"]],
        "tax": [],
    }
    figure = ["USD", day, "std", "standard_rated", "0.075", "output", False]
    only = {
        "currency": "USD",
        "members": [],
        "lines": [],
        "tax": [[*figure, "100.00", "7.50", "0"]],
    }
    books.told("invoice", 1, "100.00", "", vat="7.50", **dollars)
    books.told("vat", 2, "0", "", **only)
    books.told("old", 1, "100.00", "", vat="7.50")
    ledger_was = books.vat_account()
    assert books.register()[0] == Decimal("7.50")  # of the naira alone

    books.restored()
    _all_read(monkeypatch)
    books.told("invoice", 1, "100.00", "after", vat="7.50", **dollars)
    books.told("new", 1, "120.00", "after", vat="9.00")
    books.told("vat again", 2, "0", "after", **only)
    line = books.line("vat again")
    with pytest.raises(
        ConflictError, match="in USD that would count book VAT of 7.50 and bring 0 to"
    ):
        _say(books, line, "no")
    assert books.reason(line) and books.receipt("invoice")[1] == 1
    assert (books.vat_account(), books.register()[0]) == (ledger_was, Decimal("7.50"))
    with books.session() as db:
        first = books.day.replace(day=1)
        said = total_vat._filing_stops(db, cast.organisation, first, books.day)
    assert "VAT that is not in the register yet" in said


def _two_of_a_day(books: _Books) -> None:
    """A 107.50 and B 215; the VAT of the whole day, 22.50, is said with A."""
    books.with_vat()
    day = books.day.isoformat()
    figure = ["NGN", day, "std", "standard_rated", "0.075", "output", False]
    tax = [[*figure, "300.00", "22.50", "0"]]
    books.told("a", 1, "100.00", "", vat="7.50", tax=tax)
    books.told("b", 2, "200.00", "", vat="15.00", tax=[])
    _stand(books, "322.50", "22.50")


def test_two_taxes_of_the_sender_that_are_one_here_both_reach_the_register(
    cast, monkeypatch
) -> None:
    """D-2365: 7.50 at "std" and 15.00 at "other", which is "std" here: 22.50 in the
    ledger and in the register, once; out and in again by the buttons."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            TOTAL_TAX_WORDS.domain,
            TOTAL_TAX_WORDS.key,
            "other=std",
            tenant_id=ctx.tenant_id,
        )
    day = books.day.isoformat()
    parts = (("std", "100.00", "7.50"), ("other", "200.00", "15.00"))
    said = {
        "lines": [
            ["role:receivable", "322.50", "0", [], []],
            ["role:revenue", "0", "300.00", [], [["revenue_class", "services"]]],
            *(
                [
                    "role:output_tax_settled",
                    "0",
                    vat,
                    [],
                    books.taxed(word),
                ]
                for word, _, vat in parts
            ),
        ],
        "tax": [
            ["NGN", day, word, "standard_rated", "0.075", "output", False, *sums, "0"]
            for word, *sums in parts
        ],
    }
    for _again in range(2):
        books.told("a", 1, "322.50", "", **said)
        books.place_vat()
        _stand(books, "322.50", "22.50")
        assert len(books.register()[1]) == 1
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("a"))
    _stand(books, "0", "0")
    books.told("a", 1, "322.50", "after", **said)
    _done(books, "book_again", books.line("a"))
    _stand(books, "322.50", "22.50")
    assert not books.lines() and len(books.register()[1]) == 3


def test_a_day_whose_vat_is_on_one_total_moves_as_a_whole(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _two_of_a_day(books)
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    members = [["billing", "posting", one, "book"] for one in ("a", "b")]
    books.told("both", 1, "300.00", "after", vat="22.50", members=members)
    _stand(books, "322.50", "22.50")
    _done(books, "book_again", books.line("both"))
    _stand(books, "322.50", "22.50")  # never 645, never 45
    assert books.journals() == 3 and not books.lines()


def _a_comes_as_129(books: _Books) -> str:
    """After a restore B 215 is told again as it was, and A 107.50 comes as 129 with
    the 24 of both. Returns the line of the new A."""
    _two_of_a_day(books)
    books.restored()
    books.told("b", 2, "200.00", "after", vat="15.00", tax=[])
    figure = ["NGN", books.day.isoformat(), "std", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "320.00", "24.00", "0"]]
    books.told("new a", 1, "120.00", "after", vat="9.00", tax=tax)
    return books.line("new a")


def test_the_vat_of_a_day_is_never_split_by_a_word(cast, monkeypatch) -> None:
    """A2 (Codex 5), J4: "no" to the new A would leave 15 in the ledger and nothing
    in the register. The word is kept, its press is refused, the line stays open and
    nothing moved. Taken back, the press brings 344 and 24 to both."""
    books = _Books(cast, monkeypatch)
    line = _a_comes_as_129(books)
    _say(books, line, "no")
    old = books.line("a")
    with pytest.raises(ConflictError, match="whole day"):
        _press(books, "take_out", old, "")
    _stand(books, "322.50", "22.50")
    assert set(books.lines().values()) == {old} and books.journals() == 2
    _say(books, line, "yes")  # as the sender says
    _done(books, "book_again", books.line("new a"))
    _stand(books, "344.00", "24.00")
    assert not books.lines() and books.journals() == 3


@pytest.mark.parametrize("new_first", [True, False])
def test_a_day_typed_again_is_kept_as_it_was_by_two_words(
    cast, monkeypatch, new_first
) -> None:
    """D-2321: 322.50 and 22.50 stay, by words only."""
    books = _Books(cast, monkeypatch)
    words = [(_a_comes_as_129(books), "no"), (books.line("a"), "yes")]
    for line, counts in words if new_first else reversed(words):
        assert books.lines()
        _say(books, line, counts)
    assert not books.lines() and books.journals() == 2
    _stand(books, "322.50", "22.50")


def test_a_vat_carrier_left_out_after_a_second_restore(cast, monkeypatch) -> None:
    """D-2357 and D-2360: A carries 22.50 for itself and B. Both are taken out and
    told again after a second restore. Without A, B never comes in with 15 in the
    ledger and nothing in the register; "no" to B too leaves nothing."""
    books = _Books(cast, monkeypatch)
    _two_of_a_day(books)
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("a"))
    _stand(books, "0", "0")
    books.restored("again")
    figure = ["NGN", books.day.isoformat(), "std", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "300.00", "22.50", "0"]]
    books.told("a", 1, "100.00", "again", vat="7.50", tax=tax)
    books.told("b", 2, "200.00", "again", vat="15.00", tax=[])
    carrier = books.line("a")
    _say(books, carrier, "no")
    line = books.line("b")
    with pytest.raises(ConflictError, match="whole day"):
        _press(books, "book_again", line, "")
    _stand(books, "0", "0")
    _say(books, line, "no")
    assert not books.lines()
    _stand(books, "0", "0")


def test_a_word_is_for_the_whole_day_and_is_taken_back(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    _two_of_a_day(books)
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    line = books.line("b")
    _say(books, line, "yes")
    assert not books.lines()
    _stand(books, "322.50", "22.50")
    _say(books, line, "no")  # as the sender says
    assert len(books.lines()) == 2
    _done(books, "take_out", books.line("b"))
    _stand(books, "0", "0")


def _dollars(books: _Books, row_id: str, mark: str, rate: str, invoice: UUID) -> None:
    books.told(
        row_id,
        1,
        "100.00",
        mark,
        currency="USD",
        rate=rate,
        document=["invoice", str(invoice)],
        members=[["billing", "invoice", str(invoice), "book"]],
    )


def test_a_dollar_invoice_at_another_rate_takes_its_payment_with_it(
    cast, monkeypatch
) -> None:
    """USD 100 from 1,500 to 1,600, paid at 1,650: the difference of 15,000
    becomes 5,000 and nothing stays owed."""
    books = _Books(cast, monkeypatch)
    with cast.staff("setup", SETUP) as ctx:
        account = open_account(ctx, books.held, "currency_difference", "cost")
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            account,
            tenant_id=ctx.tenant_id,
        )
    invoice, payment = uuid4(), uuid4()
    paid = {
        "currency": "USD",
        "rate": "1650",
        "document": ["payment", str(payment)],
        "members": [["billing", "payment", str(payment), "book"]],
        "settles": [[0, "billing", "invoice", str(invoice)]],
        "lines": [
            ["role:receivable", "0", "100.00", [], []],
            ["role:prepaid_funding", "100.00", "0", [], []],
        ],
    }
    _dollars(books, "invoice", "", "1500", invoice)
    books.told("payment", 2, "100.00", "", **paid)
    difference = "own:currency_difference"
    assert books.receivable() == 0
    assert books._balance(difference) == Decimal("-15000")

    books.restored()
    _dollars(books, "dearer", "after", "1600", invoice)
    books.told("payment", 2, "100.00", "after", **paid)
    assert books._balance(difference) == Decimal("-15000")
    shown = _done(books, "book_again", books.line("dearer"))
    assert any(row[0] == "Currency difference again" for row in shown.rows)
    # A9 (D-2304): USD 100 for USD 100 is 0.00, and in naira 10,000 moves
    totals = {name: net for name, net in shown.totals if "the books' currency" in name}
    revenue = [net for name, net in totals.items() if "receivable" not in name.lower()]
    assert Decimal("-10000") in revenue and Decimal(0) in totals.values()
    assert all("(NGN)" in name for name in totals)
    assert books.receivable() == 0
    assert books._balance(difference) == Decimal("-5000")
    assert not books.lines()


def test_a_lost_dollar_credit_note_stays_and_the_naira_sale_goes(
    cast, monkeypatch
) -> None:
    """A1 (D-2302): 107.50 and a dollar credit note T of one day are lost. T
    can't go by itself, so it stays by a word for T alone; the sale typed again
    books, and one sale is 107.50 and VAT 7.50, never 215 and 15."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    invoice = uuid4()
    _dollars(books, "invoice", "", "1500", invoice)
    credit = {
        "currency": "USD",
        "rate": "1500",
        "undoes": ["invoice", str(invoice)],
        "members": [["billing", "invoice", str(invoice), "end"]],
        "lines": [
            ["role:receivable", "0", "100.00", [], []],
            ["role:revenue", "100.00", "0", [], [["revenue_class", "services"]]],
        ],
    }
    books.told("credit", 2, "100.00", "", **credit)
    books.told("sale", 1, "100.00", "", vat="7.50")
    _stand(books, "107.50", "7.50")
    books.restored()
    _dollars(books, "invoice", "after", "1500", invoice)
    _all_read(monkeypatch)
    _judge(books)
    with pytest.raises(ConflictError, match="Does it count"):
        _press(books, "take_out", books.line("sale"), "")
    _say(books, books.line("credit"), "yes")
    assert len(books.lines()) == 1
    _done(books, "take_out", books.line("sale"))
    _stand(books, "0", "0")
    books.day = books.day.replace(day=12)
    books.told("typed again", 1, "100.00", "after", vat="7.50")
    _stand(books, "107.50", "7.50")
    assert not books.lines()


def test_two_amounts_of_one_dollar_invoice_are_told_apart(cast, monkeypatch) -> None:
    """A3 (Codex 3): USD 100 at 1,500 is booked, the sender says 1,600. One line
    for both: "no" to the new and "yes" to the old each name their total."""
    books = _Books(cast, monkeypatch)
    invoice = uuid4()
    _dollars(books, "old", "", "1500", invoice)
    books.restored()
    _dollars(books, "new", "after", "1600", invoice)
    (line,) = books.lines().values()
    with books.session() as db:
        offered = {
            name: row_id for row_id, name in book_again.which_total(books.context(db))
        }
    assert {name.split(" at ")[1] for name in offered} == {
        "1500, not told again",
        "1600, told now",
    }
    with pytest.raises(ConflictError, match="Choose which total"):
        _say(books, line, "no")
    old, new = (
        next(row_id for name, row_id in offered.items() if f" at {rate}," in name)
        for rate in ("1500", "1600")
    )
    _say(books, line, "no", new)
    assert books.lines()  # the old one still has to go or to stay
    _say(books, line, "yes", old)
    assert not books.lines()
    assert books.receivable() == Decimal("150000.00") and books.journals() == 0


def test_yes_keeps_only_what_stood(cast, monkeypatch) -> None:
    """A3 (D-2305): 107.50 is booked; 129 of other documents came after the first
    restore and nobody pressed; the second restore loses both."""
    books = _Books(cast, monkeypatch)
    _changed(books)
    books.restored("again")
    _all_read(monkeypatch)
    _judge(books)
    _say(books, books.line("old"), "yes")
    assert not books.lines()
    _judge(books)
    _stand(books, "107.50", "7.50")
    assert books.receipt("new") == ("", 0)


def test_a_closed_month_keeps_what_it_holds(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    _month_told(books, 1)
    books.month("close")
    held = books.entries()
    books.restored()
    books.told("new", 1, "120.00", "after", vat="9.00")
    _done(books, "take_out", books.line("old"))
    assert books.entries() == held
    _stand(books, "129.00", "9.00")


@pytest.mark.parametrize(
    ("action", "row_id"), [("take_out", "old"), ("book_again", "new")]
)
def test_an_old_total_that_was_refused_leaves_the_register_only(
    cast, monkeypatch, action, row_id
) -> None:
    """D-2012: 250 and VAT 17 refused, its month closed; restored, the same day
    comes as 260 and VAT 18. One journal, one VAT result."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.month("close")
    books.told("old", 1, "250.00", "", vat="17")
    books.month("reopen", reason="The total waits")
    books.restored()
    books.told("new", 1, "260.00", "after", vat="18")
    assert books.journals() == 0
    _done(books, action, books.line(row_id))
    assert books.journals() == 1 and not books.lines()
    _stand(books, "278.00", "18")
    _judge(books)
    books.place_vat()
    _stand(books, "278.00", "18")


def test_a_total_arriving_during_a_press_is_never_done_unseen(
    cast, monkeypatch
) -> None:
    books = _Books(cast, monkeypatch)
    _changed(books)
    line = books.line("new")
    seal = _shown(books, "book_again", line).seal
    answers = _at_once(
        lambda: _press(books, "book_again", line, seal),
        lambda: books.told("third", 2, "5.00", "after", book=False),
    )
    assert answers[1] is None, answers
    if answers[0] == "done":  # the press was first: an ordinary total since
        assert books.receivable() == Decimal("129.00")
    else:
        assert isinstance(answers[0], PreviewAsked), answers
        assert books.receipt("third")[0]
        _stand(books, "107.50", "7.50")


def test_with_no_connection_left_a_person_says_it_and_presses(
    cast, monkeypatch
) -> None:
    """D-2011: nothing reads the sender any more; whether the old one is gone
    only a person can say."""
    books = _Books(cast, monkeypatch)
    books.told("old", 1, "300.00", "")
    books.restored()
    books.told("new", 2, "250.00", "after", book=False)
    _judge(books)
    line = books.line("new")
    with pytest.raises(ConflictError, match="Say it first"):
        _press(books, "book_again", line, "")
    _say(books, books.line("old"), "no")
    _done(books, "book_again", line)
    assert books.receivable() == Decimal("250.00")
    assert not books.lines()


def test_one_that_takes_back_waits_for_what_it_takes_back(cast, monkeypatch) -> None:
    """D-2249: number 3 takes a sale of number 2 back and comes first."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "10.00", "")
    back = [
        ["role:receivable", "0", "100.00", [], []],
        ["role:revenue", "100.00", "0", [], [["revenue_class", "services"]]],
    ]
    members = [["billing", "posting", "sale", "end"]]
    books.told("back", 3, "100.00", "", lines=back, takes_back=[2], members=members)
    assert books.receivable() == Decimal("10.00")
    waiting = books.queued[-1]
    assert waiting.content["number"] == 3
    books.told("sale", 2, "100.00", "")
    assert books.receivable() == Decimal("110.00")
    with job_run("accounting:book_daily_total"), books.session() as db:
        book_total(db, waiting, SimpleNamespace(tenant_id=cast.organisation))
    assert books.receivable() == Decimal("10.00") and not books.lines()


def _takes_back(books: _Books, mark: str = "", **more: object) -> None:
    """Number 3 takes back the 100 of number 2."""
    back = [
        ["role:receivable", "0", "100.00", [], []],
        ["role:revenue", "100.00", "0", [], [["revenue_class", "services"]]],
    ]
    members = [["billing", "posting", "sale", "end"]]
    said = {"lines": back, "takes_back": [2], "members": members} | more
    books.told("back", 3, "100.00", mark, **said)


def _look_again(books: _Books) -> None:
    """What waits looks once more."""
    with job_run("accounting:book_daily_total"), books.session() as db:
        book_total(
            db, books.queued[-1], SimpleNamespace(tenant_id=books.cast.organisation)
        )


def test_a_reversal_that_comes_first_of_all_waits(cast, monkeypatch) -> None:
    """A5 (Codex 4): nothing is here below number 3, and the list is not read to
    its end: the books never show -100 before the sale."""
    books = _Books(cast, monkeypatch)
    _takes_back(books)
    assert books.receivable() == 0 and books.journals() == 0
    _look_again(books)
    assert books.receivable() == 0
    books.told("sale", 2, "100.00", "")
    _takes_back(books)
    assert books.receivable() == 0 and books.journals() == 2
    assert not books.lines()


def test_one_from_before_these_books_is_told_by_the_list_read_to_its_end(
    cast, monkeypatch
) -> None:
    """A sender never restored: number 2 is not in a list that was read whole and
    has nothing waiting, so it was never sent here."""
    books = _Books(cast, monkeypatch)
    _takes_back(books)
    assert books.journals() == 0
    asked = []

    def read(db, tenant_id, code, since, *, to_the_end=False):
        asked.append(to_the_end)
        return {books.connection}

    monkeypatch.setattr(totals_restore, "read_connections", read)
    _look_again(books)
    assert books.receivable() == Decimal("-100.00") and asked == [True]
    assert not books.lines()


def test_a_reversal_of_a_total_left_out_is_tried_no_more(cast, monkeypatch) -> None:
    """A5: a person said that the sale of 100 doesn't count. Its reversal is
    listed, and its press alone is refused; "no" to both leaves nothing."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "10.00", "")
    books.restored()
    books.told("a", 1, "10.00", "after")
    books.told("sale", 2, "100.00", "after")  # not compared yet: a person decides
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    books.day = books.day.replace(day=11)
    _takes_back(books, "after")
    waiting = len(books.queued)
    (sale,) = {row.listed for row in books._receipts("sale")}
    _say(books, sale, "no")
    _look_again(books)
    assert len(books.queued) == waiting  # not queued once more
    line = books.line("back")
    with pytest.raises(ConflictError, match="takes back number 2"):
        _press(books, "book_again", line, "")
    assert books.receivable() == Decimal("10.00")
    _say(books, line, "no")
    assert not books.lines() and books.receivable() == Decimal("10.00")


def test_a_dollar_reversal_of_an_invoice_left_out_is_tried_no_more(
    cast, monkeypatch
) -> None:
    """D-2359: USD 100 doesn't count, a person said. Its reversal names the invoice
    as the document it takes back: it is listed too, and "no" to it ends it."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "10.00", "")
    books.restored()
    books.told("a", 1, "10.00", "after")
    invoice = uuid4()
    _dollars(books, "invoice", "after", "1500", invoice)  # not compared yet
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    books.day = books.day.replace(day=11)
    credit = {
        "currency": "USD",
        "rate": "1500",
        "undoes": ["invoice", str(invoice)],
        "takes_back": [1],
        "members": [["billing", "invoice", str(invoice), "end"]],
        "lines": [
            ["role:receivable", "0", "100.00", [], []],
            ["role:revenue", "100.00", "0", [], [["revenue_class", "services"]]],
        ],
    }
    books.told("credit", 2, "100.00", "after", **credit)
    waiting = len(books.queued)
    _look_again(books)
    assert len(books.queued) == waiting + 1  # the invoice may still come in
    _say(books, books.line("invoice"), "no")
    waiting = len(books.queued)
    _look_again(books)
    assert len(books.queued) == waiting  # not queued once more
    line = books.line("credit")
    with pytest.raises(ConflictError, match="takes back number 1"):
        _press(books, "book_again", line, "")
    _say(books, line, "no")
    assert not books.lines() and books.receivable() == Decimal("10.00")
    assert books.journals() == 1


def _credit_without_its_sale(books: _Books, monkeypatch: pytest.MonkeyPatch) -> str:
    """The credit of 107.50 passed its wait while its sale was in the books, and
    was refused for want of an account. The sale is taken out after a restore, then
    the account is said. Returns the line of the credit."""
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    books.told("sale", 2, "107.50", "")
    credit = {
        "takes_back": [2],
        "members": [["billing", "posting", "sale", "end"]],
        "lines": [
            ["role:receivable", "0", "107.50", [], []],
            ["role:to_be_paid_back", "107.50", "0", [], []],
        ],
    }
    sold = books.day
    books.day = sold.replace(day=11)
    books.told("credit", 3, "107.50", "", **credit)
    (line,) = books.lines().values()
    books.restored()
    _all_read(monkeypatch)
    books.told("credit", 3, "107.50", "after", **credit)
    books.day = sold
    _judge(books)
    _done(books, "take_out", books.line("sale"))
    assert books.receivable() == 0 and books.journals() == 1
    with books.cast.acting(*HEAD) as ctx:
        book_pay_back(ctx, books.held, f"walk:{books.held.run}:back")
    return line


@pytest.mark.parametrize("road", ["button", "month", "job"])
def test_a_refused_reversal_never_books_without_its_sale(
    cast, monkeypatch, road
) -> None:
    """D-2358: -107.50 is booked by no road until its sale is back."""
    books = _Books(cast, monkeypatch)
    line = _credit_without_its_sale(books, monkeypatch)

    def again() -> None:
        if road == "button":
            _done(books, "book_again", line)
        elif road == "month":
            assert _month_button(books, str(uuid4())) == "done"
        else:
            _the_job_that_books_again(books)

    if road == "button":
        with pytest.raises(ConflictError, match="number 2, which is not in the books"):
            again()
    else:
        again()
        assert "takes back number 2, which is not in the books" in books.reason(line)
    assert books.receivable() == 0 and books.journals() == 1

    # the way out: the sale counts and comes back, and its credit after it
    (sale,) = {row.listed for row in books._receipts("sale")}
    _say(books, sale, "yes")
    _done(books, "book_again", books.line("sale"))
    assert books.receivable() == Decimal("107.50")
    again()
    assert books.receivable() == 0 and not books.lines()


def test_a_refused_reversal_of_a_sale_left_out_is_listed_by_the_job(
    cast, monkeypatch
) -> None:
    """D-2358: the sender has the sale again and a person says "no": "no" to its
    credit too leaves nothing in the books and nothing open."""
    books = _Books(cast, monkeypatch)
    line = _credit_without_its_sale(books, monkeypatch)
    books.told("sale", 2, "107.50", "after")
    _say(books, books.line("sale"), "no")
    _the_job_that_books_again(books)
    assert books.receivable() == 0 and books.line("credit") == line
    assert "After a restore of the sender" in books.reason(line)
    _say(books, line, "no")
    assert books.receivable() == 0 and not books.lines()


def _both_booked(books: _Books, credited: int) -> None:
    """The sale of 100, number 2 of the 9th, and what takes it back, number 3 of
    the day ``credited``."""
    books.told("sale", 2, "100.00", "")
    books.day = books.day.replace(day=credited)
    _takes_back(books)
    assert books.receivable() == 0 and books.journals() == 2


@pytest.mark.parametrize("credited", [9, 10])
def test_a_sale_does_not_go_from_under_what_takes_it_back(
    cast, monkeypatch, credited
) -> None:
    """Both are booked; the sender has only the reversal again, which is clean. The
    sale alone never goes out: the books would show -100. K5: also where the
    reversal is of another day, so that nothing else brings it up."""
    books = _Books(cast, monkeypatch)
    _both_booked(books, credited)
    books.restored()
    _takes_back(books, "after")
    assert not books.lines()  # it stands: told again it waits for nothing
    _all_read(monkeypatch)
    _judge(books)
    with pytest.raises(ConflictError, match="takes back number 2"):
        _press(books, "take_out", books.line("sale"), "")
    assert books.receivable() == 0
    _say(books, books.line("sale"), "yes")
    assert not books.lines() and books.receivable() == 0


def test_a_sale_and_its_reversal_of_another_day_go_together(cast, monkeypatch) -> None:
    """K5: the sender has neither again: one press takes both out."""
    books = _Books(cast, monkeypatch)
    _both_booked(books, 10)
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    assert books.line("sale") and books.line("back")
    shown = _done(books, "take_out", books.line("sale"))
    assert set(dict(shown.totals).values()) == {Decimal(0)}
    assert books.receivable() == 0 and not books.lines()
    assert books.receipt("sale") == books.receipt("back") == ("", 0)


def _undone(books: _Books, action: str, line: str, match: str) -> None:
    """Shown, confirmed, refused by what would stand, and nothing of it is left."""
    seal = _shown(books, action, line).seal
    before = (books.receivable(), books.register(), books.journals(), books.lines())
    with pytest.raises(ConflictError, match=match):
        _press(books, action, line, seal)
    after = (books.receivable(), books.register(), books.journals(), books.lines())
    assert before == after


def test_a_sale_that_moved_to_another_total_never_goes_alone(cast, monkeypatch) -> None:
    """L2 (Codex 2): sale 100 as number 2, its reversal as number 3. After a restore
    number 4 holds that sale and 20 more. After the next one number 4 is gone: its
    press would leave -100, and number 3 still names number 2."""
    books = _Books(cast, monkeypatch)
    _both_booked(books, 10)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    books.restored()
    _takes_back(books, "after")
    _all_read(monkeypatch)
    books.day = books.day.replace(day=9)
    members = [["billing", "posting", one, "book"] for one in ("sale", "more")]
    books.told("both", 4, "120.00", "after", members=members)
    _done(books, "book_again", books.line("both"))
    assert books.receivable() == Decimal("20.00") and not books.lines()

    books.restored("again")
    books.day = books.day.replace(day=10)
    _takes_back(books, "again")
    _judge(books)
    _undone(
        books, "take_out", books.line("both"), "Number 3 of .* take back document sale"
    )
    assert books.receivable() == Decimal("20.00")
    _say(books, books.line("both"), "yes")  # as the refusal says
    assert not books.lines() and books.receivable() == Decimal("20.00")


@pytest.mark.parametrize("road", ["press", "itself", "button", "month", "job"])
def test_a_reversal_of_two_sales_never_stands_on_one(cast, monkeypatch, road) -> None:
    """L2 (Codex 3): 300 of two sales and their reversal are taken out. After the next
    restore number 2 is the sale of 100 alone, and number 3 again takes back both:
    -200 is booked by no road. ``itself``: by its first booking under a new id;
    the last three: refused at first for want of an account."""
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    books = _Books(cast, monkeypatch)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    sold, credited = books.day, books.day.replace(day=10)
    ends = {"members": [["billing", "posting", one, "end"] for one in "ab"]}
    lines = [
        ["role:receivable", "0", "300.00", [], []],
        ["role:revenue", "300.00", "0", [], [["revenue_class", "services"]]],
    ]
    both = [["billing", "posting", one, "book"] for one in "ab"]
    books.told("sales", 2, "300.00", "", members=both)
    books.day = credited
    books.told("back", 3, "300.00", "", takes_back=[2], lines=lines, **ends)
    assert books.receivable() == 0 and books.journals() == 2
    books.restored()
    _all_read(monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("sales"))
    assert books.receivable() == 0 and not books.lines()

    books.restored("again")
    books.day = sold
    alone = [["billing", "posting", "a", "book"]]
    books.told("left", 2, "100.00", "again", members=alone)
    assert books.receivable() == Decimal("100.00")
    if road in ("button", "month", "job"):
        lines[1] = ["role:to_be_paid_back", "300.00", "0", [], []]
    books.day = credited
    told = "back" if road == "press" else "back again"
    books.told(told, 3, "300.00", "again", takes_back=[2], lines=lines, **ends)
    (line,) = books.lines().values()
    before = books.journals()
    why = "take back document b, sold in number 2"
    if road == "press":
        _undone(books, "book_again", line, why)
    elif road != "itself":
        with cast.acting(*HEAD) as ctx:
            book_pay_back(ctx, books.held, f"walk:{books.held.run}:back")
        if road == "button":
            _undone(books, "book_again", line, why)
        elif road == "month":
            assert _month_button(books, str(uuid4())) == "done"
        else:
            _the_job_that_books_again(books)
    if road in ("itself", "month", "job"):
        assert why in books.reason(line)
    assert books.receivable() == Decimal("100.00") and books.journals() == before
    assert set(books.lines().values()) == {line}


def _takes_back_both(books: _Books, names: list[int], mark: str) -> None:
    """Number 3 takes back a of 100 and b of 200, sold in ``names``, the day after."""
    lines = [
        ["role:receivable", "0", "300.00", [], []],
        ["role:revenue", "300.00", "0", [], [["revenue_class", "services"]]],
    ]
    members = [["billing", "posting", one, "end"] for one in "ab"]
    books.day = books.day.replace(day=10)
    books.told(
        "back", 3, "300.00", mark, takes_back=names, lines=lines, members=members
    )


def test_another_applications_old_total_excuses_nothing(cast, monkeypatch) -> None:
    """N2 (Codex 1), one restore: number 2 of 100 and 200 becomes the 100 alone, and a
    new number 3 takes back both. Another application has an old number 2 without its
    content: 100 stays, never -200."""
    books = _Books(cast, monkeypatch)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    sales = [["billing", "posting", one, "book"] for one in "ab"]
    books.told("sales", 2, "300.00", "", members=sales)
    with books.session() as db:
        db.add(
            ReceivedTotal(
                tenant_id=cast.organisation,
                sender=str(uuid4()),
                application="academy",
                currency="NGN",
                number=2,
                documents=1,
                day=books.day,
            )
        )
    books.restored()
    _all_read(monkeypatch)
    books.told("left", 2, "100.00", "after", members=sales[:1])
    _done(books, "book_again", books.line("left"))
    assert books.receivable() == Decimal("100.00") and not books.lines()
    _takes_back_both(books, [2], "after")
    assert books.receivable() == Decimal("100.00")
    (line,) = books.lines().values()
    assert "take back document b, sold in number 2" in books.reason(line)


def test_a_total_not_kept_excuses_only_what_nothing_here_sold(
    cast, monkeypatch
) -> None:
    """P2 (Codex 3), one restore: number 1 of 50 stands and its content was not kept.
    Number 2 of 100 and 200 becomes the 100 alone, and a new number 3 takes back 350
    against 150: refused, 150 stays."""
    books = _Books(cast, monkeypatch)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    sold = books.day
    books.day = sold.replace(day=8)
    books.told("c", 1, "50.00", "")
    with books.session() as db:
        db.execute(
            update(ReceivedTotal)
            .where(
                ReceivedTotal.tenant_id == cast.organisation,
                ReceivedTotal.told_id == "c",
            )
            .values(message=null())
        )
    sales = [["billing", "posting", one, "book"] for one in "ab"]
    books.day = sold
    books.told("sales", 2, "300.00", "", members=sales)
    books.restored()
    _all_read(monkeypatch)
    books.day = sold.replace(day=8)
    books.told("c", 1, "50.00", "after")  # the sender still has it
    books.day = sold
    books.told("left", 2, "100.00", "after", members=sales[:1])
    _done(books, "book_again", books.line("left"))
    assert books.receivable() == Decimal("150.00") and not books.lines()
    lines = [
        ["role:receivable", "0", "350.00", [], []],
        ["role:revenue", "350.00", "0", [], [["revenue_class", "services"]]],
    ]
    members = [["billing", "posting", one, "end"] for one in "abc"]
    books.day = books.day.replace(day=10)
    more = {"takes_back": [1, 2], "lines": lines, "members": members}
    books.told("back", 3, "350.00", "after", **more)
    assert books.receivable() == Decimal("150.00")
    (line,) = books.lines().values()
    assert "take back document b, sold in number 2" in books.reason(line)


@pytest.mark.parametrize("before_these_books", [False, True])
def test_a_sale_the_named_total_never_held_is_no_old_sale(
    cast, monkeypatch, before_these_books
) -> None:
    """N2 (D-2393): number 2 only ever held the 100, and number 3 takes back 200 more
    that no total here sold: refused, 100 stays. Where it also names number 1, from
    before these books read the sender, the 200 is in their opening: it is booked."""
    books = _Books(cast, monkeypatch)
    monkeypatch.setattr(
        totals_restore, "read_connections", lambda *a, **k: {books.connection}
    )
    books.told("a", 2, "100.00", "")
    _takes_back_both(books, [1, 2] if before_these_books else [2], "")
    if before_these_books:
        assert books.receivable() == Decimal("-200.00") and not books.lines()
        return
    assert books.receivable() == Decimal("100.00") and books.journals() == 1
    (line,) = books.lines().values()
    assert "document b, which no total here ever sold" in books.reason(line)


def _filing(books: _Books) -> str:
    """Why the month of the totals can't be filed."""
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    with books.session() as db:
        return total_vat._filing_stops(
            db, books.cast.organisation, last.replace(day=1), last
        )


def _month_told(books: _Books, highest: int, mark: str = "") -> None:
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    books.closing_figure(last, highest, mark=mark)


def _taxed_back(
    books: _Books, mark: str, role: str = "revenue", *, book: bool = True
) -> None:
    """Number 3 of the 10th takes back a 107.50 and b 215, sold in number 2."""
    books.day = books.day.replace(day=10)
    figure = ["NGN", books.day.isoformat(), "std", "standard_rated", "0.075"]
    keys = [["revenue_class", "services"]] if role == "revenue" else []
    said = {
        "lines": [
            ["role:receivable", "0", "322.50", [], []],
            [f"role:{role}", "300.00", "0", [], keys],
            ["role:output_tax_settled", "22.50", "0", [], books.taxed()],
        ],
        "tax": [[*figure, "output", True, "300.00", "22.50", "0"]],
        "takes_back": [2],
        "members": [["billing", "posting", one, "end"] for one in "ab"],
    }
    books.told("back", 3, "322.50", mark, book=book, **said)


@pytest.mark.parametrize("sold", ["ab", "a"])
def test_a_reversal_no_job_has_booked_yet(cast, monkeypatch, sold) -> None:
    """P1 (Codex 2): the reversal of 322.50 has arrived and its job has not run: no
    line is open, and its VAT is in the register. With both sales here that is 22.50
    less 22.50 and holds nothing; with a alone 7.50 less 22.50: no return is filed."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    base, vat = ("300.00", "22.50") if sold == "ab" else ("100.00", "7.50")
    members = [["billing", "posting", one, "book"] for one in sold]
    books.told("sales", 2, base, "", vat=vat, members=members)
    _taxed_back(books, "", book=False)
    _month_told(books, 3)
    assert not books.lines() and books.journals() == 1
    assert books.register()[0] == Decimal(vat) - Decimal("22.50")
    said = _filing(books)
    if sold == "ab":
        assert said == ""
    else:
        assert f"number 3 of {books.day} takes a sale back" in said


def test_a_reversal_only_not_booked_holds_no_return(cast, monkeypatch) -> None:
    """N3a: the reversal of 322.50 is refused for want of an account. Its sale is here:
    22.50 less 22.50 is 0 in the register, which is right."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    members = [["billing", "posting", one, "book"] for one in "ab"]
    books.told("sales", 2, "300.00", "", vat="22.50", members=members)
    _taxed_back(books, "", role="to_be_paid_back")
    _month_told(books, 3)
    assert books.receivable() == Decimal("322.50") and len(books.lines()) == 1
    assert books.register()[0] == 0
    assert _filing(books) == ""


def test_a_sender_that_never_said_the_sale_holds_the_return(cast, monkeypatch) -> None:
    """N3c: never restored. 107.50 with 7.50 stands and the reversal of 322.50 is
    refused: 7.50 in the ledger, -15 in the register. Once the sender says the 215 too
    the register is right, and the reversal books."""
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    books = _Books(cast, monkeypatch)
    books.with_vat()
    alone = [["billing", "posting", "a", "book"]]
    books.told("left", 2, "100.00", "", vat="7.50", members=alone)
    sold = books.day
    _taxed_back(books, "")
    _month_told(books, 4)
    assert books.receivable() == Decimal("107.50")
    assert books.vat_account() == Decimal("-7.50")
    assert books.register()[0] == Decimal("-15.00")
    said = _filing(books)
    assert f"number 3 of {books.day} takes a sale back" in said
    assert said.endswith("the sender has to say that sale")

    books.day = sold
    books.told("b", 4, "200.00", "", vat="15.00")
    assert books.register()[0] == 0 and _filing(books) == ""
    _the_job_that_books_again(books)
    _stand(books, "0", "0")
    assert not books.lines()


def test_no_to_a_reversal_of_what_is_lost_opens_the_return(cast, monkeypatch) -> None:
    """N3b (Codex 2), one restore: 107.50 and 215 become the 107.50 alone, and a new
    reversal takes back both. It is listed at once; "no" and "Take out" leave 7.50 in
    the ledger and in the register, and the return opens. Then the sender says the 215
    after all: the word ends, and one press brings both in."""
    books = _Books(cast, monkeypatch)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    books.with_vat()
    both = [["billing", "posting", one, "book"] for one in "ab"]
    books.told("sales", 2, "300.00", "", vat="22.50", members=both)
    books.restored()
    _reads(books, monkeypatch)
    books.told("left", 2, "100.00", "after", vat="7.50", members=both[:1])
    _done(books, "book_again", books.line("left"))
    _stand(books, "107.50", "7.50")
    sold = books.day
    _taxed_back(books, "after")
    _month_told(books, 3, "after")
    assert books.register()[0] == Decimal("-15.00")
    line = books.line("back")
    assert "take back document b, sold in number 2" in books.reason(line)
    assert f"number 3 of {books.day} takes a sale back" in _filing(books)

    _say(books, line, "no")
    _done(books, "take_out", line)
    _stand(books, "107.50", "7.50")
    assert not books.lines() and _filing(books) == ""

    books.day = sold
    books.told("b", 4, "200.00", "after", vat="15.00")
    assert _filing(books)  # both are open
    _done(books, "book_again", books.line("b"))
    _stand(books, "0", "0")
    assert not books.lines() and _filing(books) == ""


def test_a_refused_sale_doesnt_hold_the_return(cast, monkeypatch) -> None:
    """N3: its VAT is due whether or not the ledger took its entry."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    month_end = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    lines = [
        ["role:receivable", "107.50", "0", [], []],
        ["role:to_be_paid_back", "0", "100.00", [], []],  # no account is said
        ["role:output_tax_settled", "0", "7.50", [], books.taxed()],
    ]
    books.told("a", 1, "100.00", "", vat="7.50", lines=lines)
    books.closing_figure(month_end, 1)
    assert books.journals() == 0 and books.lines()
    assert books.register()[0] == Decimal("7.50")
    with books.session() as db:
        first = books.day.replace(day=1)
        assert total_vat._filing_stops(db, cast.organisation, first, month_end) == ""


def test_what_was_only_received_before_did_not_stand(cast, monkeypatch) -> None:
    """L1 (Codex 1): A with the 22.50 of the day and B are held through a first
    restore and never booked. After the second, "no" to A: B with 15 never comes in,
    for the register would have nothing of it."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.restored()
    figure = ["NGN", books.day.isoformat(), "std", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "300.00", "22.50", "0"]]
    for mark in ("after", "again"):
        if mark == "again":
            books.restored(mark)
            _all_read(monkeypatch)
        books.told("a", 1, "100.00", mark, vat="7.50", tax=tax)
        books.told("b", 2, "200.00", mark, vat="15.00", tax=[])
        assert books.journals() == 0
    _judge(books)
    _say(books, books.line("a"), "no")
    line = books.line("b")
    with pytest.raises(ConflictError, match="whole day"):
        _press(books, "book_again", line, "")
    _stand(books, "0", "0")
    assert books.reason(line)  # open: nothing is filed


def test_a_reversal_keeps_its_sale_where_the_number_is_used_twice(
    cast, monkeypatch
) -> None:
    """K5: number 2 is now another sale, of 50. After a second restore too the
    reversal of 100 holds on to the first number 2: 50 is owed, never -50."""
    books = _Books(cast, monkeypatch)
    _both_booked(books, 10)
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    for mark in ("after", "again"):
        books.restored(mark)
        books.day = books.day.replace(day=12)
        books.told("second", 2, "50.00", mark)
        books.day = books.day.replace(day=10)
        _takes_back(books, mark)
        _all_read(monkeypatch)
        _judge(books)
        with pytest.raises(ConflictError, match="takes back number 2 of"):
            _press(books, "take_out", books.line("sale"), "")
        assert books.receivable() == Decimal("50.00")
    _say(books, books.line("sale"), "yes")
    assert not books.lines() and books.receivable() == Decimal("50.00")


def test_the_receiver_restored_alone_books_a_total_once(cast, monkeypatch) -> None:
    """The books as their backup left them: the later total never arrived here,
    and the sender, not restored, delivers it again. Emulated: a new set of
    books that has only what the backup held."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "100.00", "")
    books.told("b", 2, "250.00", "")
    books.told("b", 2, "250.00", "")
    assert not books.lines()
    assert books.journals() == 2
    assert books.receivable() == Decimal("350.00")


def test_both_restored_the_total_both_still_hold_is_not_booked_twice(
    cast, monkeypatch
) -> None:
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "100.00", "")
    books.restored()
    books.told("a", 1, "100.00", "after")
    books.told("a", 1, "100.00", "after")
    assert not books.lines()
    assert books.journals() == 1
    assert books.receivable() == Decimal("100.00")


def _noted(books: _Books, row_id: str) -> int | None:
    with books.session() as db:
        return db.scalars(
            select(ReceivedTotal.entry_n).where(
                ReceivedTotal.tenant_id == books.cast.organisation,
                ReceivedTotal.told_id == row_id,
            )
        ).one()


def test_an_ordinary_total_books_with_its_receipt_locked(cast, monkeypatch) -> None:
    """Under the loaded guard: the receipt the command notes the entry's number
    on is one it locked. The same total again books nothing and keeps it."""
    books = _Books(cast, monkeypatch)
    books.told("a", 1, "107.50", "")
    assert (books.journals(), _noted(books, "a")) == (1, 1)
    books.told("a", 1, "107.50", "")
    assert (books.journals(), _noted(books, "a")) == (1, 1)
    assert books.receivable() == Decimal("107.50")


# -- what a press is tied to, and what its history says (A10) -----------------


def test_what_was_shown_is_for_those_documents_and_that_button_only(
    cast, monkeypatch
) -> None:
    """D-2298: another total of the same number, day, amounts and count of
    documents is another answer; and "Take out" takes no answer of "Book again"."""
    books = _Books(cast, monkeypatch)
    _changed(books)
    line = books.line("old")
    shown = _shown(books, "take_out", line)
    receipts = {str(row.id) for one in ("old", "new") for row in books._receipts(one)}
    assert receipts < set(shown.worked.bound)  # and the entry that goes out
    do, works_out = _SHOWN["take_out"]
    with pytest.raises(ConflictError) as refused, books.session() as db:
        ctx = books.context(db)
        book_again.turn(ctx, line)
        with (
            asking(shown.seal),
            calculated(ctx, "book_again", line, {}, works_out),
        ):
            do(ctx, line, {})
    assert refused.value.code == "not_shown"
    _stand(books, "107.50", "7.50")


def test_a_reversal_says_the_persons_reason(cast, monkeypatch) -> None:
    """D-2297: the sender tells 107.50 and a person says it does not count: the
    entry says why, not that the sender does not say it any more."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("a", 1, "100.00", "", vat="7.50")
    books.restored()
    books.told("a", 1, "100.00", "after", vat="7.50")
    books.told("b", 2, "100.00", "after", vat="7.50")  # not compared yet
    line = books.line("b")
    _done(books, "book_again", line)
    _stand(books, "215.00", "15.00")
    _say(books, line, "no")
    _done(books, "take_out", books.line("b"))
    _stand(books, "107.50", "7.50")
    with books.session() as db:
        said = db.scalars(
            select(JournalEntry.description).where(
                JournalEntry.tenant_id == books.cast.organisation,
                JournalEntry.reverses_journal_id.is_not(None),
            )
        ).one()
    assert "compared" in said and "does not say" not in said


# -- the cases that were missing (A11) ----------------------------------------


def _reads(books: _Books, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one connection there is has read the lists to their end."""
    for name in ("connections_of", "connections_of_application", "read_connections"):
        monkeypatch.setattr(totals_restore, name, lambda *a, **k: {books.connection})


def _the_job_that_books_again(books: _Books) -> None:
    tenant = SimpleNamespace(tenant_id=books.cast.organisation)
    with job_run("accounting:book_again"), books.session() as db:
        book_again.book_again_job(db, tenant, tenant)


def test_a_closed_month_shows_only_the_difference_as_late(cast, monkeypatch) -> None:
    """Change 9: 107.50 stays in the closed month, and 21.50 of it comes later:
    never 129, which the take-out by its own day would hide."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    _month_told(books, 1)
    books.month("close")
    books.restored()
    books.told("new", 1, "120.00", "after", vat="9.00")
    _done(books, "book_again", books.line("new"))
    with books.session() as db:
        found = ledger.own_ledger().balance(
            db,
            tenant_id=books.cast.organisation,
            ref=books.held.ids["account:receivable"],
            currency="NGN",
            as_of=datetime.now(UTC).date().replace(day=1) - timedelta(days=1),
        )
    assert (found.held, found.later) == (Decimal("107.50"), Decimal("21.50"))
    _stand(books, "129.00", "9.00")


def test_a_filed_month_stays_and_the_difference_is_in_the_next_return(
    cast, monkeypatch
) -> None:
    """7.50 was filed. The press leaves that return as it is; 1.50 comes in the
    next one."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    this_month = datetime.now(UTC).date().replace(day=1)
    ends = (books.day, _NextMonth.today() - timedelta(days=1))
    with cast.staff("setup", SETUP) as ctx:
        for spec in (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "false", tenant_id=ctx.tenant_id
            )
        layout = _definition(ctx, books.held)
        filed, following = (
            service.create_filing_obligation(
                ctx.db,
                tenant_id=ctx.tenant_id,
                definition_id=layout,
                obligation_ref=f"P{at}-{books.held.run[:8]}",
                period_start=start,
                period_end=end,
                due_on=end + timedelta(days=21),
                taxpayer_ref="made-up",
            ).id
            for at, (start, end) in enumerate(
                (
                    (ends[0].replace(day=1), this_month - timedelta(days=1)),
                    (this_month, ends[1]),
                )
            )
        )

    def make(period: UUID) -> None:
        with (
            cast.staff("tax officer", TAX_OFFICER) as ctx,
            planted(returns, "date", _NextMonth),
        ):
            key = f"{books.held.run}:make:{period}"
            carry_out(ctx, TaxFilingObligation, "make_return", period, key=key)

    def returned(period: UUID) -> TaxReturn:
        with books.session() as db:
            found = db.scalars(
                select(TaxReturn).where(TaxReturn.obligation_id == period)
            ).one()
            db.expunge(found)
            return found

    make(filed)
    books.closing_figure(this_month - timedelta(days=1), 1)
    for action, values in (("prepare", {}), ("file", {"filing_reference": "F-1"})):
        with cast.staff("tax officer", TAX_OFFICER) as ctx:
            carry_out(
                ctx,
                TaxReturn,
                action,
                returned(filed).id,
                key=f"{books.held.run}:{action}",
                values=values,
            )
    assert returned(filed).payable_amount == Decimal("7.50")

    books.restored()
    _reads(books, monkeypatch)
    books.told("new", 1, "120.00", "after", vat="9.00")
    _done(books, "book_again", books.line("new"))
    _stand(books, "129.00", "9.00")
    make(following)
    before = returned(filed)
    assert (str(before.status), before.payable_amount) == ("filed", Decimal("7.50"))
    assert returned(following).payable_amount == Decimal("1.50")


def test_a_credit_goes_out_and_in_by_the_buttons(cast, monkeypatch) -> None:
    """A sale of 107.50 and, another day, its credit of 107.50. Without the
    credit 107.50 is owed again, with its VAT; told again and pressed: nothing."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("sale", 1, "100.00", "", vat="7.50")
    sold, credited = books.day, books.day.replace(day=10)
    books.day = credited
    figure = ["NGN", credited.isoformat(), "std", "standard_rated", "0.075"]
    credit = {
        "lines": [
            ["role:receivable", "0", "107.50", [], []],
            ["role:revenue", "100.00", "0", [], [["revenue_class", "services"]]],
            ["role:output_tax_settled", "7.50", "0", [], books.taxed()],
        ],
        "tax": [[*figure, "output", True, "100.00", "7.50", "0"]],
    }
    books.told("credit", 2, "107.50", "", **credit)
    _stand(books, "0", "0")
    books.restored()
    books.day = sold
    books.told("sale", 1, "100.00", "after", vat="7.50")
    _all_read(monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("credit"))
    _stand(books, "107.50", "7.50")
    books.day = credited
    books.told("credit", 2, "107.50", "after", **credit)
    _stand(books, "107.50", "7.50")
    _done(books, "book_again", books.line("credit"))
    _stand(books, "0", "0")
    assert not books.lines()


def test_a_changed_rule_and_then_the_job_books_nothing_in_doubt(
    cast, monkeypatch
) -> None:
    """The account for the VAT is missing, so nothing can come in. Once it is
    said, the job that books again still leaves both to a person."""
    books = _Books(cast, monkeypatch)
    books.told("old", 1, "107.50", "")
    books.restored()
    key = f"walk:{books.held.run}:vat"
    with cast.acting(*HEAD) as ctx:
        _tax(ctx, books.held, key, since=books.day.replace(day=1).isoformat())
    books.told("new", 1, "120.00", "after", vat="9.00")
    with pytest.raises(ConflictError, match="can't be booked"):
        _press(books, "book_again", books.line("new"), "")
    with cast.acting(*HEAD) as ctx:
        book_sale_vat(ctx, books.held, "std", key)
    monkeypatch.setattr(posting_jobs, "_outcome", lambda run, said, counted: counted)
    _the_job_that_books_again(books)
    books.place_vat()
    assert books.receivable() == Decimal("107.50") and books.journals() == 1
    assert books.register() == (Decimal(0), []) and len(books.lines()) == 2
    _done(books, "book_again", books.line("new"))
    _stand(books, "129.00", "9.00")
    _the_job_that_books_again(books)
    _stand(books, "129.00", "9.00")


def test_without_a_tax_register_the_ledger_is_put_right_and_the_vat_noted(
    cast, monkeypatch
) -> None:
    for where in (total_vat, totals_restore):
        monkeypatch.setattr(where, "tax_register", lambda: None)
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    books.restored()
    books.told("new", 1, "120.00", "after", vat="9.00")
    _done(books, "book_again", books.line("new"))
    assert books.receivable() == Decimal("129.00")
    assert books.vat_account() == Decimal("-9.00") and books.register()[1] == []
    (new,) = books._receipts("new")
    assert not new.vat_placed and "there is no tax register here" in new.vat_note
    assert not books.lines()


def _month_button(books: _Books, key: str) -> str:
    """The month's "Book what waits", as its page runs it: the turn first."""
    with books.session() as db:
        ctx = books.context(db)
        month = db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= books.day,
                FiscalPeriod.end_date >= books.day,
            )
        ).one()
        book_again.turn(ctx, str(month))
        book_again.book_month_again(replace(ctx, key=key), str(month), {})
    return "done"


def test_two_people_on_the_month_button_book_what_waits_once(cast, monkeypatch) -> None:
    """A7: beside a press on a restored total. Everybody gets an answer, 100 that
    waited for its account is booked once, and 107.50 becomes 129 once."""
    books = _Books(cast, monkeypatch)
    _changed(books)
    books.day = books.day.replace(day=20)
    waits = [
        ["role:receivable", "100.00", "0", [], []],
        ["role:to_be_paid_back", "0", "100.00", [], []],
    ]
    monkeypatch.setattr(totals_restore, "recovering", lambda *a: False)
    books.told("waits", 2, "100.00", "after", lines=waits, tax=[])
    assert books.receivable() == Decimal("107.50")
    with cast.acting(*HEAD) as ctx:
        book_pay_back(ctx, books.held, f"walk:{books.held.run}:back")
    line = books.line("new")
    seal = _shown(books, "book_again", line).seal
    answers = _at_once(
        lambda: _month_button(books, "one"),
        lambda: _month_button(books, "two"),
        lambda: _press(books, "book_again", line, seal),
    )
    assert answers.count("done") == 2, answers
    other = next(one for one in answers if one != "done")
    assert isinstance(other, ConflictError), answers  # nothing waits any more
    assert books.receivable() == Decimal("229.00")
    assert books.register()[0] == Decimal("9.00")
    assert not books.lines() and books.journals() == 3


# -- the close of a month, once what came after a restore is in it (the join) -----


def _refused_close(books: _Books) -> list[str]:
    """What stops the close of the month, which is refused."""
    with pytest.raises(ConflictError, match="Still open"):
        books.month("close")
    return books.close_says()


def test_107_50_becomes_129_over_a_month_end(cast, monkeypatch) -> None:
    """Neither the sale that does not count nor the one that is not booked goes into
    a closed month unsaid: both are number 1 and both are named. After one press the
    month closes with 129 and 9."""
    books = _Books(cast, monkeypatch)
    _reads(books, monkeypatch)
    _changed(books)
    _month_told(books, 1, "after")
    said = " | ".join(_refused_close(books))
    assert "(107.50) is in the books and does not count" in said
    assert "(129.00) counts and is not in the books" in said
    assert "open after a restore" in _filing(books)
    _done(books, "book_again", books.line("new"))
    _stand(books, "129.00", "9.00")
    assert books.close_says() == [] and _filing(books) == ""
    books.month("close")


def test_told_again_after_it_was_taken_out_stops_the_close(cast, monkeypatch) -> None:
    """D-2317: 107.50 is taken out while it was gone and holds nothing. Told again it
    counts, so the month waits for the press."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 1, "100.00", "", vat="7.50")
    _month_told(books, 1)
    books.restored()
    _reads(books, monkeypatch)
    _month_told(books, 1, "after")
    _judge(books)
    _done(books, "take_out", books.line("old"))
    _stand(books, "0", "0")
    assert books.close_says() == [] and _filing(books) == ""
    books.told("old", 1, "100.00", "after", vat="7.50")
    (*_, said) = (one for one in _refused_close(books) if "#1 of" in one)
    assert "(107.50) counts and is not in the books" in said
    _done(books, "book_again", books.line("old"))
    _stand(books, "107.50", "7.50")
    assert books.close_says() == []
    books.month("close")


def test_gone_and_never_booked_holds_no_close(cast, monkeypatch) -> None:
    books = _Books(cast, monkeypatch)
    lines = [
        ["role:receivable", "100.00", "0", [], []],
        ["role:to_be_paid_back", "0", "100.00", [], []],  # no account is said
    ]
    books.told("old", 1, "100.00", "", lines=lines)
    _month_told(books, 1)
    assert any("#1 is not booked" in one for one in books.close_says())
    books.restored()
    _reads(books, monkeypatch)
    _month_told(books, 1, "after")
    _judge(books)
    assert books.journals() == 0 and books.close_says() == []
    books.month("close")


@pytest.mark.parametrize("with_register", [True, False])
def test_not_read_since_a_restore_stops_the_close(
    cast, monkeypatch, with_register
) -> None:
    """D-2361: also in books without a tax register, where no return asks it. Said
    once, by the daily totals."""
    books = _Books(cast, monkeypatch)
    if not with_register:
        monkeypatch.setattr(month_end, "active_contributions", _without_register)
        for where in (total_vat, totals_restore):
            monkeypatch.setattr(where, "tax_register", lambda: None)
    books.told("old", 1, "100.00", "")
    _month_told(books, 1)
    books.restored()
    books.told("old", 1, "100.00", "after")  # it still has it; nothing else is read
    (said,) = (one for one in _refused_close(books) if "restored from a backup" in one)
    assert said.startswith("Daily totals that differ or are missing")
    _reads(books, monkeypatch)
    _month_told(books, 1, "after")
    assert books.close_says() == []
    books.month("close")


_POINTS = month_end.active_contributions


def _without_register(point: str) -> object:
    return () if point == total_vat.VAT_REGISTER_POINT else _POINTS(point)


def test_a_new_57_lost_behind_an_old_57_stops_both(cast, monkeypatch) -> None:
    """D-2361: 107.50 was number 57 and is taken out. The restored sender counts again
    and names a new number 57 of 129, which never came: the old receipt has its number
    and hides no hole."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("old", 57, "100.00", "", vat="7.50")
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    never = "#57 is named by its control figure and was never received"
    named = {
        "number": 57,
        "owner": "billing",
        "day": books.day.isoformat(),
        "currency": "NGN",
        "lines": [["role:receivable", "129.00", "0", [], []]],
    }
    books.closing_figure(last, 57, totals=(named,))
    books.restored()
    _reads(books, monkeypatch)
    # the figure of before the restore names the old one, and that came
    assert not any(never in one for one in books.close_says())
    _judge(books)
    _done(books, "take_out", books.line("old"))
    books.closing_figure(last, 57, mark="after", totals=(named,))
    assert any(never in one for one in _refused_close(books))
    assert never in _filing(books)
    books.told("new", 57, "120.00", "after", vat="9.00")
    assert not any(never in one for one in books.close_says())


def test_a_day_told_apart_closes_with_a_reason_only(cast, monkeypatch) -> None:
    """D-2407: 322.50 with VAT of 22.50, of which the sender's figures say 17.50. The
    return is filed; the month names the day and asks why."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    figure = ["NGN", books.day.isoformat(), "std", "standard_rated", "0.075"]
    tax = [[*figure, "output", False, "233.33", "17.50", "0"]]
    books.told("a", 1, "300.00", "", vat="22.50", tax=tax)
    _month_told(books, 1)
    assert books.vat_account() == Decimal("-22.50")
    assert books.register()[0] == Decimal("17.50")
    assert _filing(books) == ""
    (said,) = _refused_close(books)
    assert said.startswith("VAT register that differs from the ledger")
    assert "VAT 22.50 in the ledger, 17.50 in the VAT register" in said
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            MONTH_VAT_CONTROL.domain,
            MONTH_VAT_CONTROL.key,
            "reason",
            tenant_id=ctx.tenant_id,
        )
    books.month("close", values={"open_reason": "Told so by the sender"})


def test_vat_booked_on_another_account_stops_the_close(cast, monkeypatch) -> None:
    """D-2478: 107.50 with VAT of 7.50 is told, registered and booked, balanced, but
    its VAT went to an account that is not VAT's. The month doesn't close, though the
    message says the same as the register; a day booked right says nothing."""
    books = _Books(cast, monkeypatch)
    key = f"walk:{books.held.run}:vat"
    with cast.acting(*HEAD) as ctx:
        _tax(ctx, books.held, key, since=books.day.replace(day=1).isoformat())
        role = ("output_tax_settled", "tax_code_id", "std")
        use_for(ctx, books.held, f"{key}:wrong", "own:wrong", *role)
    books.told("a", 1, "100.00", "", vat="7.50")
    with cast.acting(*HEAD) as ctx:
        book_sale_vat(ctx, books.held, "std", key)
    books.told("b", 2, "200.00", "", vat="15.00")
    _month_told(books, 2)
    assert books._balance("own:wrong") == Decimal("-7.50")
    assert books.vat_account() == Decimal("-15.00")
    assert books.register()[0] == Decimal("22.50")
    (said,) = _refused_close(books)
    assert said.startswith("VAT register that differs from the ledger")
    assert "VAT 15.00 in the ledger, 22.50 in the VAT register" in said
    assert "an account that is not set for VAT now" in said

    # what stands on the wrong account is moved by a journal: the row asks the entry
    # of each total, so it stays, and the month closes with a reason
    with cast.staff("setup", SETUP) as ctx:
        for setting, value in (
            (HAND_ON_MODULE_ACCOUNTS, "true"),
            (MONTH_VAT_CONTROL, "reason"),
        ):
            upsert_by_key(
                ctx.db, setting.domain, setting.key, value, tenant_id=ctx.tenant_id
            )
    booked(
        cast,
        books.held,
        f"{key}:moved",
        "moved",
        books.day,
        (("own:wrong", "own:vat_due", "7.50"),),
        reference="VAT booked on the wrong account",
    )
    assert books._balance("own:wrong") == 0
    assert books.vat_account() == Decimal("-22.50")
    (said,) = books.close_says()
    assert "an account that is not set for VAT now" in said
    with pytest.raises(ConflictError):
        books.month("close")
    books.month("close", values={"open_reason": "Moved by a journal"})


def _vat_goes_to(books: _Books, name: str) -> None:
    """The head of finance says which account the VAT of a sale is owed in."""
    with books.cast.acting(*HEAD) as ctx:
        role = ("output_tax_settled", "tax_code_id", "std")
        use_for(ctx, books.held, f"k:{uuid4()}", f"own:{name}", *role)


def test_taken_out_and_in_again_books_on_the_account_set_now(cast, monkeypatch) -> None:
    """D-2478, the second booking: 107.50 is booked with its VAT on "wrong", taken out,
    and booked again as book:2 after the account was changed. The close asks that
    entry, not the first one."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    _vat_goes_to(books, "wrong")
    books.told("old", 1, "100.00", "", vat="7.50")
    assert books._balance("own:wrong") == Decimal("-7.50")
    books.restored()
    _reads(books, monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("old"))
    assert books._balance("own:wrong") == 0
    assert books.receivable() == 0 and books.register()[0] == 0

    _vat_goes_to(books, "vat_due")
    books.told("old", 1, "100.00", "after", vat="7.50")
    _done(books, "book_again", books.line("old"))
    assert books.receipt("old")[1] == 2
    _stand(books, "107.50", "7.50")
    assert books._balance("own:wrong") == 0
    _month_told(books, 1, "after")
    assert books.close_says() == []

    _vat_goes_to(books, "wrong")  # changed once more: the day is named, as it stands
    (said,) = _refused_close(books)
    assert "VAT 0.00 in the ledger, 7.50 in the VAT register" in said
    assert "an account that is not set for VAT now" in said
    _vat_goes_to(books, "vat_due")
    assert books.close_says() == []
    books.month("close")


def test_book_again_after_the_vat_account_was_changed(cast, monkeypatch) -> None:
    """D-2478, a first booking that was refused: no account is set for the VAT, one is
    set and changed before anybody presses. The entry goes to the one that is set at
    the press; the register got the VAT when the total came, once."""
    books = _Books(cast, monkeypatch)
    key = f"walk:{books.held.run}:vat"
    with cast.acting(*HEAD) as ctx:
        _tax(ctx, books.held, key, since=books.day.replace(day=1).isoformat())
    books.told("a", 1, "100.00", "", vat="7.50")
    assert books.receivable() == 0 and books.register()[0] == Decimal("7.50")
    _vat_goes_to(books, "wrong")
    _vat_goes_to(books, "vat_due")
    ((_, line),) = books.lines().items()
    with cast.staff("poster", JOURNAL_POSTER) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", UUID(line), key=f"k:{uuid4()}")
    books.place_vat()
    _stand(books, "107.50", "7.50")
    assert books._balance("own:wrong") == 0 and books.journals() == 1
    assert len(books.register()[1]) == 1
    _month_told(books, 1)
    assert books.close_says() == []
    books.month("close")


def test_a_restored_sender_that_is_retired_frees_what_begins_after(
    cast, monkeypatch
) -> None:
    """D-2362: restored once, read, and retired for good on the last day of the month
    of its last figure. That month still asks; the one after does not. Switched off
    only, or retired on a day nobody knows, it is never free."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("a", 1, "100.00", "", vat="7.50")
    books.restored()
    _reads(books, monkeypatch)
    books.told("a", 1, "100.00", "after", vat="7.50")
    _month_told(books, 1, "after")
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    after = last + timedelta(days=1)
    assert _filing(books) == ""

    def unread(first: date) -> str:
        with books.session() as db:
            until = first + timedelta(days=27)
            return total_vat._unread(db, cast.organisation, first, until)

    monkeypatch.setattr(totals_restore, "connections_of", lambda *a: set())
    for gone, free in (((), False), ((None,), False), ((last,), True)):
        monkeypatch.setattr(total_vat, "ENDED", [lambda *a, gone=gone: gone])
        assert "no connection reads" in unread(last.replace(day=1))
        assert (unread(after) == "") is free
    assert "no connection reads" in _filing(books)
    with books.session() as db:
        until = after + timedelta(days=27)
        assert total_vat._filing_stops(db, cast.organisation, after, until) == ""
        control = month_end._DailyTotals()
        assert control.words(db, cast.organisation, after, until) == []


_NOT_SAID = "has not said since, by a control figure, up to which day it is complete"


def test_an_old_figure_does_not_say_a_restored_sender_is_complete(
    cast, monkeypatch
) -> None:
    """D-2423: 215 with 15 of VAT was lost and is taken out: nothing stands. The old
    figure up to the end of the month would close it, and the sale typed again would
    come a day late."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("lost", 59, "200.00", "", vat="15.00")
    _month_told(books, 59)
    _stand(books, "215.00", "15.00")
    books.restored()
    _reads(books, monkeypatch)
    _judge(books)
    _done(books, "take_out", books.line("lost"))
    _stand(books, "0", "0")
    (said,) = _refused_close(books)
    assert said.startswith("Daily totals that differ or are missing")
    assert _NOT_SAID in said and _NOT_SAID in _filing(books)
    _month_told(books, 58, "after")
    assert books.close_says() == [] and _filing(books) == ""
    books.month("close")


def test_a_retired_sender_is_not_asked_for_a_new_figure(cast, monkeypatch) -> None:
    """D-2423: 215 with 15 stands and was told again; the last figure is of before the
    restore. While a connection reads it the month asks for a new one. Retired on the
    last day of that month, it leaves the month after free."""
    books = _Books(cast, monkeypatch)
    books.with_vat()
    books.told("a", 1, "200.00", "", vat="15.00")
    _month_told(books, 1)
    books.restored()
    _reads(books, monkeypatch)
    books.told("a", 1, "200.00", "after", vat="15.00")
    _stand(books, "215.00", "15.00")
    assert _NOT_SAID in _filing(books)
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    after, until = last + timedelta(days=1), last + timedelta(days=28)
    monkeypatch.setattr(totals_restore, "connections_of", lambda *a: set())
    monkeypatch.setattr(total_vat, "ENDED", [lambda *a: (last,)])
    assert "no connection reads" in _filing(books)
    with books.session() as db:
        assert total_vat._filing_stops(db, cast.organisation, after, until) == ""
        control = month_end._DailyTotals()
        assert control.words(db, cast.organisation, after, until) == []
