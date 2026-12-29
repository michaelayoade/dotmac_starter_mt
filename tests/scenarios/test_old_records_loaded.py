"""Old journals and orders come in by a file, and a load is taken back while
nothing has touched it. A payments file starts what follows a payment.

Loading journals and orders is the super administrator's: no role of the pack
holds their import right. Payments are loaded by the receivables clerk. Where
somebody else must approve voiding, the accountant asks and the head of finance
voids.

Each press is the import pages' own handler or a record's button; no page is
driven over HTTP. Stood in: the job runner (the queued work is carried out here
by its own handler) and the place the application keeps files (a folder of the
test). Written new, not run.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_accounting.models import JournalEntry, PeriodEvent
from dotmac_accounting.posting_settings import VOID_SECOND_PERSON
from dotmac_accounting.service import JOURNAL_VOID_EVENT
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_customers.models import CustomerAccount
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode, PromotionRefused
from dotmac_imports.kinds import get_kind
from dotmac_imports.models import ImportRun
from dotmac_imports.undo import UndoRefused
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.person_now import person_now
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, refused_saying, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.models import PurchaseOrder, PurchaseOrderLine
from sqlalchemy import select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.supplying import new_supplier

BOSS = ("first administrator", "staff")
CLERK = ("money clerk", "receivables_clerk")
_UNBALANCED = "Debits and credits don't agree"
_NOT_A_DRAFT = "It is no longer a draft."
_TICK_THE_REST = "Some can't be taken back. Tick that the rest may be taken back."


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[None]:
    kept = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: kept):
        yield


class Loading:
    """The import pages as one person presses them, and their worker."""

    def __init__(self, cast: Cast, who: tuple[str, str]) -> None:
        self.cast = cast
        self.who = who
        self.me = cast.hired(*who)

    def at(self, ctx):  # type: ignore[no-untyped-def]
        people = partial(person_now, audience=STAFF)
        return pages.Person(
            ctx.db,
            host.the_host(),
            ImportCaller(ctx.tenant_id, self.me, people),
            "Made-up loader",
        )

    def ask(self, page, *given, **more):  # type: ignore[no-untyped-def]
        """One handler of the pages, as this person."""
        with self.cast.acting(*self.who) as ctx:
            return page(self.at(ctx), *given, **more)

    def worker(self, run_id: UUID) -> None:
        organisation = self.cast.organisation
        sessions = SimpleNamespace(
            transaction=lambda: tenant_session(self.cast.engine, organisation)
        )
        with job_run("imports.advance"):
            tasks.advance(
                sessions,
                tasks.RunArgs(run_id=run_id),
                SimpleNamespace(tenant_id=organisation),
            )

    def tried(self, code: str, rows: Sequence[dict[str, str]], **choices: str) -> UUID:
        """A file with the form's own headings is sent and checked."""
        fields = {f.name: f.heading for f in get_kind(code).fields.fields}
        out = io.StringIO()
        written = csv.writer(out, lineterminator="\n")
        written.writerow(fields[name] for name in rows[0])
        written.writerows(row.values() for row in rows)
        begun = self.ask(
            pages.begin,
            kind_code=code,
            upload=pages.Upload("made-up.csv", out.getvalue().encode()),
            mode=ImportMode.ALL_OR_NOTHING.value,
            sheet="",
            heading_row=1,
            formats=Formats("iso", "point"),
            choices=choices,
        )
        assert not begun.match, "the form's own words were not matched"
        self.worker(begun.run_id)
        return begun.run_id

    def load(self, checked: UUID, left_out: int = 0) -> UUID:
        """ "Import", with "Leave these N out" ticked where it is said."""
        applied = self.ask(pages.import_checked, checked, "", left_out)
        self.worker(applied)
        return applied

    def take_back(self, run_id: UUID, takes: int, rest: bool = False) -> str:
        """ "Undo" with a typed reason; what the run's page then says."""
        self.ask(pages.undo_run, run_id, takes, "Loaded by mistake", rest)
        self.worker(run_id)
        undone, words = self.ask(pages.undo_state, run_id)
        assert undone, "nothing was taken back"
        return str(words)

    def figures(self, run_id: UUID) -> tuple[int, int, int]:
        """Rows the run's page says are good, refused and skipped."""
        with self.cast.acting(*self.who) as ctx:
            run = ctx.db.get(ImportRun, run_id, populate_existing=True)
            return run.ok_rows, run.failed_rows, run.skipped_rows


