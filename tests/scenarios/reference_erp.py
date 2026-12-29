"""The small ERP of the reference transaction, one process per phase:

    python -m tests.scenarios.reference_erp <make|phase> <state.json>

Staff administration, Accounting that takes daily totals, the integrator with
the connector that reads another application's lists, and Tax. ``assembly`` is
what ``reference_erp.ini`` migrates.

The administrator adds the connection on its pages; the worker's part (a poll,
a total to book) is done by the real worker, started here.

By hand, total of the first day (invoice and receipt): receivable
100,000 - 40,000 = 60,000, cash 40,000, revenue 93,023.26 and VAT 6,976.74 in
credit, and 6,976.74 in the tax register. Total of the next day (the reversal):
receivable 100,000, cash 0, the rest as it was. Written new, not run.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from dotmac_accounting.totals_flow import module_with_totals
from dotmac_connector_app_feed.plugin import AppFeedPlugin
from dotmac_integration import ConnectorRegistry, tasks
from dotmac_integration.capability_registry import (
    CapabilityRegistry,
    install_capability_registry,
)
from dotmac_integration.connector_source import install_connector_source
from dotmac_integration.declared import declared_contracts
from dotmac_integration.screens import module as integration
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_tax.manifest import module as tax
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
from app.staff.assembly import assembly as staff
from tests.scenarios import staff_road as road
from tests.scenarios.journey import Held
from tests.scenarios.reference_app import (
    ADMIN,
    Company,
    State,
    amounts,
    balances,
    confirm_after_restore,
    days,
    hire,
    job_made,
    month_start,
    move_in,
    register,
    set_on_page,
    vat_from_here,
)

_MODULES = [*staff.modules, module_with_totals, integration, tax]
_CODES = {one.code for one in _MODULES} | {"kernel"}

assembly = replace(
    staff,
    name="dotmac_reference_erp",
    modules=_MODULES,
    prerequisite_bindings=tuple(
        one for one in ASSEMBLY_PREREQUISITE_BINDINGS if one.provider_owner in _CODES
    ),
    migration_config=Path(__file__).with_name("reference_erp.ini"),
)

HEAD = ("head of finance", "head_of_finance")
#: Posts what others approve: "Post" and "Book again" are this role's alone.
ACCOUNTANT = ("accountant", "accountant")

#: Every account that isn't at nought, at each point. Customer money not used
#: (``customer_credit``) is at nought everywhere: it is not here.
NOTHING: dict[str, Decimal] = {}
FIRST_DAY = amounts(
    receivable="60000", cash="40000", revenue="-93023.26", vat_due="-6976.74"
)
BOTH = amounts(receivable="100000", revenue="-93023.26", vat_due="-6976.74")
#: The reversal alone: the receipt it takes back is in the first day's total.
REVERSAL = amounts(receivable="40000", cash="-40000")
VAT = Decimal("6976.74")
#: The other application's lists, by the names the connection's page has too.
_LISTS = ("daily_totals", "control_figures")
_NEW = "/admin/connections/new"
#: What a month is asked before it closes, by code: Accounting's and Tax's.
ASKED_OF_A_MONTH = [
    "accounting_daily_totals",
    "accounting_findings",
    "accounting_foreign_balances",
    "accounting_revaluation",
    "accounting_vat_register",
    "accounting_year_open",
    "tax_return",
]
_BOOK = "accounting:book_daily_total"
#: Why the ledger takes nothing into a month that was closed.
MONTH_CLOSED = "period is soft_closed and rejects posting"
#: The Sub's second sale of 100,000 in the closed month, then its 30,000 receipt.
SOLD_LATE = amounts(receivable="200000", revenue="-186046.52", vat_due="-13953.48")
PAID_LATE = amounts(
    receivable="170000", cash="30000", revenue="-186046.52", vat_due="-13953.48"
)


def main_app() -> FastAPI:
    from dotmac_kernel import create_app
    from dotmac_kernel.module_choice import compose
    from dotmac_staff_workspace.install import install_workspace

    # an application says itself what its modules agreed with others (D-2502)
    install_capability_registry(
        CapabilityRegistry.from_declarations(
            declared_contracts(assembly.name, assembly.modules)
        )
    )
    app = compose(assembly, create_app)
    install_workspace(app)
    # a deployment finds the installed connector by its package
    install_connector_source(lambda: ConnectorRegistry((AppFeedPlugin(),)))
    return app


def _books(erp: Company, state: State, wanted: dict[str, Decimal]) -> None:
    """Every account, and the VAT register: the VAT of each sale that came in,
    once. An application without Tax keeps no register."""
    found = balances(erp)
    assert found == wanted, (found, wanted)
    # the sales are in totals 1 and 3
    came = 0 if "tax_off" in state else len({1, 3} & set(_totals(erp)))
    assert register(erp) == (came * VAT, came), register(erp)


def _totals(erp: Company) -> list[int]:
    """The numbers of the totals taken in, one row each."""
    from dotmac_accounting.models import ReceivedTotal

    with erp.acting(*ADMIN) as ctx:
        return sorted(
            ctx.db.scalars(
                select(ReceivedTotal.number).where(
                    ReceivedTotal.tenant_id == ctx.tenant_id
                )
            ).all()
        )


def _entries(erp: Company) -> list[tuple[int, Decimal]]:
    from dotmac_accounting.models import JournalEntry

    with erp.acting(*ADMIN) as ctx:
        return sorted(
            tuple(row)
            for row in ctx.db.execute(
                select(JournalEntry.number, JournalEntry.total_debit).where(
                    JournalEntry.tenant_id == ctx.tenant_id
                )
            ).all()
        )


def books(erp: Company, held: Held, state: State) -> None:
    """The accounts, what the sender's roles book on, and from when VAT is filed
    here. ``vat_account`` in the state: "none" leaves the account of the VAT out,
    "wrong" names another one."""
    from tests.scenarios.books import (
        open_account,
        open_books_hired,
        use_for,
    )
    from tests.scenarios.selling import _tax

    key = f"walk:{held.run}"
    open_books_hired(erp, held, f"{key}:books")
    with erp.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "vat_due", "owed")
        open_account(ctx, held, "another_debt", "owed")
    with erp.acting(*HEAD) as ctx:
        _tax(ctx, held, key, since=month_start())
    said = state.get("vat_account", "right")
    if said == "right":
        _vat_account(erp, held)
    elif said == "wrong":
        with erp.acting(*HEAD) as ctx:
            use_for(
                ctx,
                held,
                f"{key}:wrong",
                "own:another_debt",
                "output_tax_settled",
                "tax_code_id",
                "std",
            )
    vat_from_here(erp.here, _admin(erp, state))
    _books(erp, state, NOTHING)


def _vat_account(erp: Company, held: Held) -> None:
    from tests.scenarios.books import book_sale_vat

    with erp.acting(*HEAD) as ctx:
        book_sale_vat(ctx, held, "std", f"walk:{held.run}:books")


def _admin(erp: Company, state: State) -> TestClient:
    return erp.here.browser(state["cookies"])


def _added(erp: Company, held: Held, state: State) -> str:
    """The connection added, tested and turned on by the administrator, on its
    pages; its page. Whether the test passed is not said."""
    from tests.scenarios.queued import run_queued

    here, admin = erp.here, _admin(erp, state)
    made = here.send(
        admin,
        here.open(admin, f"{_NEW}?kind=app_feed"),
        _NEW,
        kind="app_feed",
        name=f"Sub {held.run[:8]}",
        c_address="127.0.0.1",
        c_port=str(state["port"]),
        c_source_application=state["source"],
        allowed_range="127.0.0.0/8",
        p_app_feed_key=state["read_key"],
        reaches="real",
    )
    assert made.status_code == 303, "the connection was not added"
    address = urlsplit(str(made.headers["location"])).path
    tried = here.send(
        admin, here.open(admin, address), f"{address}/test", activate="on"
    )
    assert tried.status_code == 303, "the test was not asked for"
    assert run_queued(erp, "integration:connection_test", "connection_test:%") == 1
    state["connection"] = address
    return address


def _is_on(erp: Company, state: State) -> bool:
    page = erp.here.open(_admin(erp, state), state["connection"])
    # the page draws the full address, so only its end is looked for
    return f'{state["connection"]}/pause"' in page.text


def connection(erp: Company, held: Held, state: State) -> None:
    """Both lists switched on, on the connection's page."""
    from dotmac_integration import connections
    from dotmac_integration.planes import installations

    address = _added(erp, held, state)
    assert _is_on(erp, state), "not turned on"
    here, admin = erp.here, _admin(erp, state)
    for code in _LISTS:
        saved = here.send(
            admin,
            here.open(admin, address),
            f"{address}/flows/{code}",
            **{f"{code}__enabled": "on"},
        )
        assert saved.status_code == 303, f"{code} was not switched on"
    with erp.acting(*ADMIN) as ctx:
        row = ctx.db.get(installations(ctx.tenant_id), UUID(address.rsplit("/", 1)[1]))
        lists = connections.lists_of(ctx.db, row)
        state["checkpoints"] = [str(lists[resource].id) for resource in _LISTS]
    # what the timers do each minute: a list just switched on is read at once
    ticked = job_made(erp, integration, "engine_tick")
    assert ticked.counters["polls"] == len(_LISTS), ticked.counters
    _books(erp, state, NOTHING)


