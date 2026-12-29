"""The daily totals over two days with VAT, on the real road: Billing's own job makes
them in one snapshot each night, the books read them over a connection from Billing's
published lists, book them, put the VAT in the register and close the month.

By hand: a sale of 100,000 that holds VAT of 7.5%, 6,976.74, and 40,000 paid on it;
the next day the bank sends the 40,000 back and the whole invoice is credited. After
the first day 60,000 is owed; after the second every account and the register are 0.

Stand-ins: the two installations are two companies of one database, each with its own
people, keys and connections; while the sender works, the modules it does not have
are switched off. What it publishes is read with its key on its real lists and served
to the other's real feed connector from this computer, unchanged. The presses are
dated on two days of last month, the first night's job on the night between, and the
jobs are started by the walk.

Not proved by this: the envelope between the two (the wire rebuilds it), another
version at the far end, another clock. Written new, not run.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as at
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from dotmac_accounting import control_figures, month_end
from dotmac_accounting.models import (
    FiscalPeriod,
    JournalEntry,
    ReceivedTotal,
    RefusedBooking,
)
from dotmac_billing import control_figure, daily_total_feed
from dotmac_billing.models import BillingDocument, ControlFigureMade, DailyTotalMade
from dotmac_integration import failed
from dotmac_integration.local import apply_waiting
from dotmac_integration.models import (
    TenantConnectorInstallation,
    TenantInboxReceipt,
)
from dotmac_kernel import booking
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.resource_api import DEFAULT_SETTLE_HORIZON
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import func, select

from tests.scenarios.access import ADMIN
from tests.scenarios.books import (
    ACCOUNTANT,
    book_sale_vat,
    open_account,
    open_books_hired,
)
from tests.scenarios.invoiced import _tax
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.other_app import (
    connection_key,
    hashing_keys,
    keeping_lists,
    sealing,
)
from tests.scenarios.people import Cast, balance
from tests.scenarios.reference_road import (
    HEAD,
    company_and_clerk,
    customer_after_use,
    draft,
    invoice_of,
    issue,
    outstanding,
    receive,
    reverse,
    said,
    way_to_pay,
)
from tests.scenarios.test_small_invoicing import small
from tests.scenarios.test_store_request_two_installations import _Wire
from tests.scenarios.test_totals_pulled import _book_queued

#: What the books call the sender.
_SUB = "made_up_sub"
_VAT = Decimal("6976.74")
_FLOWS = {
    daily_total_feed.RESOURCE: "daily_totals",
    control_figure.RESOURCE: "control_figures",
}


@pytest.fixture
def both(world: World, database: dict[str, str]) -> Iterator[tuple[Cast, Cast]]:
    """``(sub, erp)``."""
    sub = Cast(world, database)
    erp = Cast(
        replace(
            world,
            organisation=world.other_organisation,
            other_organisation=world.organisation,
        ),
        database,
    )
    with sealing(sub), hashing_keys():
        yield sub, erp
    sub.close()
    erp.close()


def _first_day() -> date:
    """The 9th of last month: that month is over and can be closed."""
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    return last.replace(day=9)


def _on(day: date, hour: int) -> datetime:
    return datetime.combine(day, at(hour), UTC)


def _hands_over(cast: Cast, day: date) -> None:
    """From when the books file the VAT: the same day is set in both."""
    with cast.acting(*HEAD) as ctx:
        said(ctx, "tax", "returns_filed_from", day.replace(day=1).isoformat())


@contextmanager
def _sender() -> Iterator[None]:
    """An application without books: Accounting is off and what is booked is kept, as
    its start does it."""
    with small("tax"), planted(booking, "_ledger", booking.OrderKeeper()):
        yield


def _night(sub: Cast, started: datetime | None = None) -> None:
    """Billing's job as its runner starts it, in one snapshot as it declares."""
    snapshot = sub.engine.execution_options(isolation_level="REPEATABLE READ")
    with _sender(), planted(sub, "engine", snapshot):
        sub.run_job("billing", "daily_total", at=started)


def _made(sub: Cast) -> tuple[list[tuple[int, date]], int]:
    """(number and day of each total, how many control figures)."""
    with tenant_session(sub.engine, sub.organisation) as db:
        totals = db.execute(
            select(DailyTotalMade.number, DailyTotalMade.day)
            .where(DailyTotalMade.tenant_id == sub.organisation)
            .order_by(DailyTotalMade.number)
        ).all()
        figures = db.scalar(
            select(func.count())
            .select_from(ControlFigureMade)
            .where(ControlFigureMade.tenant_id == sub.organisation)
        )
    return [(one.number, one.day) for one in totals], figures or 0