def _journal(old: str, expense: str, owed: str, debit: str, credit: str) -> list:
    """The two rows of one old journal."""
    head = {
        "old_number": old,
        "posting_date": datetime.now(UTC).date().isoformat(),
        "description": f"Old journal {old}",
        "currency_code": "NGN",
    }
    return [
        {
            **head,
            "journal_line__account_id": account,
            "journal_line__debit": dr,
            "journal_line__credit": cr,
        }
        for account, dr, cr in ((expense, debit, ""), (owed, "", credit))
    ]


def _books(cast: Cast, held: Held, key: str) -> tuple[str, str]:
    """The books and two accounts, named in a file by their codes."""
    open_books_hired(cast, held, f"{key}:books")
    codes = f"71{held.run[:4]}", f"72{held.run[:4]}"
    with cast.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "expense", "cost", codes[0])
        open_account(ctx, held, "accrued", "owed", codes[1])
    return codes


def _standing(cast: Cast, held: Held, olds: Sequence[str]) -> dict[str, str]:
    """By old number, the status of each journal that is not void; its id is
    kept for its own page's buttons."""
    with cast.acting(*ACCOUNTANT) as ctx:
        rows = ctx.db.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.old_number.in_(olds),
                JournalEntry.status != "VOID",
            )
            .execution_options(populate_existing=True)
        ).all()
        held.ids.update({row.old_number: str(row.id) for row in rows})
        return {row.old_number: str(row.status.value) for row in rows}