def _press(erp: Company, state: State, press: str, code: str = "daily_totals") -> None:
    """A button of one list on the connection's page."""
    here, admin = erp.here, _admin(erp, state)
    done = here.send(
        admin,
        here.open(admin, state["connection"]),
        f"{state['connection']}/flows/{code}/{press}",
    )
    assert done.status_code == 303, (press, done.status_code)


def _read(erp: Company, state: State, which: int, outcome: str = "read") -> None:
    """One poll of one list over the wire, queued as the timer does and made by
    the worker."""
    from tests.scenarios.queued import run_queued

    checkpoint = state["checkpoints"][which]
    with tenant_session(erp.engine, erp.organisation) as db:
        tasks.queue_poll(db, tenant_id=erp.organisation, checkpoint_id=UUID(checkpoint))
    ran = run_queued(erp, tasks.POLL, f"intg.poll:{checkpoint}", outcome=outcome)
    assert ran == 1, f"{ran} reads"


#: How a read ends that the connector refused, and one that nothing may leave
#: this database for.
REFUSED_THERE = "failed:connector_raised"
WAITS_HERE = "failed:checkpoint_unavailable"


def _book(erp: Company, number: int | None = None) -> int:
    """The worker books what was queued: of one number, or all of it."""
    from tests.scenarios.queued import run_queued

    if number is None:
        return run_queued(erp, _BOOK, "accounting.total:%")
    ((source, _),) = (one for one in _receipts(erp, number))
    ran = run_queued(erp, _BOOK, f"accounting.total:%:{source}")
    assert ran == 1, f"number {number} was queued {ran} times"
    return ran