def _carried(erp: Cast, wires: dict[str, _Wire]) -> None:
    """Both lists go over, and the books book what came."""
    # a list holds back rows younger than this
    time.sleep(DEFAULT_SETTLE_HORIZON.total_seconds() + 5)
    for resource in _FLOWS:
        wires[resource].carry()
    _book_queued(erp)


def _books(erp: Cast, held: Held) -> dict[str, Decimal]:
    """Every account the two days touch, those of nought left out."""
    names = {
        "receivable": "account:receivable",
        "cash": "account:cash",
        "revenue": "account:revenue",
        "discount": "account:sales_discount",
        "credit": "account:customer_credit",
        "vat": "own:vat_due",
    }
    with erp.acting(*ACCOUNTANT) as ctx:
        found = {name: balance(ctx, held.ids[one]) for name, one in names.items()}
    return {name: amount for name, amount in found.items() if amount}


def _register(erp: Cast) -> tuple[Decimal, int]:
    """(VAT in the register, one taken back the other way; how many entries)."""
    with tenant_session(erp.engine, erp.organisation) as db:
        sets = db.scalars(
            select(TaxDeterminationSet).where(
                TaxDeterminationSet.tenant_id == erp.organisation
            )
        ).all()
        net = sum(
            (-one.tax_amount if one.sent_back else one.tax_amount for one in sets),
            Decimal(0),
        )
    return net, len(sets)


def _refused(erp: Cast) -> list[str]:
    with tenant_session(erp.engine, erp.organisation) as db:
        return list(
            db.scalars(
                select(RefusedBooking.reason).where(
                    RefusedBooking.tenant_id == erp.organisation,
                    RefusedBooking.settled_at.is_(None),
                )
            )
        )


def _entries(cast: Cast) -> int:
    with tenant_session(cast.engine, cast.organisation) as db:
        return (
            db.scalar(
                select(func.count())
                .select_from(JournalEntry)
                .where(JournalEntry.tenant_id == cast.organisation)
            )
            or 0
        )


@pytest.mark.journey("E11")
def test_two_days_with_vat_end_at_nought_and_the_month_closes(
    both: tuple[Cast, Cast],
) -> None:
    sub, erp = both
    ours, books = Held(), Held()
    first = _first_day()
    second = first + timedelta(days=1)
    key, theirs = f"walk:{ours.run}", f"walk:{books.run}"

    open_books_hired(erp, books, f"{theirs}:books")
    with erp.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, books, "vat_due", "owed")
    with erp.acting(*HEAD) as ctx:
        _tax(ctx, books, theirs, since=first.replace(day=1).isoformat())
        book_sale_vat(ctx, books, "std", theirs)
    _hands_over(erp, first)

    company_and_clerk(sub)
    # ── the first day: 100,000 sold, 40,000 paid on it ──────────────────────
    with _sender():
        with planted(sub, "now", _on(first, 8)):
            customer_after_use(sub, ours, key)
            with sub.acting(*HEAD) as ctx:
                since = first.replace(day=1).isoformat()
                _tax(ctx, ours, key, since=since, inclusive=True)
                said(ctx, "billing", "daily_totals_on", "true")
            _hands_over(sub, first)
            way_to_pay(sub, ours, key)
        with planted(sub, "now", _on(first, 10)):
            draft(sub, ours, key, with_vat=True)
            invoice = issue(sub, ours, key)
        number, total, vat = invoice_of(sub, invoice)
        assert (total, vat) == (Decimal("100000.00"), _VAT)
        with planted(sub, "now", _on(first, 14)):
            payment = receive(sub, ours, f"{key}:pay", number, "BANK-1")
        assert outstanding(sub, invoice) == Decimal("60000.00")
    _night(sub, _on(second, 3))
    assert _made(sub) == ([(1, first)], 1)

    with keeping_lists(erp, books, _FLOWS, source=_SUB) as lists:
        right = daily_total_feed.READ_SCOPE
        read_key = connection_key(sub, ours, f"{key}:read-key", right)
        wires = {
            resource: _Wire(sub, resource, read_key, lists[resource])
            for resource in _FLOWS
        }
        _carried(erp, wires)
        assert _refused(erp) == []
        assert _books(erp, books) == {
            "receivable": Decimal("60000.00"),
            "cash": Decimal("40000.00"),
            "revenue": Decimal("-93023.26"),
            "vat": -_VAT,
        }
        assert _register(erp) == (_VAT, 1)

        # ── the second: the bank sends it back, and all of it is credited ───
        with _sender(), planted(sub, "now", _on(second, 10)):
            reverse(sub, f"{key}:reverse", payment)
            assert outstanding(sub, invoice) == Decimal("100000.00")
            with sub.acting(*HEAD) as ctx:
                carry_out(
                    ctx,
                    BillingDocument,
                    "credit",
                    UUID(invoice),
                    key=f"{key}:credit",
                    values={"amount": "100000", "why": "The work was not done"},
                )
            assert outstanding(sub, invoice) == 0
        _night(sub)  # now: the month is over, and its figure says so
        assert _made(sub) == ([(1, first), (2, second)], 2)
        _carried(erp, wires)

        assert _refused(erp) == []
        assert _books(erp, books) == {}
        assert _register(erp) == (Decimal(0), 2)
        assert (_entries(erp), _entries(sub)) == (2, 0)

        # ── the month: nothing stands open, and it closes ───────────────────
        with erp.acting(*HEAD) as ctx:
            month = ctx.db.scalars(
                select(FiscalPeriod).where(
                    FiscalPeriod.tenant_id == ctx.tenant_id,
                    FiscalPeriod.start_date <= first,
                    FiscalPeriod.end_date >= first,
                )
            ).one()
            month_id = month.id
            assert month_end.open_controls(ctx.db, month) == []
        with erp.app_key(), erp.acting(*HEAD) as ctx:
            carry_out(ctx, FiscalPeriod, "close", month_id, key=f"{theirs}:close")
        with erp.acting(*HEAD) as ctx:
            status = str(ctx.db.get(FiscalPeriod, month_id).status)
        assert status.endswith("SOFT_CLOSED")