@pytest.mark.journey("E81")
def test_old_journals_are_loaded_and_taken_back(cast: Cast, folder: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    expense, owed = _books(cast, held, key)
    boss = Loading(cast, BOSS)
    code = kind("journal").code
    olds = tuple(f"J{n}-{held.run[:6]}" for n in (1, 2, 3, 4))
    one, two, three, four = olds
    first = _journal(one, expense, owed, "40.00", "40.00")
    wrong = _journal(two, expense, owed, "60.00", "50.00")
    right = _journal(two, expense, owed, "60.00", "60.00")

    # one refused row stops the whole
    bad = boss.tried(code, [*first, *wrong])
    assert boss.figures(bad)[:2] == (2, 2), boss.figures(bad)
    with pytest.raises(PromotionRefused, match="failed row"):
        boss.ask(pages.import_checked, bad)
    assert _standing(cast, held, olds) == {}, "a refused file saved something"

    # "Leave these 1 out": the refused one stays out, by name, and comes back
    assert boss.ask(pages.may_leave_out, bad) == 1
    assert boss.ask(pages.left_out, bad) == [{"name": two, "why": _UNBALANCED}]
    taken = boss.ask(pages.rejected_rows, bad).body.decode("utf-8-sig")
    assert two in taken and _UNBALANCED in taken and one not in taken, taken
    boss.load(bad, 1)
    assert _standing(cast, held, olds) == {one: "DRAFT"}

    # corrected: the one that is there is passed over
    again = boss.tried(code, [*first, *right])
    assert boss.figures(again) == (2, 0, 2), boss.figures(again)
    second = boss.load(again)
    assert _standing(cast, held, olds) == {one: "DRAFT", two: "DRAFT"}
    # the same file twice makes nothing twice
    twice = boss.tried(code, [*first, *right])
    assert boss.figures(twice) == (0, 0, 4), boss.figures(twice)

    # taken back while nothing has touched it, and then it may come again
    seen = boss.ask(pages.undo_preview, second)
    assert seen.takes == 1 and not seen.refused, seen.records
    assert boss.take_back(second, 1) == "1 taken back, 0 left in place"
    assert _standing(cast, held, olds) == {one: "DRAFT"}
    boss.load(boss.tried(code, [*first, *right]))
    assert _standing(cast, held, olds) == {one: "DRAFT", two: "DRAFT"}

    # once something has touched one, it stays and the page says why
    mixed = boss.load(
        boss.tried(
            code,
            [
                *_journal(three, expense, owed, "10.00", "10.00"),
                *_journal(four, expense, owed, "20.00", "20.00"),
            ],
        )
    )
    _standing(cast, held, olds)
    with cast.acting(*ACCOUNTANT) as ctx:
        act(ctx, held, f"{key}:send", three, "journal", "send_in")
    seen = boss.ask(pages.undo_preview, mixed)
    assert seen.takes == 1, seen.records
    assert [record.why for record in seen.refused] == [_NOT_A_DRAFT]
    with pytest.raises(UndoRefused) as said:
        boss.ask(pages.undo_run, mixed, 1, "Loaded by mistake")
    assert str(said.value) == _TICK_THE_REST
    assert boss.take_back(mixed, 1, rest=True) == "1 taken back, 1 left in place"
    left = _standing(cast, held, olds)
    assert left[three] == "SUBMITTED" and four not in left, left


@pytest.mark.journey("E81", also=True)
def test_a_journal_made_here_is_not_booked_again_from_a_file(
    cast: Cast, folder: None
) -> None:
    """A file knows a journal by its old number alone: the one booked here under
    that number is passed over, and only what is new is taken."""
    held = Held()
    key = f"walk:{held.run}"
    expense, owed = _books(cast, held, key)
    here, new = f"H1-{held.run[:6]}", f"H2-{held.run[:6]}"
    booked(
        cast,
        held,
        f"{key}:here",
        "made here",
        datetime.now(UTC).date(),
        ((held.ids["own:expense"], held.ids["own:accrued"], "40.00"),),
        old_number=here,
    )
    assert _standing(cast, held, (here, new)) == {here: "POSTED"}
    with cast.acting(*ACCOUNTANT) as ctx:
        before = balance(ctx, held.ids["own:expense"])
    assert before == Decimal("40.00")

    boss = Loading(cast, BOSS)
    checked = boss.tried(
        kind("journal").code,
        [
            *_journal(here, expense, owed, "40.00", "40.00"),
            *_journal(new, expense, owed, "60.00", "60.00"),
        ],
    )
    assert boss.figures(checked) == (2, 0, 2), boss.figures(checked)
    boss.load(checked)
    assert _standing(cast, held, (here, new)) == {here: "POSTED", new: "DRAFT"}
    with cast.acting(*ACCOUNTANT) as ctx:
        ids = ctx.db.scalars(
            select(JournalEntry.id).where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.old_number == here,
            )
        ).all()
        assert [str(one) for one in ids] == [held.ids[here]], "made a second time"
        assert balance(ctx, held.ids["own:expense"]) == before + Decimal("60.00")


