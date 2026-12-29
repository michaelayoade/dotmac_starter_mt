"""E11: a restored Sub read over the wire, from the held list to the last press
(D-1806, D-2057). The stand-in restates its mark; nothing of the books' side is
stood in. Made-up amounts. Written new, not run.

The press on "Confirm it is right" is made by the function its route calls; the
route itself and "Compared and ready" on the page are tested with the page.
"""

from __future__ import annotations

import socket
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_accounting import control_figures
from dotmac_accounting.models import FiscalPeriod, JournalEntry, RefusedBooking
from dotmac_connector_app_feed.plugin import AppFeedPlugin
from dotmac_integration import ConnectorRegistry, source_marks, tasks
from dotmac_kernel.config import settings
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.money_checks import assert_money_whole
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journals import booked as journal_booked
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER, JOURNAL_POSTER, SETUP
from tests.scenarios.test_totals_pulled import (
    _book_queued,
    _connected,
    _serving,
    _Sub,
    cast,  # noqa: F401 - the fixture
)

_APP = "made_up_sub"


class _Restored(_Sub):
    """The other application, which says its restore mark and can be put back."""

    def __init__(self) -> None:
        super().__init__()
        self.mark, self.end = "one", ""
        self.pages: dict[str, tuple[list, str]] = {}

    def add(self, *items: tuple[str, dict]) -> None:
        after = f"after-{len(self.pages) + 1}"
        self.pages[self.end], self.end = (list(items), after), after

    def restart(self, mark: str, *items: tuple[str, dict]) -> None:
        """Restored: its lists are what it has now, from the start."""
        self.mark, self.pages, self.end = mark, {}, ""
        self.add(*items)

    def page(self, after: str) -> dict:
        items, following = self.pages.get(after, ([], after or None))
        now = datetime.now(UTC)
        return {
            "items": [
                {
                    "id": row_id,
                    "version": 1,
                    "deleted": False,
                    "updated_at": (now + timedelta(microseconds=at)).isoformat(),
                    "record": content,
                }
                for at, (row_id, content) in enumerate(items)
            ],
            "next_cursor": following,
            "has_more": False,
            "horizon": now.isoformat(),
            "fence": "complete",
        }


def _total(number: int, day, amount: str, *documents: str) -> tuple[str, dict]:
    keys = [["revenue_class", "services"]]
    return str(uuid4()), {
        "number": number,
        "owner": "billing",
        "members": [["billing", "posting", one, "book"] for one in documents],
        "day": day.isoformat(),
        "currency": "NGN",
        "lines": [
            ["role:receivable", amount, "0", [], []],
            ["role:revenue", "0", amount, [], keys],
        ],
    }


def _credit(number: int, day, amount: str, *documents: str) -> tuple[str, dict]:
    row_id, content = _total(number, day, amount, *documents)
    content["lines"] = [
        [account, credit, debit, dimensions, keys]
        for account, debit, credit, dimensions, keys in content["lines"]
    ]
    return row_id, content


def _figure_row(
    number: int, day, owed: str, totals: list, moved: list, documents: int
) -> dict:
    """One row of the sender's control figures."""
    body = {
        "number": number,
        "piece": [1, 1],
        "owner": "billing",
        "day": day.isoformat(),
        "receivable_role": "receivable",
        "tax_roles": [],
        "totals": totals,
        "moved": moved,
        "documents": [["billing", "NGN", documents]] if documents else [],
        "owed": [["NGN", owed, "0", 0]],
        "tax": [],
        "without_order": [],
    }
    body["checksum"] = fingerprint_of(body)
    return body


@pytest.mark.journey("E11")
def test_a_restored_sender_is_compared_and_answered(cast: Cast) -> None:  # noqa: F811
    with (
        planted(settings, "environment", "development"),  # plain HTTP to here
        _serving(sub := _Restored()) as where,
    ):
        _walk(cast, sub, where)