def _total(number: int, day: date, base: str, vat: str, back: object) -> dict[str, Any]:
    """A sale as Billing words it; ``back``: whether its VAT is taken back."""
    issued = ["document_issued_on", day.isoformat()]
    figure = ["NGN", day.isoformat(), "std", "standard_rated", "0.075", "output"]
    return {
        "number": number,
        "owner": "billing",
        "day": day.isoformat(),
        "currency": "NGN",
        "rate": None,
        "members": [["billing", "posting", f"made-up-{number}", "book"]],
        "lines": [
            ["role:receivable", str(Decimal(base) + Decimal(vat)), "0", [], []],
            ["role:revenue", "0", base, [], [["revenue_class", "services"]]],
            ["role:output_tax_settled", "0", vat, [], [["tax_code_id", "std"], issued]],
        ],
        "tax": [[*figure, back, base, vat, "0"]],
    }


@pytest.mark.journey("E11")
def test_a_total_that_cannot_be_read_stops_no_later_one(
    both: tuple[Cast, Cast],
) -> None:
    """D-2427. Number 1 says of its VAT the word "false" where a yes or no belongs:
    its delivery is refused whole and waits. Number 2, of the same page, goes in."""
    _, erp = both
    books = Held()
    first, key = _first_day(), f"walk:{books.run}"
    open_books_hired(erp, books, f"{key}:books")
    with erp.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, books, "vat_due", "owed")
    with erp.acting(*HEAD) as ctx:
        _tax(ctx, books, key, since=first.replace(day=1).isoformat())
        book_sale_vat(ctx, books, "std", key)
    totals = daily_total_feed.RESOURCE
    with keeping_lists(erp, books, {totals: _FLOWS[totals]}, source=_SUB) as lists:
        listed, read = lists[totals]
        listed.publish(
            ("one", 1, _total(1, first, "100.00", "7.50", "false")),
            ("two", 1, _total(2, first, "200.00", "15.00", False)),
        )
        read(set_aside=1)
        _book_queued(erp)
    with tenant_session(erp.engine, erp.organisation) as db:
        states = db.scalars(
            select(TenantInboxReceipt.state).where(
                TenantInboxReceipt.tenant_id == erp.organisation
            )
        ).all()
        numbers = db.scalars(
            select(ReceivedTotal.number).where(
                ReceivedTotal.tenant_id == erp.organisation
            )
        ).all()
    assert sorted(states) == ["processed", "retryable"]
    assert list(numbers) == [2]
    assert _books(erp, books) == {
        "receivable": Decimal("215.00"),
        "revenue": Decimal("-200.00"),
        "vat": Decimal("-15.00"),
    }
    assert _register(erp) == (Decimal("15.00"), 1)