def transfer(erp: Company, held: Held, state: State) -> None:
    """Steps 8 and 9, the figures of each day as its total is booked."""
    _read(erp, state, 0)
    _book(erp, 1)
    _books(erp, state, FIRST_DAY)
    _book(erp, 2)
    _books(erp, state, BOTH)
    once = _entries(erp)
    assert len(once) == 2, once
    assert _totals(erp) == [1, 2]
    again(erp, held, state)
    assert _entries(erp) == once


@contextmanager
def _taken_in(recorded: int, duplicates: int) -> Iterator[None]:
    """How many rows the reads inside took in, new and known."""
    real = tasks.record_poll_batch
    got: list[tuple[int, int]] = []

    def seen(*args: Any, **more: Any) -> Any:
        done = real(*args, **more)
        got.append((done.recorded, done.duplicates))
        return done

    with planted(tasks, "record_poll_batch", seen):
        yield
    said = (sum(new for new, _ in got), sum(known for _, known in got))
    assert said == (recorded, duplicates), (said, recorded, duplicates)


def again(erp: Company, held: Held, state: State) -> None:
    """Step 9: "Read all again" on the connection's page, so that the same two
    totals are received a second time. Both arrive, and nothing is one more."""
    before = (_entries(erp), _totals(erp), register(erp))
    _press(erp, state, "again")
    with _taken_in(0, 2):
        _read(erp, state, 0)
    assert _book(erp) == 0, "a total told again was queued again"
    assert (_entries(erp), _totals(erp), register(erp)) == before
    _books(erp, state, BOTH)


def interrupted_transfer(erp: Company, held: Held, state: State) -> None:
    """Variation 4 at step 9: the booking of each total broken off after every
    write of its save leaves no entry and no balance; then it is booked, once."""
    from dotmac_accounting import commands

    from tests.scenarios.journey import broken_off

    def book_broken_off(number: int) -> None:
        with broken_off(
            commands,
            "run_command",
            lambda args, kwargs: args[1].name == commands.BOOK_TOTAL,
        ):
            _book(erp, number)

    _read(erp, state, 0)
    book_broken_off(1)
    assert len(_entries(erp)) == 1
    _books(erp, state, FIRST_DAY)
    book_broken_off(2)
    assert len(_entries(erp)) == 2
    _books(erp, state, BOTH)
    assert _unsettled(erp) == []
    again(erp, held, state)


