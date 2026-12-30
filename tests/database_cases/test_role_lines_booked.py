"""D-2173: a line that says how to choose its account is booked. Written, never
run.

Invoice 100,000 with VAT 7,500: booked straight, kept and booked later, paid to
a named bank, credited, taken back; an asset by its category; a payslip by its
codes. Modules: billing, accounting, assets. The entries are written here as
their modules write them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_accounting.kept import entry_of
from dotmac_accounting.models import JournalEntry, JournalLine
from dotmac_kernel import booking
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import Entry, KeptOrder, Line
from dotmac_kernel.lists import ListContext
from sqlalchemy import select

from tests.database_cases.shared import every_right, needs
from tests.scenarios.books import book_sale_vat, open_account, open_books, use_for
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast

NET, VAT = Decimal("100000"), Decimal("7500")
GROSS = NET + VAT


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "accounting", "assets")


def _books(ctx: ListContext) -> Held:
    held = Held()
    open_books(ctx, held, f"case:{held.run}")
    book_sale_vat(ctx, held, "VAT", f"case:{held.run}")
    for name, group in (("bank", "asset"), ("vehicles", "asset")):
        open_account(ctx, held, name, group)
    use_for(
        ctx,
        held,
        f"case:{held.run}:vehicles",
        "own:vehicles",
        "cost",
        "asset_category",
        of="assets",
    )
    open_account(ctx, held, "salaries", "cost", code="6000")
    open_account(ctx, held, "salaries_owed", "owed", code="2300")
    return held


def _sale(day: date) -> Entry:
    said = (("tax_code_id", "VAT"), ("document_issued_on", day.isoformat()))
    revenue = (("revenue_class", "services"),)
    return Entry(
        day,
        "NGN",
        (
            Line(role="receivable", debit=GROSS),
            Line(role="revenue", keys=revenue, credit=NET),
            Line(role="output_tax_settled", keys=said, credit=VAT),
        ),
    )


def _turned(entry: Entry) -> Entry:
    """As a credit note says it."""
    lines = tuple(
        Line(role=x.role, keys=x.keys, debit=x.credit, credit=x.debit)
        for x in entry.lines
    )
    return Entry(entry.day, entry.currency, lines)


@contextmanager
def _posting() -> Iterator[None]:
    """A command's save with the entry's own actions open, as the road has it."""
    entry = [JournalEntry.__table__]
    with booking.command_running(), _steps_by_action(entry, entry):
        yield


def _book(
    ctx: ListContext, owner: str, kind: str, document: UUID, entry: Entry
) -> None:
    with _posting():
        booking.bound_ledger().book(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=owner,
            kind=kind,
            document_id=document,
            entry=entry,
            actor_id=ctx.actor_id,
        )


def _sides(ctx: ListContext, document: UUID) -> list[tuple[Decimal, Decimal]]:
    found = ctx.db.execute(
        select(JournalLine.debit, JournalLine.credit)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_id)
        .where(
            JournalEntry.tenant_id == ctx.tenant_id,
            JournalEntry.source_document_id == str(document),
        )
    ).all()
    return sorted((Decimal(d), Decimal(c)) for d, c in found)


SALE = sorted([(GROSS, Decimal(0)), (Decimal(0), NET), (Decimal(0), VAT)])


def test_an_invoice_is_booked_credited_paid_and_taken_back(cast: Cast) -> None:
    admin = every_right(cast)
    with cast.staff(admin, frozenset()) as ctx:
        held = _books(ctx)
        today = ctx.now.date()
        invoice, note, money = uuid4(), uuid4(), uuid4()
        _book(ctx, "billing", "invoice", invoice, _sale(today))
        _book(ctx, "billing", "credit_note", note, _turned(_sale(today)))
        bank = (("destination", held.ids["own:bank"]),)
        paid = Entry(
            today,
            "NGN",
            (
                Line(role="cash", keys=bank, debit=GROSS),
                Line(role="receivable", credit=GROSS),
            ),
        )
        _book(ctx, "billing", "payment", money, paid)
        assert _sides(ctx, invoice) == SALE
        assert _sides(ctx, note) == sorted((c, d) for d, c in SALE)
        assert _sides(ctx, money) == [(Decimal(0), GROSS), (GROSS, Decimal(0))]
        with _posting():
            taken_back = booking.bound_ledger().reverse(
                ctx.db,
                tenant_id=ctx.tenant_id,
                owner="billing",
                kind="invoice",
                document_id=invoice,
                day=today,
                reason="made up",
                actor_id=ctx.actor_id,
            )
        assert taken_back


def test_an_invoice_kept_is_booked_later(cast: Cast) -> None:
    admin = every_right(cast)
    with cast.staff(admin, frozenset()) as ctx:
        _books(ctx)
        document = uuid4()
        entry = _sale(ctx.now.date())
        order = KeptOrder(
            "billing", uuid4(), "invoice", document, booking._as_said(entry)
        )
        _book(ctx, "billing", "invoice", document, entry_of(order))
        assert _sides(ctx, document) == SALE


def test_an_asset_by_its_category_and_a_payslip_by_its_codes(cast: Cast) -> None:
    admin = every_right(cast)
    with cast.staff(admin, frozenset()) as ctx:
        held = _books(ctx)
        today, asset, slip = ctx.now.date(), uuid4(), uuid4()
        cost = Entry(
            today,
            "NGN",
            (
                Line(
                    role="cost",
                    keys=(("asset_category", "vehicles"),),
                    debit=NET,
                ),
                Line(UUID(held.ids["own:bank"]), credit=NET),
            ),
        )
        _book(ctx, "assets", "asset_bought", asset, cost)
        pay = Entry(
            today,
            "NGN",
            (
                Line(role="account_code", keys=(("code", "6000"),), debit=NET),
                Line(role="account_code", keys=(("code", "2300"),), credit=NET),
            ),
        )
        _book(ctx, "payroll", "payroll_run", slip, pay)
        both = [(Decimal(0), NET), (NET, Decimal(0))]
        assert _sides(ctx, asset) == both == _sides(ctx, slip)