def _figure(day: date, *totals: dict[str, Any]) -> dict[str, Any]:
    """Nothing more up to ``day``, and the totals the sender made, as Billing words
    it; what they moved is the receivable."""
    owed = sum((Decimal(total["lines"][0][1]) for total in totals), Decimal(0))
    body: dict[str, Any] = {
        "number": 1,
        "piece": [1, 1],
        "owner": "billing",
        "day": day.isoformat(),
        "receivable_role": "receivable",
        "tax_roles": [],
        "totals": list(totals),
        "moved": [],
        "documents": [],
        "owed": [["NGN", str(owed), "0", 0]],
        "tax": [],
        "without_order": [],
        "high": {"NGN": len(totals)},
    }
    return {**body, "checksum": fingerprint_of(body)}


@pytest.mark.journey("E11")
def test_a_refused_total_is_seen_at_once_with_its_reason(
    both: tuple[Cast, Cast],
) -> None:
    """D-2492. Number 1 can't be read. The connection's page shows it from the first
    try, by its name and in the books' own words, and the month says that it was
    refused and why, not only that it never came. The money check, told to wait no
    hours, says it with its 107.50. Sent again well, all three are quiet."""
    _, erp = both
    books = Held()
    first, key = _first_day(), f"walk:{books.run}"
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    open_books_hired(erp, books, f"{key}:books")
    with erp.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, books, "vat_due", "owed")
    with erp.acting(*HEAD) as ctx:
        _tax(ctx, books, key, since=first.replace(day=1).isoformat())
        book_sale_vat(ctx, books, "std", key)
    name = "total billing NGN #1"
    why = "it can't be read: whether VAT is taken back of a daily total is no yes or no"
    wrong = _total(1, first, "100.00", "7.50", "false")
    right = _total(1, first, "100.00", "7.50", False)
    two = _total(2, first, "200.00", "15.00", False)

    def on_the_page() -> list[tuple[str, str, bool]]:
        with erp.acting(*ADMIN) as ctx:
            (connection,) = ctx.db.scalars(
                select(TenantConnectorInstallation).where(
                    TenantConnectorInstallation.tenant_id == ctx.tenant_id
                )
            )
            return [
                (one.name, one.why, one.again)
                for one in failed.listed(ctx.db, connection)
            ]

    def the_month_says() -> str:
        with erp.acting(*HEAD) as ctx:
            month = ctx.db.scalars(
                select(FiscalPeriod).where(
                    FiscalPeriod.tenant_id == ctx.tenant_id,
                    FiscalPeriod.start_date <= first,
                    FiscalPeriod.end_date >= first,
                )
            ).one()
            return " | ".join(month_end.open_controls(ctx.db, month))

    def the_check_says() -> list[tuple[str, Decimal | None]]:
        (check,) = (
            one
            for one in control_figures.CHECKS
            if one.code == "ledger.figure_total_not_booked"
        )
        with erp.acting(*HEAD) as ctx:
            found = check.find(ctx.db, ctx.tenant_id)
            return [(one.record, one.amount) for one in found]

    with erp.acting(*HEAD) as ctx:
        late = control_figures.LATE_HOURS
        upsert_by_key(ctx.db, late.domain, late.key, 0, tenant_id=ctx.tenant_id)
    with keeping_lists(erp, books, _FLOWS, source=_SUB) as lists:
        listed, read = lists[daily_total_feed.RESOURCE]
        figures, read_figures = lists[control_figure.RESOURCE]
        listed.publish(("one", 1, wrong), ("two", 1, two))
        read(set_aside=1)
        _book_queued(erp)
        assert on_the_page() == [(name, why, True)]
        # the sender's figure hasn't come yet: the month says what it knows
        assert "end of the period has not arrived" in the_month_says()

        figures.publish(("figure", 1, _figure(last, right, two)))
        read_figures()
        said = the_month_says()
        assert f"{name} was refused: {why}" in said, said
        assert "never received" not in said
        assert the_check_says() == [(f"{name}: refused: {why}", Decimal("107.50"))]

        listed.publish(("one", 2, right))
        read()
        _book_queued(erp)
        said = the_month_says()
        assert name not in said, said
        assert the_check_says() == []
        # the refused one is older than what was taken since: tried again, it is done
        with erp.acting(*ADMIN) as ctx:
            later = datetime.now(UTC) + timedelta(hours=1)
            applied = apply_waiting(ctx.db, tenant_id=ctx.tenant_id, now=later)
        assert applied == (1, 0)
        assert on_the_page() == []
    assert _books(erp, books)["receivable"] == Decimal("322.50")
    assert _register(erp) == (Decimal("22.50"), 2)