def reversal_first(erp: Company, held: Held, state: State) -> None:
    """The later day's total reaches the books first. Billing says of a reversal
    in the company's own currency neither what it settles nor what it takes back,
    so it is booked; the month doesn't close while the first day's is not. Then
    both, as in the story."""
    _read(erp, state, 0)
    _book(erp, 2)
    assert len(_entries(erp)) == 1
    _books(erp, state, REVERSAL)
    _refused_close(erp, held, "#1 is still being booked")
    _book(erp, 1)
    _books(erp, state, BOTH)
    again(erp, held, state)


def lost_answer(erp: Company, held: Held, state: State) -> None:
    """Variation 4b: sent, and the answer lost (the body never arrives: the
    connection is closed after its headers). Nothing is taken in; the next read
    takes all of it, once."""
    Path(state["drop"]).touch()
    _read(erp, state, 0, REFUSED_THERE)
    assert not Path(state["drop"]).exists(), "the list was never asked for"
    assert _book(erp) == 0
    assert (_entries(erp), _totals(erp)) == ([], [])
    _books(erp, state, NOTHING)
    transfer(erp, held, state)


def restored_waits(erp: Company, held: Held, state: State) -> None:
    """Variation 7, the database put back: nothing is read from outside until
    the server's operator has confirmed it."""
    _read(erp, state, 0, WAITS_HERE)
    assert _book(erp) == 0
    assert (_entries(erp), _totals(erp)) == ([], [])
    _books(erp, state, NOTHING)


def confirm_restore(erp: Company, held: Held, state: State) -> None:
    confirm_after_restore(state["backup_at"])


def remember(erp: Company, held: Held, state: State) -> None:
    """The books as they stand before the database is lost."""
    state["before"] = {
        "balances": {name: str(value) for name, value in balances(erp).items()},
        "entries": sorted(str(total) for _, total in _entries(erp)),
        "totals": _totals(erp),
    }


def as_before(erp: Company, held: Held, state: State) -> None:
    """Account by account as before the loss; each total, and its entry, once."""
    before = state.pop("before")
    now: State = {}
    remember(erp, held, now)
    assert now["before"] == before, (now["before"], before)
    assert before["totals"] == [1, 2] and len(before["entries"]) == 2, before


def _month(erp: Company) -> UUID:
    from dotmac_accounting.models import FiscalPeriod

    day = days()[0].date()
    with erp.acting(*HEAD) as ctx:
        return ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= day,
                FiscalPeriod.end_date >= day,
            )
        ).one()


def _status(erp: Company) -> str:
    from dotmac_accounting.models import FiscalPeriod

    month = _month(erp)
    with erp.acting(*HEAD) as ctx:
        return str(
            ctx.db.scalars(
                select(FiscalPeriod.status).where(FiscalPeriod.id == month)
            ).one()
        )


def _open_controls(erp: Company) -> list[str]:
    """What keeps the month from closing, line by line."""
    from dotmac_accounting import month_end
    from dotmac_accounting.models import FiscalPeriod

    month = _month(erp)
    with erp.acting(*HEAD) as ctx:
        return month_end.open_controls(ctx.db, ctx.db.get(FiscalPeriod, month))


def _press_close(erp: Company, held: Held, times: str = "close") -> None:
    from dotmac_accounting.models import FiscalPeriod

    from tests.scenarios.journey import carry_out

    month = _month(erp)
    with erp.acting(*HEAD) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"walk:{held.run}:{times}")


def _refused_close(erp: Company, held: Held, why: str) -> None:
    """The head of finance presses "Close": refused, ``why`` stands among what is
    open, and the month stays open."""
    before = (_entries(erp), balances(erp))
    found = _open_controls(erp)
    assert any(why in line for line in found), found
    with pytest.raises(ConflictError, match="Still open"):
        _press_close(erp, held, "too-early")
    assert _status(erp) == "OPEN"
    assert (_entries(erp), balances(erp)) == before


def _figures_come(erp: Company, state: State, in_books: str = "100000") -> None:
    """The sender's control figures arrive, once each. The last one says 100,000
    is owed, where these books hold ``in_books``, and of the VAT what they hold."""
    from dotmac_accounting.models import ControlFigureReceived

    row = ControlFigureReceived
    with _taken_in(2, 0):
        _read(erp, state, 1)
    with erp.acting(*ADMIN) as ctx:
        came = ctx.db.execute(
            select(row.number, row.content)
            .where(row.tenant_id == ctx.tenant_id)
            .order_by(row.number)
        ).all()
    assert [number for number, _ in came] == [1, 2]
    last = came[-1].content
    held = balances(erp)
    # [currency, owed, of it not yet in a total, money on account]
    ((money, owed, waits, on_account),) = last["owed"]
    assert (money, Decimal(waits), Decimal(on_account)) == ("NGN", 0, 0)
    assert Decimal(owed) == Decimal("100000")
    assert held["receivable"] == Decimal(in_books)
    # [currency, kind of key, tax code, VAT, of it not yet in a total]
    ((money, _, _, vat, waits),) = last["tax"]
    assert (money, Decimal(vat), Decimal(waits)) == ("NGN", VAT, 0)
    assert vat_in_books(held) == VAT