def _walk(cast: Cast, sub: _Restored, where: tuple[str, int]) -> None:  # noqa: F811
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    eighth, ninth, tenth, eleventh = (month.replace(day=d) for d in (8, 9, 10, 11))
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        return socket.create_connection(where, timeout)

    registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))
    connection, checkpoint = _connected(cast, registry, held.run)

    class _Sessions:
        @staticmethod
        def transaction():  # type: ignore[no-untyped-def]
            return tenant_session(cast.engine, cast.organisation)

    def read(outcome: str = "read") -> None:
        with planted(tasks, "connector_registry", lambda: registry):
            said = tasks.poll(
                _Sessions(),
                tasks.PollArgs(checkpoint_id=checkpoint),
                SimpleNamespace(tenant_id=cast.organisation),
            )
        assert said["outcome"] == outcome, said
        _book_queued(cast)

    def books(amount: str, open_lines: int) -> dict[Decimal, UUID]:
        with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            assert balance(ctx, held.ids["account:receivable"]) == Decimal(amount)
            assert balance(ctx, held.ids["account:revenue"]) == -Decimal(amount)
            found = ctx.db.scalars(
                select(RefusedBooking).where(
                    RefusedBooking.tenant_id == ctx.tenant_id,
                    RefusedBooking.settled_at.is_(None),
                )
            ).all()
            assert len(found) == open_lines, [line.reason for line in found]
            return {line.amount: line.id for line in found}

    def confirm() -> None:
        with cast.acting("administrator", "admin") as ctx:
            source_marks.confirm(
                ctx.db,
                ctx.tenant_id,
                _APP,
                connection_id=connection,
                actor_party_id=UUID(ctx.actor_id),
                seen=source_marks.waiting_for(ctx.db, ctx.tenant_id, _APP),
            )

    def compared() -> None:
        with cast.acting("administrator", "admin") as ctx:
            source_marks.compared(
                ctx.db,
                ctx.tenant_id,
                _APP,
                actor_party_id=UUID(ctx.actor_id),
                seen=source_marks.compared_wait(ctx.db, ctx.tenant_id, _APP),
            )

    def press(action: str, line: UUID, name: str, **values: str) -> None:
        # the right to post entries; who closes months has not got it
        with cast.staff("poster", JOURNAL_POSTER) as ctx:
            carry_out(
                ctx,
                RefusedBooking,
                action,
                line,
                key=f"{key}:{name}",
                values=values or None,
            )

    def entries() -> set[tuple]:
        with cast.staff("controller", CONTROLLER) as ctx:
            return set(
                ctx.db.execute(
                    select(
                        JournalEntry.number,
                        JournalEntry.posting_date,
                        JournalEntry.total_debit,
                    ).where(
                        JournalEntry.tenant_id == ctx.tenant_id,
                        JournalEntry.posting_date >= month,
                        JournalEntry.posting_date < today.replace(day=1),
                    )
                ).all()
            )

    # 1. three days told and booked
    hundred = _total(1, eighth, "100.00", "w")
    three = _total(2, ninth, "300.00", "a", "b", "c")
    forty = _total(3, tenth, "40.00", "x")
    sub.add(hundred, three, forty)
    read()
    books("440.00", 0)
    # 2. restored: nothing is applied until a person confirms
    two_fifty = _total(2, ninth, "250.00", "a", "b")
    fifty = _total(4, ninth, "50.00", "c")
    sub.restart("two", hundred, two_fifty, forty, fifty)
    read("failed")
    books("440.00", 0)
    confirm()

    # 3. nothing to compare before the lists are read
    with pytest.raises(ConflictError, match="daily_totals of"):
        compared()
    read()
    lines = books("440.00", 3)

    # 4. one press: the lost total goes out, the two that say its documents come in
    with (
        cast.staff("controller", CONTROLLER) as ctx,
        pytest.raises(ActionForbidden),
    ):
        carry_out(
            ctx,
            RefusedBooking,
            "take_out",
            lines[Decimal("300")],
            key=f"{key}:not-allowed",
        )
    assert books("440.00", 3) == lines
    press("book_again", lines[Decimal("250")], "settle")
    books("440.00", 0)
    with cast.staff("accounts", frozenset()) as ctx:
        assert not [
            line
            for check in control_figures.CHECKS
            for line in check.find(ctx.db, ctx.tenant_id)
        ]

    # 5. typed on the 8th while not compared yet: waits
    seven = _total(5, eighth, "7.00", "s")
    sub.add(seven)
    read()
    press("book_again", books("440.00", 1)[Decimal("7")], "seven")
    books("447.00", 0)
    compared()

    # a sale the sender has made since books itself: a credit of 30
    credit = _credit(6, eleventh, "30.00", "v")
    sub.add(credit)
    read()
    books("417.00", 0)

    # 6. one more for the 9th: that day was put right, so it books by itself
    five = _total(7, ninth, "5.00", "t")
    sub.add(five)
    read()
    books("422.00", 0)

    # 7. the month closed with one total waiting: reopened, one press, closed
    with cast.staff("controller", CONTROLLER) as ctx:
        period = UUID(
            str(
                ctx.db.scalars(
                    select(FiscalPeriod.id).where(
                        FiscalPeriod.tenant_id == ctx.tenant_id,
                        FiscalPeriod.start_date <= ninth,
                        FiscalPeriod.end_date >= ninth,
                    )
                ).one()
            )
        )
        # the sender says that was all up to the end of the month
        figure = _figure_row(1, today, "0", [], [], 0)
        del figure["checksum"]
        figure["high"] = {"NGN": 7}
        figure["checksum"] = fingerprint_of(figure)
        control_figures.receive(
            ctx.db,
            SimpleNamespace(
                tenant_id=cast.organisation,
                installation_id=connection,
                payload={
                    "record": figure,
                    "source_application": _APP,
                    "restore": sub.mark,
                },
            ),
        )
        carry_out(ctx, FiscalPeriod, "close", period, key=f"{key}:close")
    closed = entries()
    nine = _total(8, ninth, "9.00", "u")
    sub.add(nine)
    read()
    line = books("422.00", 1)[Decimal("9")]
    assert entries() == closed
    with pytest.raises(ConflictError):
        press("book_again", line, "nine-closed")
    assert entries() == closed
    assert books("422.00", 1)[Decimal("9")] == line
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(
            ctx,
            FiscalPeriod,
            "reopen",
            period,
            key=f"{key}:reopen",
            reason="A total waits",
        )
    press("book_again", line, "nine")
    with pytest.raises(NotFoundError):
        press("book_again", line, "nine-again")
    books("431.00", 0)
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "close", period, key=f"{key}:close-again")
    assert closed <= entries()
    # the month stays closed from here: what comes later is dated in an open one
    closed = entries()

    # 8. restored again: all told again, one with another amount
    other = _total(3, tenth, "45.00", "x")
    sub.restart("three", hundred, two_fifty, other, fifty, seven, credit, five, nine)
    read("failed")
    confirm()
    read()
    line = books("431.00", 2)[Decimal("40")]
    # an ordinary journal on what is owed to us is still refused
    pair = (held.ids["account:receivable"], held.ids["account:revenue"], "5.00")
    with pytest.raises(ConflictError, match="A module keeps this account"):
        journal_booked(
            cast, held, f"{key}:by-hand", "by-hand", today, (pair,), reference="typed"
        )
    # the old 40 out and the new 45 in, both dated in an open month
    press("take_out", line, "last")
    with pytest.raises((ConflictError, NotFoundError)):
        press("take_out", line, "last-again")
    books("436.00", 0)
    assert entries() == closed

    # 9. the sender's control figures: what it holds now, 9 documents
    def send(*rows: dict) -> None:
        with cast.staff("integrator", frozenset()) as ctx:
            for body in rows:
                control_figures.receive(
                    ctx.db,
                    SimpleNamespace(
                        tenant_id=cast.organisation,
                        installation_id=connection,
                        payload={
                            "record": body,
                            "source_application": _APP,
                            "restore": sub.mark,
                        },
                    ),
                )

    def receivable_found() -> int:
        (check,) = (
            c for c in control_figures.CHECKS if c.code.endswith("receivable_differs")
        )
        with cast.staff("accounts", frozenset()) as ctx:
            return len(check.find(ctx.db, ctx.tenant_id))

    now_there = (hundred, two_fifty, other, fifty, seven, credit, five, nine)
    keys = [["revenue_class", "services"]]
    moved = [
        ["billing", "NGN", "role:receivable", [], 9, "466.00", "30.00"],
        ["billing", "NGN", "role:revenue", keys, 9, "30.00", "466.00"],
    ]
    send(
        _figure_row(1, today, "0", [], [], 0),
        _figure_row(2, today, "436.00", [one for _, one in now_there], moved, 9),
    )
    assert receivable_found() == 0
    with cast.staff("controller", CONTROLLER) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1})
    send(_figure_row(3, today, "446.00", [], [], 0))
    assert receivable_found() == 1