@pytest.mark.journey("E81")
def test_a_journal_of_a_file_is_exact_in_its_currency(cast: Cast, folder: None) -> None:
    """D-2493: ten thousandths were kept as they came. A foreign journal keeps
    kobo for the company, worked out from the one rate."""
    held = Held()
    expense, owed = _books(cast, held, f"walk:{held.run}")
    boss = Loading(cast, BOSS)
    code = kind("journal").code
    olds = tuple(f"X{n}-{held.run[:6]}" for n in (1, 2, 3))
    odd, yen, dollars = olds
    abroad = {"given_rate": "1500.555", "rate_reason": "The old books' rate"}
    own = {"given_rate": "", "rate_reason": ""}
    rows = [{**r, **own} for r in _journal(odd, expense, owed, "10.0004", "10.0004")]
    rows += [
        {**r, **abroad, "currency_code": "JPY"}
        for r in _journal(yen, expense, owed, "10.50", "10.50")
    ]
    rows += [
        {**r, **abroad, "currency_code": "USD"}
        for r in _journal(dollars, expense, owed, "0.33", "0.33")
    ]

    checked = boss.tried(code, rows)
    assert boss.figures(checked) == (2, 4, 0), boss.figures(checked)
    assert _refused(boss, checked) == [
        "not an exact NGN amount (2 decimal places)",
        "not an exact JPY amount (0 decimal places)",
    ]
    boss.load(checked, 2)
    assert _standing(cast, held, olds) == {dollars: "DRAFT"}
    with cast.acting(*ACCOUNTANT) as ctx:
        kept = ctx.db.get_one(JournalEntry, UUID(held.ids[dollars]))
        # 0.33 at 1500.555 is 495.18315
        assert kept.total_debit_functional == Decimal("495.18")
        assert kept.total_credit_functional == Decimal("495.18")


def _refused(boss: Loading, run_id: UUID) -> list[str]:
    return [str(one["why"]) for one in boss.ask(pages.left_out, run_id)]


@pytest.mark.journey("E81")
def test_a_journal_that_stands_here_is_not_loaded_a_second_time(
    cast: Cast, folder: None
) -> None:
    """D-2475: what somebody typed before the file came is held, and a person
    says which one is another entry."""
    held = Held()
    key = f"walk:{held.run}"
    expense, owed = _books(cast, held, key)
    today = datetime.now(UTC).date()
    cost, due = held.ids["own:expense"], held.ids["own:accrued"]
    # booked, only sent in, and one whose two halves the file has as one line
    booked(cast, held, f"{key}:typed", "typed", today, ((cost, due, "40.00"),))
    with cast.acting(*ACCOUNTANT) as ctx:
        for name, amounts in (("sent", ["25.00"]), ("halves", ["15.00", "15.00"])):
            lines = [{"account_id": cost, "debit": a, "credit": ""} for a in amounts]
            total = str(sum(Decimal(a) for a in amounts))
            lines.append({"account_id": due, "debit": "", "credit": total})
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "journal",
                given={
                    "posting_date": today.isoformat(),
                    "description": name,
                    "currency_code": "NGN",
                },
                lines={"journal_line": lines},
            )
        act(ctx, held, f"{key}:sent:send", "sent", "journal", "send_in")
        numbers = {
            name: ctx.db.get_one(JournalEntry, UUID(held.ids[name])).number
            for name in ("typed", "sent")
        }

    boss = Loading(cast, BOSS)
    code = kind("journal").code
    olds = tuple(f"S{n}-{held.run[:6]}" for n in (1, 2, 3, 4))
    one, two, three, four = olds
    first = _journal(one, expense, owed, "40.00", "40.00")
    equal = _journal(two, expense, owed, "40.00", "40.00")
    waiting = _journal(three, expense, owed, "25.00", "25.00")
    split = _journal(four, expense, owed, "30.00", "30.00")

    checked = boss.tried(code, [*first[::-1], *equal, *waiting, *split])
    assert boss.figures(checked) == (2, 6, 0), boss.figures(checked)
    why = _refused(boss, checked)
    assert len(why) == 3
    assert sum(f"journal {numbers['typed']}:" in said for said in why) == 2, why
    assert sum(f"journal {numbers['sent']}:" in said for said in why) == 1, why
    with pytest.raises(PromotionRefused, match="failed row"):
        boss.ask(pages.import_checked, checked)
    assert _standing(cast, held, olds) == {}

    # the second week of the same rent: a person says so on the row
    another = [{**row, "another_entry": "The second week"} for row in equal]
    blank = [{**row, "another_entry": ""} for row in (*first, *waiting, *split)]
    again = boss.tried(code, [*another, *blank])
    assert boss.figures(again) == (4, 4, 0), boss.figures(again)
    boss.load(again, 2)
    assert _standing(cast, held, olds) == {two: "DRAFT", four: "DRAFT"}
    with cast.acting(*ACCOUNTANT) as ctx:
        loaded = ctx.db.get_one(JournalEntry, UUID(held.ids[two]))
        assert loaded.another_entry == "The second week"
        assert ctx.db.get_one(JournalEntry, UUID(held.ids[four])).another_entry is None

    # the same file again: what came is known by its old number, not held
    same = boss.tried(code, [*another, *blank])
    assert boss.figures(same) == (0, 4, 4), boss.figures(same)

    # taken back, the typed one holds nothing any more, nor what took it back
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:reverse",
            "typed",
            "journal",
            "reverse",
            values={"why": "Typed twice"},
        )
    free = boss.tried(code, [*first, *equal])
    assert boss.figures(free) == (2, 0, 2), boss.figures(free)