def vat_in_books(held: dict[str, Decimal]) -> Decimal:
    return -sum(
        (held.get(name, Decimal(0)) for name in ("vat_due", "another_debt")),
        Decimal(0),
    )


def _reconciled(erp: Company) -> None:
    """Step 10: nothing is kept as not booked, no comparison with the sender's
    figures finds a difference and nothing stops the month."""
    from dotmac_accounting import control_figures

    assert _unsettled(erp) == []
    with erp.acting(*ADMIN) as ctx:
        for check in control_figures.CHECKS:
            found = check.find(ctx.db, ctx.tenant_id)
            assert not found, (check.code, found)
    assert _open_controls(erp) == []


def _closes(
    erp: Company, held: Held, state: State, press: Callable[[], None] | None = None
) -> None:
    """Step 10: refused while the sender's figure isn't here; it comes, is the
    same as the books, and the month closes without moving anything."""
    assert _status(erp) == "OPEN"
    _refused_close(erp, held, "Daily totals")
    _figures_come(erp, state)
    _reconciled(erp)
    before = (_entries(erp), _totals(erp), register(erp))
    (press or (lambda: _press_close(erp, held)))()
    assert _status(erp) == "SOFT_CLOSED"
    _reconciled(erp)
    assert (_entries(erp), _totals(erp), register(erp)) == before
    assert _totals(erp) == state.get("totals", [1, 2])
    _books(erp, state, BOTH)


def close(erp: Company, held: Held, state: State) -> None:
    _closes(erp, held, state)


def interrupted_close(erp: Company, held: Held, state: State) -> None:
    """Variation 4c: the whole press "Close" broken off after every write of its
    save leaves the month open and no entry; pressed again it closes, once."""
    from dotmac_accounting.models import MonthCheckAsked

    from tests.scenarios import journey

    # The hourly job has written down what a month is asked long before anybody
    # closes one. Where it has not, the close does it on the way, and goes on
    # without the row that could not be written.
    job_made(erp, module_with_totals, "accounting.open_months")
    with erp.acting(*ADMIN) as ctx:
        asked = ctx.db.scalars(
            select(MonthCheckAsked.code).where(
                MonthCheckAsked.tenant_id == ctx.tenant_id
            )
        ).all()
    assert sorted(asked) == ASKED_OF_A_MONTH, sorted(asked)

    def press() -> None:
        with journey.broken_off(
            journey, "carry_out", lambda args, kwargs: args[2] == "close"
        ):
            _press_close(erp, held)

    _closes(erp, held, state, press)


def wrong_vat_account(erp: Company, held: Held, state: State) -> None:
    """The VAT was booked on another debt (D-2478). The figure arrives and the
    register is right, and the account set for VAT holds none: the month stays
    open."""
    from tests.scenarios.books import use_for

    wrong = {**BOTH, "another_debt": BOTH["vat_due"]}
    del wrong["vat_due"]
    _read(erp, state, 0)
    assert _book(erp) == 2
    _books(erp, state, wrong)
    with erp.acting(*HEAD) as ctx:
        use_for(
            ctx,
            held,
            f"walk:{held.run}:right-one",
            "own:vat_due",
            "output_tax_settled",
            "tax_code_id",
            "std",
        )
    _figures_come(erp, state)
    _refused_close(erp, held, "an account that is not set for VAT now")
    _books(erp, state, wrong)


def owed_differs(erp: Company, held: Held, state: State) -> None:
    """What customers owe was put on another account while the reversal was
    booked, and put right again after it: 40,000 of the 100,000 stands where the
    company no longer counts it. The figure says so and the month stays open."""
    from dotmac_accounting import control_figures

    from tests.scenarios.books import open_account, use_for

    key = f"walk:{held.run}:owed"
    split = {**BOTH, "receivable": Decimal("60000"), "another_claim": Decimal("40000")}
    _read(erp, state, 0)
    _book(erp, 1)
    _books(erp, state, FIRST_DAY)
    with erp.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "another_claim", "asset")
    with erp.acting(*HEAD) as ctx:
        use_for(ctx, held, f"{key}:wrong", "own:another_claim", "receivable", "")
    _book(erp, 2)
    _books(erp, state, split)
    with erp.acting(*HEAD) as ctx:
        use_for(ctx, held, f"{key}:right", "account:receivable", "receivable", "")
    _figures_come(erp, state, in_books="60000")
    (check,) = (
        one for one in control_figures.CHECKS if one.code.endswith("receivable_differs")
    )
    with erp.acting(*ADMIN) as ctx:
        (row,) = check.find(ctx.db, ctx.tenant_id)
    assert row.amount == Decimal("40000"), row
    _refused_close(erp, held, "receivable NGN since the first row")
    _books(erp, state, split)


def _next_month() -> date:
    first = days()[0].date().replace(day=1)
    return (first + timedelta(days=32)).replace(day=1)


def _posted(erp: Company) -> list[tuple[date, date, str, Decimal]]:
    """(its own day, the day it is posted on, number, amount) of every entry that
    stands in the books."""
    from dotmac_accounting.contracts import JournalStatus
    from dotmac_accounting.models import JournalEntry

    row = JournalEntry
    with erp.acting(*ADMIN) as ctx:
        return sorted(
            (own, on, str(number), amount)
            for own, on, number, amount in ctx.db.execute(
                select(
                    row.entry_date, row.posting_date, row.number, row.total_debit
                ).where(
                    row.tenant_id == ctx.tenant_id,
                    row.status.in_((JournalStatus.POSTED, JournalStatus.REVERSED)),
                )
            ).all()
        )


def after_close(erp: Company, held: Held, state: State) -> None:
    """A journal of 500 by hand, dated in the closed month: it may be written and
    approved, and "Post" is refused. Nothing of the books moves."""
    from dotmac_accounting.contracts import JournalStatus
    from dotmac_accounting.models import JournalEntry

    from tests.scenarios.journey import act, carry_out, make

    assert _status(erp) == "SOFT_CLOSED"
    key, before = f"walk:{held.run}:by-hand", _posted(erp)
    cash, debt = held.ids["account:cash"], held.ids["own:another_debt"]
    with erp.acting(*ACCOUNTANT) as ctx:
        made = make(
            ctx,
            held,
            f"{key}:make",
            "by_hand",
            "journal",
            given={
                "posting_date": days()[0].date().isoformat(),
                "description": "Too late",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {"account_id": cash, "debit": "500", "credit": ""},
                    {"account_id": debt, "debit": "", "credit": "500"},
                ]
            },
        )
        act(ctx, held, f"{key}:send", "by_hand", "journal", "send_in")
    with erp.acting(*HEAD) as ctx:
        carry_out(ctx, JournalEntry, "approve", UUID(made), key=f"{key}:approve")
    with (
        pytest.raises(ConflictError, match=MONTH_CLOSED),
        erp.acting(*ACCOUNTANT) as ctx,
    ):
        carry_out(ctx, JournalEntry, "post", UUID(made), key=f"{key}:post")
    with erp.acting(*ADMIN) as ctx:
        status = ctx.db.scalars(
            select(JournalEntry.status).where(JournalEntry.id == UUID(made))
        ).one()
    assert status == JournalStatus.APPROVED, status
    assert _posted(erp) == before
    assert _status(erp) == "SOFT_CLOSED"
    _books(erp, state, BOTH)


def late_totals(erp: Company, held: Held, state: State) -> None:
    """Two totals for the closed month. The one with a sale is posted on the first
    day of the next open month and keeps its own; the one with only a receipt
    waits, until the company says such a total goes there too and somebody presses
    "Book again". The closed month stays as it was closed."""
    from dotmac_accounting.models import RefusedBooking

    from tests.scenarios.journey import carry_out

    closed = _posted(erp)
    sold, paid = (one.date() for one in days())

    def new_ones() -> list[tuple[date, date]]:
        now = _posted(erp)
        assert [one for one in now if one[1] < _next_month()] == closed
        return [(own, on) for own, on, *_ in now if on >= _next_month()]

    with _taken_in(2, 0):
        _read(erp, state, 0)
    _book(erp, 3)
    assert new_ones() == [(sold, _next_month())]
    _books(erp, state, SOLD_LATE)

    _book(erp, 4)
    assert new_ones() == [(sold, _next_month())]
    _books(erp, state, SOLD_LATE)
    (kept,) = _unsettled(erp)
    with erp.acting(*ADMIN) as ctx:
        row = ctx.db.get(RefusedBooking, kept)
        assert row is not None
        assert (row.day, row.month_closed) == (paid, True)
        assert MONTH_CLOSED in row.reason, row.reason

    set_on_page(
        erp.here,
        _admin(erp, state),
        "accounting.books",
        "Such a total goes into the next open month",
        {"accounting.posting.closed_period_policy": "next_open_period"},
    )
    # the one who approves and closes does not post
    with (
        pytest.raises(ActionForbidden, match="^book_again$"),
        erp.acting(*HEAD) as ctx,
    ):
        carry_out(ctx, RefusedBooking, "book_again", kept, key=f"walk:{held.run}:head")
    assert _unsettled(erp) == [kept]
    _books(erp, state, SOLD_LATE)
    with erp.acting(*ACCOUNTANT) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", kept, key=f"walk:{held.run}:late")
    assert _unsettled(erp) == []
    assert new_ones() == [(sold, _next_month()), (paid, _next_month())]
    _books(erp, state, PAID_LATE)
    assert _totals(erp) == [1, 2, 3, 4]
    assert _status(erp) == "SOFT_CLOSED"