@pytest.mark.journey("E81")
def test_two_equal_journals_of_one_file_are_both_loaded(
    cast: Cast, folder: None
) -> None:
    """Two old numbers: the old books held two."""
    held = Held()
    expense, owed = _books(cast, held, f"walk:{held.run}")
    boss = Loading(cast, BOSS)
    olds = tuple(f"T{n}-{held.run[:6]}" for n in (1, 2))
    rows = [r for old in olds for r in _journal(old, expense, owed, "9.00", "9.00")]
    boss.load(boss.tried(kind("journal").code, rows))
    assert _standing(cast, held, olds) == dict.fromkeys(olds, "DRAFT")


@pytest.mark.journey("E81")
def test_a_loaded_file_is_voided_by_two_people(cast: Cast, folder: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    expense, owed = _books(cast, held, key)
    boss = Loading(cast, BOSS)
    olds = tuple(f"J{n}-{held.run[:6]}" for n in (1, 2))
    one, two = olds
    applied = boss.load(
        boss.tried(
            kind("journal").code,
            [
                *_journal(one, expense, owed, "40.00", "40.00"),
                *_journal(two, expense, owed, "60.00", "60.00"),
            ],
        )
    )
    assert _standing(cast, held, olds) == {one: "DRAFT", two: "DRAFT"}

    # the company's settings page: somebody else must approve voiding
    with cast.acting(*HEAD) as ctx:
        assert ctx.can("accounting.settings.manage")
        upsert_by_key(
            ctx.db,
            VOID_SECOND_PERSON.domain,
            VOID_SECOND_PERSON.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    # taking the load back leaves them, and says where it is asked
    seen = boss.ask(pages.undo_preview, applied)
    assert seen.takes == 0, seen.records
    assert {record.why for record in seen.refused} == {
        "Somebody else must approve voiding a journal: ask to void it on the "
        "list of journals."
    }

    def press(
        who: tuple[str, str],
        name: str,
        action: str,
        times: str,
        why: str = "Loaded by mistake",
    ) -> None:
        values = {"why": why} if action in ("ask_void", "void") else {}
        with cast.acting(*who) as ctx:
            act(
                ctx,
                held,
                f"{key}:{action}:{times}",
                name,
                "journal",
                action,
                values=values,
            )

    def add_line(old: str, times: str) -> None:
        with cast.acting(*ACCOUNTANT) as ctx:
            make(
                ctx,
                held,
                f"{key}:line:{times}",
                f"line:{times}",
                "journal_line",
                given={
                    "journal_id": held.ids[old],
                    "account_id": held.ids["own:expense"],
                    "debit": "1.00",
                    "credit": "0",
                },
            )

    def ticked(who: tuple[str, str], action: str) -> None:
        spec = kind("journal").kind.declared.spec
        rows = [held.ids[one], held.ids[two]]
        seal = f"{held.run}:{action}".encode()
        values = {"why": "Loaded by mistake"}
        with cast.acting(*who) as ctx:
            shown = preview_bulk(ctx, spec, action, rows, key=seal, values=values)
            assert not shown.skipped and not shown.refused, (action, shown)
        with cast.acting(*who) as ctx:
            run_bulk(ctx, spec, shown.token, key=seal)

    with refused_saying("Ask to void it first."):
        press(HEAD, one, "void", "unasked")

    # asked over the ticked rows; while it stands the journal goes no further
    ticked(ACCOUNTANT, "ask_void")
    with refused_saying("keep it or void it first"):
        press(ACCOUNTANT, one, "send_in", "asked")
    with refused_saying("keep it or void it first"):
        press(ACCOUNTANT, one, "post", "asked")
    with refused_saying("keep it or void it first"):
        add_line(one, "asked")
    # "Keep it" takes the asking away, and it can be sent in again
    press(ACCOUNTANT, two, "keep_void", "first")
    add_line(two, "kept")
    with refused_saying("Ask to void it first."):
        press(HEAD, two, "void", "kept")

    # who asked does not void, whatever they may do
    press(BOSS, two, "ask_void", "boss")
    with refused_saying("Somebody else must void it: you asked."):
        press(BOSS, two, "void", "own")

    # another person voids both, each on its own, with a reason of their own
    for old in olds:
        press(HEAD, old, "void", "other", "Checked against the old books")
    assert _standing(cast, held, olds) == {}
    asker, presser = str(cast.hired(*ACCOUNTANT)), str(cast.hired(*HEAD))
    with cast.acting(*HEAD) as ctx:
        for old in olds:
            row = ctx.db.get(JournalEntry, UUID(held.ids[old]), populate_existing=True)
            assert row.status.value == "VOID" and row.void_asked_by, old
        # "one" was asked by the accountant: the event keeps who did what
        said = ctx.db.scalars(
            select(PeriodEvent).where(
                PeriodEvent.tenant_id == ctx.tenant_id,
                PeriodEvent.event_kind == JOURNAL_VOID_EVENT,
            )
        ).all()
        event = next(e for e in said if e.evidence["journal_id"] == held.ids[one])
        assert event.actor_ref == asker
        assert event.approval_reference == f"by:{presser}"
        assert event.evidence["approved_by"] == presser
        assert event.evidence["reason"] == "Loaded by mistake"


def _order(old: str, supplier: str, *lines: tuple[str, str, str]) -> list:
    """The rows of one old order; each line: ordered, received, billed."""
    head = {
        "old_number": old,
        "supplier_party_id": supplier,
        "ordered_on": datetime.now(UTC).date().isoformat(),
        "currency_code": "NGN",
    }
    return [
        {
            **head,
            "purchase_order_line__description": f"Router {n}",
            "purchase_order_line__quantity_ordered": ordered,
            "purchase_order_line__unit": "each",
            "purchase_order_line__unit_price": "50.00",
            "purchase_order_line__received_before": received,
            "purchase_order_line__billed_before": billed,
        }
        for n, (ordered, received, billed) in enumerate(lines, start=1)
    ]


@pytest.mark.journey("E81")
def test_old_orders_are_loaded_and_taken_back(cast: Cast, folder: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    new_supplier(cast, held, f"{key}:supplier")
    name = f"Made-up Supplies {held.run[:8]}"
    boss = Loading(cast, BOSS)
    code = kind("purchase_order").code
    olds = tuple(f"PO{n}-{held.run[:6]}" for n in (1, 2, 3))
    one, half, split = olds

    def orders() -> dict[str, list[str]]:
        """By old number, what each order that stands still orders."""
        with cast.acting(*BOSS) as ctx:
            found = ctx.db.execute(
                select(PurchaseOrder.old_number, PurchaseOrderLine.quantity_ordered)
                .join(PurchaseOrderLine, PurchaseOrderLine.order_id == PurchaseOrder.id)
                .where(
                    PurchaseOrder.tenant_id == ctx.tenant_id,
                    PurchaseOrder.old_number.in_(olds),
                    PurchaseOrder.status != "cancelled",
                )
                .order_by(PurchaseOrderLine.line_number)
            ).all()
        standing: dict[str, list[str]] = {}
        for old, ordered in found:
            standing.setdefault(old, []).append(f"{ordered:.0f}")
        return standing

    # ten ordered, six come and billed: only four are still to come. The other
    # order's two figures differ, so it is refused and stops the whole file
    bad = boss.tried(
        code,
        [
            *_order(one, name, ("10", "6", "6"), ("2", "0", "0")),
            *_order(half, name, ("5", "3", "1")),
        ],
    )
    assert boss.figures(bad)[1] == 1, boss.figures(bad)
    with pytest.raises(PromotionRefused, match="failed row"):
        boss.ask(pages.import_checked, bad)
    assert orders() == {}
    assert boss.ask(pages.may_leave_out, bad) == 1
    applied = boss.load(bad, 1)
    assert orders() == {one: ["4", "2"]}
    taken = boss.ask(pages.rejected_rows, bad).body.decode("utf-8-sig")
    assert half in taken and "Received before and billed before differ" in taken

    # one order whose supplier is misspelt on its second row is not cut in half
    rows = _order(split, name, ("1", "0", "0"), ("2", "0", "0"))
    rows[1]["supplier_party_id"] = f"{name} misspelt"
    halved = boss.tried(code, rows)
    assert boss.ask(pages.may_leave_out, halved) == 0
    assert boss.ask(pages.split_in_file, halved) == (split,)
    with pytest.raises(PromotionRefused, match="failed row"):
        boss.ask(pages.import_checked, halved, "", 1)
    assert orders() == {one: ["4", "2"]}

    # taken back while it is a draft nobody touched
    seen = boss.ask(pages.undo_preview, applied)
    assert seen.takes == 1 and not seen.refused, seen.records
    assert boss.take_back(applied, 1) == "1 taken back, 0 left in place"
    assert orders() == {}


@pytest.mark.journey("E81")
def test_a_payments_file_starts_what_follows_a_payment(
    cast: Cast, folder: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.acting(*CLERK) as ctx:
        account = UUID(held.ids["account_of_customer"])
        number = ctx.db.scalar(
            select(CustomerAccount.account_number)
            .join(BillingAccount, BillingAccount.customer_id == CustomerAccount.id)
            .where(BillingAccount.id == account)
        )
        invoice = ctx.db.scalars(
            select(BillingDocument.document_number).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id == account,
                BillingDocument.document_kind == "invoice",
            )
        ).one()

    def queued() -> dict[UUID, bool]:
        """Each event waiting to be told, and whether a load queued it."""
        with cast.acting(*CLERK) as ctx:
            found = ctx.db.execute(
                select(OutboxEvent.id, OutboxEvent.from_a_file).where(
                    OutboxEvent.tenant_id == ctx.tenant_id
                )
            ).all()
        return dict(found)

    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)
    before = queued()
    clerk = Loading(cast, CLERK)
    paid = {
        "account_number": number,
        "date": datetime.now(UTC).date().isoformat(),
        "amount": TOTAL,
        "reference": f"FILE-{held.run[:10]}",
        "invoice_number": invoice,
    }
    clerk.load(clerk.tried("billing.payments", [paid]))

    # paid in the books, and everything it queued is ordinary work
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0
    new = {event: mark for event, mark in queued().items() if event not in before}
    assert new and not any(new.values()), "daily work was queued as a load's"
    # the same file twice books nothing twice
    twice = clerk.tried("billing.payments", [paid])
    assert clerk.figures(twice)[0] == 0, clerk.figures(twice)