def refused_sender(erp: Company, held: Held, state: State) -> None:
    """Variation 2: a key of another company's Sub. The connection's own test is
    refused there, so it is never turned on and nothing is read."""
    _added(erp, held, state)
    assert not _is_on(erp, state), "turned on with another company's key"
    assert (_book(erp), _entries(erp), _totals(erp)) == (0, [], [])
    _books(erp, state, NOTHING)


def _receipts(erp: Company, number: int | None = None) -> list[tuple[str, str]]:
    """(the sender's id, its line) of each total taken in, or of one number."""
    from dotmac_accounting.models import ReceivedTotal

    row = ReceivedTotal
    wanted = [row.tenant_id == erp.organisation]
    if number is not None:
        wanted.append(row.number == number)
    with erp.acting(*ADMIN) as ctx:
        return [
            (str(source), str(line))
            for source, line in ctx.db.execute(
                select(row.total_id, row.listed).where(*wanted)
            ).all()
        ]


def _unsettled(erp: Company) -> list[UUID]:
    from dotmac_accounting.models import RefusedBooking

    with erp.acting(*ADMIN) as ctx:
        return list(
            ctx.db.scalars(
                select(RefusedBooking.id).where(
                    RefusedBooking.tenant_id == ctx.tenant_id,
                    RefusedBooking.settled_at.is_(None),
                )
            ).all()
        )


def unauthorised(erp: Company, held: Held, state: State) -> None:
    """Variation 1 in the books: somebody who was given nothing reads no list
    again, books no kept total and closes no month. A kept total is there to
    press on: nobody has said yet which account holds the VAT."""
    from dotmac_accounting.models import FiscalPeriod, RefusedBooking
    from dotmac_kernel.doctype import kind_of
    from dotmac_kernel.list_action import run_action

    from tests.scenarios.journey import carry_out, kind

    here = erp.here
    hire(here, _admin(erp, state), road.OUTSIDER)
    outsider = here.first_sign_in(
        road.OUTSIDER,
        here.server("password-link", road.OUTSIDER).split("#", 1)[1],
    )

    _read(erp, state, 0)
    _book(erp, 1)
    (kept,) = _unsettled(erp)
    _book(erp, 2)
    assert _unsettled(erp) == [kept]
    entries, totals, month = _entries(erp), _totals(erp), _month(erp)
    assert (len(entries), totals) == (1, [1, 2])

    def nothing_moved() -> None:
        assert (_entries(erp), _unsettled(erp), _totals(erp)) == (
            entries,
            [kept],
            totals,
        )
        assert _status(erp) == "OPEN"
        _books(erp, state, REVERSAL)

    answer = outsider.post(
        f"{state['connection']}/flows/daily_totals/again",
        data={"csrf_token": road.csrf(outsider)},
    )
    assert answer.status_code == 403, answer.status_code
    assert answer.headers.get("X-Error-Code") != "csrf_failed"
    nothing_moved()

    said = kind_of(RefusedBooking.__table__)
    assert said is not None
    spec = kind(said.code).kind.declared.spec
    with (
        pytest.raises(ActionForbidden, match="^book_again$"),
        erp.person(road.OUTSIDER) as ctx,
    ):
        run_action(
            ctx,
            spec,
            "book_again",
            str(kept),
            {},
            None,
            key=f"walk:{held.run}:nobody-book",
        )
    nothing_moved()
    with (
        pytest.raises(ForbiddenError, match="You do not have the right"),
        erp.person(road.OUTSIDER) as ctx,
    ):
        carry_out(
            ctx, FiscalPeriod, "close", month, key=f"walk:{held.run}:nobody-close"
        )
    nothing_moved()

    # by who may: the account is set, the line books, then the month closes
    _vat_account(erp, held)
    with erp.acting(*ACCOUNTANT) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", kept, key=f"walk:{held.run}:book")
    assert _unsettled(erp) == []
    _books(erp, state, BOTH)
    _closes(erp, held, state)


def _paused(erp: Company, state: State) -> str | None:
    """Why the list of totals waits for a person; None where it doesn't."""
    from dotmac_integration.planes import checkpoints

    with erp.acting(*ADMIN) as ctx:
        row = ctx.db.get(checkpoints(ctx.tenant_id), UUID(state["checkpoints"][0]))
        code = row.paused_code
    return None if code is None else str(code)


def sender_unconfirmed(erp: Company, held: Held, state: State) -> None:
    """The Sub put back and not yet confirmed there: it serves nothing, and the
    list here only tries again."""
    _read(erp, state, 0, REFUSED_THERE)
    assert _paused(erp, state) is None
    assert _book(erp) == 0
    _books(erp, state, BOTH)
    assert _totals(erp) == [1, 2]


def sender_confirmed(erp: Company, held: Held, state: State) -> None:
    """The Sub confirmed there says a new mark: nothing is applied here until a
    person presses "Confirm it is right" on the connection's page."""
    _read(erp, state, 0, REFUSED_THERE)
    assert _paused(erp, state) == "source_restored"
    assert _book(erp) == 0
    _books(erp, state, BOTH)
    assert _totals(erp) == [1, 2]
    _press(erp, state, "confirm")
    assert _paused(erp, state) is None


def sender_restored(erp: Company, held: Held, state: State) -> None:
    """The Sub has typed the reversal again. Its new total 2 is another one than
    the lost total 2, whose entry stands here: both lines are open. "Book again"
    on the new one puts the day right in one save: the lost one's entry is taken
    out and the new one booked. The balances are the same all along."""
    from dotmac_accounting.models import RefusedBooking

    from tests.scenarios.journey import carry_out

    before = _entries(erp)
    known = {source for source, _ in _receipts(erp)}
    _read(erp, state, 0)
    _book(erp)
    assert _entries(erp) == before
    _books(erp, state, BOTH)
    assert _totals(erp) == [1, 2, 2]
    ((_, line),) = (one for one in _receipts(erp) if one[0] not in known)
    kept = UUID(line)
    waiting = _unsettled(erp)
    assert kept in waiting and len(waiting) == 2, waiting

    with erp.acting(*ACCOUNTANT) as ctx:
        carry_out(
            ctx, RefusedBooking, "book_again", kept, key=f"walk:{held.run}:restored"
        )
    assert _unsettled(erp) == []
    assert len(_entries(erp)) == len(before) + 2, _entries(erp)
    _books(erp, state, BOTH)
    state["totals"] = [1, 2, 2]


def compared(erp: Company, held: Held, state: State) -> None:
    """ "Compared and ready": pressed once both lists were read to their end."""
    _figures_come(erp, state)
    _press(erp, state, "compared")
    _reconciled(erp)
    _press_close(erp, held)
    assert _status(erp) == "SOFT_CLOSED"
    assert _totals(erp) == state["totals"]
    _books(erp, state, BOTH)


PHASES = {
    one.__name__: one
    for one in (
        books,
        connection,
        transfer,
        again,
        interrupted_transfer,
        reversal_first,
        lost_answer,
        restored_waits,
        confirm_restore,
        unauthorised,
        sender_unconfirmed,
        sender_confirmed,
        sender_restored,
        compared,
        wrong_vat_account,
        owed_differs,
        after_close,
        late_totals,
        remember,
        as_before,
        close,
        interrupted_close,
        refused_sender,
    )
}


def main(phase: str, path: str) -> None:
    file = Path(path)
    state: State = json.loads(file.read_text())
    if phase == "make":
        state["link"] = road.first_administrator(
            "tests.scenarios.reference_erp:assembly"
        )
    else:
        here = road.Installation(state, main_app())
        held = Held(ids=state["ids"])
        held.run = state.setdefault("run", held.run)
        try:
            if phase == "books":
                admin, erp = move_in(
                    here, state["link"], ("head_of_finance", "accountant")
                )
                state["cookies"] = dict(admin.cookies)
            else:
                erp = Company(here)
            PHASES[phase](erp, held, state)
        finally:
            here.running.__exit__(None, None, None)
    file.write_text(json.dumps(state))


if __name__ == "__main__":
    main(*sys.argv[1:])
