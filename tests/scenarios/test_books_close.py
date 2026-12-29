"""M3, transaction to books: a month with a booked journal closes with and
without approval, is reopened and locked, and does not close over a daily total
that is missing. Each step is the command its page presses, by a real person.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextvars import copy_context
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Thread
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_accounting import (
    approvals_link,
    control_figures,
    money_checks,
    month_approval,
    month_end,
    total_vat,
)
from dotmac_accounting.models import (
    FiscalPeriod,
    PeriodEvent,
    ReceivedTotal,
)
from dotmac_accounting.posting_settings import (
    MONTH_CLOSE_APPROVAL,
    MONTH_TOTALS_CONTROL,
    MONTH_VAT_CONTROL,
)
from dotmac_accounting.totals_flow import TotalArgs, book_total, queue_total
from dotmac_approvals.delegations import create_delegation
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.lists import ITEM_LIST
from dotmac_approvals.processes import get_settings, set_settings
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.money_checks import MoneyTotal
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios import approvals_page
from tests.scenarios.books import closing_day, open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER, SETUP

#: Three people of one role: who asks, who approves, who presses.
ASKS = ("month asker", "head_of_finance")
APPROVES = ("month approver", "head_of_finance")
PRESSES = ("month presser", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _month_end() -> date:
    return (closing_day().replace(day=28) + timedelta(days=4)).replace(
        day=1
    ) - timedelta(days=1)


def _books(cast: Cast, held: Held, key: str) -> UUID:
    """The books open, one journal posted last month; that month's id."""
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        held.ids["cost"] = open_account(ctx, held, "expense", "cost")
        held.ids["owed"] = open_account(ctx, held, "accrued", "owed")
    booked(
        cast,
        held,
        f"{key}:accrual",
        "accrual",
        closing_day(),
        ((held.ids["cost"], held.ids["owed"], "50.00"),),
    )
    with cast.staff("controller", CONTROLLER) as ctx:
        assert balance(ctx, held.ids["cost"]) == Decimal("50.00")
        return UUID(
            str(
                ctx.db.scalars(
                    select(FiscalPeriod.id).where(
                        FiscalPeriod.tenant_id == ctx.tenant_id,
                        FiscalPeriod.start_date <= closing_day(),
                        FiscalPeriod.end_date >= closing_day(),
                    )
                ).one()
            )
        )


def _set(cast: Cast, spec, value: str) -> None:  # type: ignore[no-untyped-def]
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)


def _do(cast: Cast, who: tuple[str, str], month: UUID, action: str, key: str, **more):  # type: ignore[no-untyped-def]
    with cast.app_key(), cast.acting(*who) as ctx:
        carry_out(ctx, FiscalPeriod, action, month, key=key, **more)


def _status(cast: Cast, month: UUID) -> str:
    with cast.staff("controller", CONTROLLER) as ctx:
        status = ctx.db.get(FiscalPeriod, month).status
    return str(getattr(status, "value", status))


def _events(cast: Cast, month: UUID, kind: str) -> list[str]:
    with cast.staff("controller", CONTROLLER) as ctx:
        return [
            str(found or "")
            for found in ctx.db.scalars(
                select(PeriodEvent.approval_reference)
                .where(PeriodEvent.period_id == month, PeriodEvent.event_kind == kind)
                .order_by(PeriodEvent.occurred_at)
            )
        ]


def test_closed_reopened_and_locked_without_approval(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"
    assert _events(cast, month, "soft_close") == [""]
    _do(cast, PRESSES, month, "reopen", f"{key}:reopen", reason="One was missed")
    assert _status(cast, month) == "REOPENED"
    _do(cast, PRESSES, month, "close", f"{key}:again")
    _do(cast, PRESSES, month, "lock", f"{key}:lock")
    assert _status(cast, month) == "LOCKED"


def test_closed_reopened_and_locked_with_another_persons_approval(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    for who in (ASKS, APPROVES, PRESSES):
        cast.hired(*who)
    _set(cast, MONTH_CLOSE_APPROVAL, "true")
    with pytest.raises(ConflictError, match="Ask for approval first"):
        _do(cast, PRESSES, month, "close", f"{key}:early")
    for act, after in (("close", "SOFT_CLOSED"), ("reopen", "REOPENED")):
        _asked_and_approved(cast, month, act, key)
        # whoever approved does not press it
        with pytest.raises(ConflictError, match="you approved it"):
            _do(cast, APPROVES, month, act, f"{key}:{act}:own", **_why(act))
        _do(cast, PRESSES, month, act, f"{key}:{act}", **_why(act))
        assert _status(cast, month) == after
        (said,) = _events(cast, month, "soft_close" if act == "close" else act)
        assert said.startswith("approval:")
    _asked_and_approved(cast, month, "close", f"{key}:second")
    _do(cast, PRESSES, month, "close", f"{key}:again")
    _asked_and_approved(cast, month, "lock", key)
    _do(cast, PRESSES, month, "lock", f"{key}:lock")
    assert _status(cast, month) == "LOCKED"


def _why(act: str) -> dict[str, str]:
    return {"reason": "One was missed"} if act == "reopen" else {}


def _asked_and_approved(cast: Cast, month: UUID, act: str, key: str) -> None:
    _do(cast, ASKS, month, f"ask_{act}", f"{key}:ask:{act}", **_why(act))
    run = UUID(_events(cast, month, f"ask_{act}")[-1])
    # nobody approves what they asked themselves
    with pytest.raises(ActionRefused) as said, cast.acting(*ASKS) as ctx:
        approvals_page.approve(ctx, run, key=f"{key}:self:{act}")
    assert said.value.reason == "approvals.refused.not_yours"
    with cast.acting(*APPROVES) as ctx:
        approvals_page.approve(ctx, run, key=f"{key}:approve:{act}")


def _a_total(cast: Cast, sender: UUID, number: int = 1) -> tuple[dict, SimpleNamespace]:
    content = {
        "number": number,
        "owner": "billing",
        "document": ["daily_total", str(uuid4())],
        "members": ["one"],
        "day": closing_day().isoformat(),
        "currency": "NGN",
        "lines": [
            ["role:receivable", "200.00", "0", [], []],
            ["role:revenue", "0", "200.00", [], [["revenue_class", "services"]]],
        ],
    }
    record = SimpleNamespace(
        tenant_id=cast.organisation,
        installation_id=sender,
        payload={
            "id": str(uuid4()),
            "record": content,
            "source_application": "sub",
        },
    )
    return content, record


def _book(cast: Cast, content: dict) -> None:
    with (
        job_run("accounting:book_daily_total"),
        tenant_session(cast.engine, cast.organisation) as db,
    ):
        book_total(
            db,
            TotalArgs(content=content),
            SimpleNamespace(tenant_id=cast.organisation),
        )


def _total_arrives(cast: Cast) -> None:
    """One total arrives and is booked; no control figure says that was all."""
    content, record = _a_total(cast, uuid4())
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, content)


def test_a_missing_total_stops_the_close_unless_a_reason_is_allowed(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    _total_arrives(cast)
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:stopped")
    _set(cast, MONTH_TOTALS_CONTROL, "reason")
    with pytest.raises(ConflictError, match="Say why"):
        _do(cast, PRESSES, month, "close", f"{key}:unsaid")
    _do(
        cast,
        PRESSES,
        month,
        "close",
        f"{key}:said",
        values={"open_reason": "The sender's figure is late"},
    )
    assert _status(cast, month) == "SOFT_CLOSED"


def _with_approval(cast: Cast) -> tuple[Held, str, UUID]:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    for who in (ASKS, APPROVES, PRESSES):
        cast.hired(*who)
    _set(cast, MONTH_CLOSE_APPROVAL, "true")
    return held, key, month


def _ask_run(cast: Cast, month: UUID, act: str, key: str, **more) -> UUID:  # type: ignore[no-untyped-def]
    _do(cast, ASKS, month, f"ask_{act}", key, **more)
    return UUID(_events(cast, month, f"ask_{act}")[-1])


def _approved(cast: Cast, who: tuple[str, str], run: UUID, key: str) -> None:
    with cast.acting(*who) as ctx:
        approvals_page.approve(ctx, run, key=key)


def _moved(cast: Cast, month: UUID, act: str, key: str) -> None:
    _asked_and_approved(cast, month, act, key)
    _do(cast, PRESSES, month, act, f"{key}:{act}", **_why(act))


def test_an_approval_does_not_outlive_a_reopening(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _moved(cast, month, "close", f"{key}:1")
    _asked_and_approved(cast, month, "lock", f"{key}:2")
    _moved(cast, month, "reopen", f"{key}:3")
    _moved(cast, month, "close", f"{key}:4")  # no line added
    with pytest.raises(ConflictError, match="ask again"):
        _do(cast, PRESSES, month, "lock", f"{key}:old")
    _moved(cast, month, "lock", f"{key}:5")
    assert _status(cast, month) == "LOCKED"


def _own_approval(cast: Cast, act: str, **changed: bool) -> None:
    with cast.acting("administrator", "admin") as ctx:
        process = approvals_link.PROCESS[act]
        now = get_settings(ctx.db, tenant_id=ctx.tenant_id, declaration=process)
        set_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=process,
            settings=replace(now, **changed),
            changed_by=UUID(ctx.actor_id),
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )


def test_an_approval_that_cant_be_used_is_ended_by_asking_again(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _own_approval(cast, "close", allow_own_approval=True)
    run = _ask_run(cast, month, "close", f"{key}:ask")
    with cast.acting(*ASKS) as ctx:
        run_action(
            ctx,
            ITEM_LIST,
            "approve",
            str(run),
            {"note": "I am the only one here"},
            approvals_page.shown(ctx, run),
            key=f"{key}:own",
        )
    with pytest.raises(ConflictError, match="Whoever asked approved it"):
        _do(cast, PRESSES, month, "close", f"{key}:unusable")
    # own approval off again: `_moved` expects the asker's own vote refused
    _own_approval(cast, "close", allow_own_approval=False)
    _moved(cast, month, "close", f"{key}:again")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_asking_where_approvals_asks_nobody_is_refused(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _own_approval(cast, "close", approval_required=False)
    with pytest.raises(ConflictError, match="asks nobody"):
        _do(cast, ASKS, month, "ask_close", f"{key}:ask")
    assert _events(cast, month, "ask_close") == []
    _set(cast, MONTH_CLOSE_APPROVAL, "false")
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def _explained(cast: Cast, month: UUID, act: str) -> tuple[tuple[str, str], ...]:
    with cast.acting(*APPROVES) as ctx:
        explain = approvals_link._explain(act)
        return explain(ctx.db, ctx.tenant_id, str(month))


def test_the_reason_approved_is_the_reason_kept(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _moved(cast, month, "close", f"{key}:1")
    run = _ask_run(cast, month, "reopen", f"{key}:ask", reason="A receipt is missing")
    _ask_run(cast, month, "lock", f"{key}:lock", values={"open_reason": "Other"})
    assert _explained(cast, month, "reopen") == (("Why", "A receipt is missing"),)
    with cast.acting(*PRESSES) as ctx:
        asked = month_approval.form_reason(ctx.db, ctx.tenant_id, month, "reopen")
    assert asked == "A receipt is missing"
    _approved(cast, APPROVES, run, f"{key}:yes")
    with pytest.raises(ConflictError, match="another reason"):
        _do(cast, PRESSES, month, "reopen", f"{key}:other", reason="Something else")
    _do(
        cast,
        PRESSES,
        month,
        "reopen",
        f"{key}:same",
        reason="A receipt is missing",
    )
    assert _status(cast, month) == "REOPENED"


def test_the_approver_reads_counts_and_no_amounts(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _total_arrives(cast)
    _ask_run(cast, month, "close", f"{key}:ask")
    assert _explained(cast, month, "close") == (
        ("Open", "Daily totals that differ or are missing: 1 line(s)"),
    )


def _tax_total(monkeypatch: pytest.MonkeyPatch, held: Held, amount: str) -> None:
    """A module's tax total of ``amount``, owed on the account the books hold 50
    on: read by the comparison itself."""
    made = MoneyTotal(
        code="made.up",
        number=9,
        module="accounting",
        sql=(
            f"SELECT 'NGN' AS currency, '{held.ids['owed']}' AS account, "
            f"CAST({amount} AS numeric) AS total"
        ),
        credit=True,
        tax=True,
    )
    for where in (money_checks, month_end):
        monkeypatch.setattr(where, "money_totals", lambda: (made,))


def test_an_amount_that_changes_ends_the_approval(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held, key, month = _with_approval(cast)
    _set(cast, MONTH_VAT_CONTROL, "reason")
    _tax_total(monkeypatch, held, "7550")
    said = {"open_reason": "Looked into next month"}
    run = _ask_run(cast, month, "close", f"{key}:ask", values=said)
    shown = _explained(cast, month, "close")
    _approved(cast, APPROVES, run, f"{key}:yes")
    _tax_total(monkeypatch, held, "15050")
    # the approver's words hold no amount, so they read the same
    assert _explained(cast, month, "close") == shown
    with pytest.raises(ConflictError):
        _do(cast, PRESSES, month, "close", f"{key}:close", values=said)
    assert _status(cast, month) == "OPEN"


def _two_taxes(
    monkeypatch: pytest.MonkeyPatch, held: Held, owed: str, cost: str
) -> None:
    """One tax total over two accounts, so two lines of one name and currency."""
    made = MoneyTotal(
        code="made.up",
        number=9,
        module="accounting",
        sql=(
            f"SELECT 'NGN' AS currency, '{held.ids['owed']}' AS account, "
            f"CAST({owed} AS numeric) AS total UNION ALL "
            f"SELECT 'NGN', '{held.ids['cost']}', CAST({cost} AS numeric)"
        ),
        credit=True,
        tax=True,
    )
    for where in (money_checks, month_end):
        monkeypatch.setattr(where, "money_totals", lambda: (made,))


def test_the_approval_holds_the_difference_and_not_its_words(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)

    def digest() -> str:
        with cast.staff("controller", CONTROLLER) as ctx:
            period = ctx.db.get(FiscalPeriod, month)
            return month_approval.digest(ctx.db, period, "close", "Looked into")

    # the two accounts swap 7,500 and 15,000: the month is asked about anew
    _two_taxes(monkeypatch, held, "7550", "14950")
    first = digest()
    _two_taxes(monkeypatch, held, "15050", "7450")
    assert digest() != first

    def said(words: str) -> None:
        # as the comparison itself makes it: the key holds no running word
        row = money_checks.Keyed(words, None, Decimal("7500"), "sub receivable NGN")
        monkeypatch.setattr(
            month_end,
            "_found",
            lambda db, tenant_id, check: (
                (row,) if check.code == "ledger.figure_receivable_differs" else ()
            ),
        )

    # a new day's figure runs the words on and leaves the difference
    said("receivable NGN since the first row: to 1 June")
    before = digest()
    said("receivable NGN since the first row: to 2 June")
    assert digest() == before


def test_a_days_difference_keeps_both_its_sides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def found(debit: str, credit: str):  # type: ignore[no-untyped-def]
        moved = [["billing", "NGN", "role:revenue", [], 1, debit, credit]]
        row = SimpleNamespace(content={"day": "2026-06-02", "moved": moved})
        monkeypatch.setattr(
            control_figures,
            "_senders",
            lambda db, tenant_id: [SimpleNamespace(rows=[None, row])],
        )
        monkeypatch.setattr(control_figures, "_moving", lambda sender, row: [])
        (said,) = control_figures._movement(None, uuid4())  # type: ignore[arg-type]
        return said

    first, second = found("7500", "0"), found("15000", "7500")
    assert first.amount == second.amount
    assert first.key != second.key


def _delegates(cast: Cast, who: tuple[str, str], to: tuple[str, str]) -> None:
    person = cast.hired(*to)
    with cast.acting(*who) as ctx:
        create_delegation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            created_by=UUID(ctx.actor_id),
            from_person=UUID(ctx.actor_id),
            to_person=person,
            starts_on=ctx.now.date(),
            ends_on=ctx.now.date(),
            permissions=KernelPeople(ctx.db, ctx.tenant_id),
        )


DELEGATE = ("month delegate", "accountant")


def test_a_delegate_votes_and_the_presser_still_may_not(cast: Cast) -> None:
    _, key, month = _with_approval(cast)
    _delegates(cast, PRESSES, DELEGATE)
    run = _ask_run(cast, month, "close", f"{key}:ask")
    _approved(cast, DELEGATE, run, f"{key}:for-presser")
    with pytest.raises(ConflictError, match="you approved it"):
        _do(cast, PRESSES, month, "close", f"{key}:own")
    _do(cast, ASKS, month, "close", f"{key}:other")
    assert _status(cast, month) == "SOFT_CLOSED"


def _figure_arrives(
    cast: Cast,
    sender: UUID,
    day: date,
    totals: tuple[dict, ...] = (),
    high: int = 1,
    number: int = 1,
    application: str | None = None,
) -> None:
    """The sender's one row: nothing more up to ``day``."""
    body = {
        "number": number,
        "piece": [1, 1],
        "owner": "billing",
        "day": day.isoformat(),
        "receivable_role": "receivable",
        "tax_roles": [],
        "totals": list(totals),
        "moved": [],
        "documents": [],
        "owed": [["NGN", "0", "0", 0]],
        "tax": [],
        "without_order": [],
        "high": {"NGN": high},
    }
    body["checksum"] = fingerprint_of(body)
    with cast.staff("integrator", frozenset()) as ctx:
        control_figures.receive(
            ctx.db,
            SimpleNamespace(
                tenant_id=ctx.tenant_id,
                installation_id=sender,
                payload={"record": body, "source_application": application},
            ),
        )


def test_a_total_still_being_booked_stops_the_close(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    content, record = _a_total(cast, sender)
    _figure_arrives(cast, sender, _month_end())
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:early")
    _book(cast, content)
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_a_total_given_up_after_a_restore_does_not_stop_the_close(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    _content, record = _a_total(cast, sender)
    _figure_arrives(cast, sender, _month_end())
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    # stands for a person's answer to "Does it count?"
    with cast.staff("integrator", frozenset()) as ctx:
        row = ctx.db.scalars(
            select(ReceivedTotal).where(ReceivedTotal.sender == str(sender))
        ).one()
        row.counts, row.counts_by = False, "made-up person"
        row.counts_at, row.counts_why = datetime.now(UTC), "typed again by hand"
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_a_total_a_figure_names_and_that_never_came_stops_the_close(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    first, _lost = _a_total(cast, sender, 1)
    second, record = _a_total(cast, sender, 2)
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, second)
    # number 1 was set aside at the intake; number 2 reaches the figure's highest
    _figure_arrives(cast, sender, _month_end(), totals=(first, second), high=2)
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:close")
    assert any("#1 is named" in line for line in _open(cast, month))


def test_a_running_connection_that_sent_nothing_is_asked(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    _running(monkeypatch, closing_day())
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:close")
    assert any("has sent no daily total" in line for line in _open(cast, month))


def test_a_connection_switched_on_after_the_month_asks_nothing(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    _running(monkeypatch, _month_end() + timedelta(days=1))
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def _running(monkeypatch: pytest.MonkeyPatch, since: date) -> None:
    """Stands for a connection with the daily totals on, switched on ``since``."""
    one = str(uuid4())
    monkeypatch.setattr(total_vat, "RUNNING", [lambda db, tenant_id: [(one, since)]])


def test_a_connection_that_sent_only_a_figure_is_asked_for_the_rest(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    _figure_arrives(cast, sender, closing_day().replace(day=1), high=0)
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:early")
    _figure_arrives(cast, sender, _month_end(), high=0, number=2)
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_the_vat_return_asks_for_a_total_a_figure_names_and_that_never_came(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _books(cast, held, key)
    sender = uuid4()
    first, _lost = _a_total(cast, sender, 1)
    second, record = _a_total(cast, sender, 2)
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, second)
    _figure_arrives(cast, sender, _month_end(), totals=(first, second), high=2)
    # number 2's own VAT is dealt with: only the lost one is left to say
    with cast.staff("integrator", frozenset()) as ctx:
        row = ctx.db.scalars(
            select(ReceivedTotal).where(ReceivedTotal.sender == str(sender))
        ).one()
        row.vat_placed, row.held = True, ""
    with cast.staff("controller", CONTROLLER) as ctx:
        said = total_vat.FILING_CHECK.ask(
            ctx.db, ctx.tenant_id, closing_day().replace(day=1), _month_end()
        )
    assert "#1 is named" in said


def _filing(cast: Cast) -> str:
    """What holds the month's VAT return, the successor's own VAT dealt with."""
    with cast.staff("integrator", frozenset()) as ctx:
        for row in ctx.db.scalars(select(ReceivedTotal)):
            row.vat_placed, row.held = True, ""
    with cast.staff("controller", CONTROLLER) as ctx:
        return total_vat.FILING_CHECK.ask(
            ctx.db, ctx.tenant_id, closing_day().replace(day=1), _month_end()
        )


def test_a_replaced_connections_lost_total_stops_neither_month_nor_return(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    old, new = uuid4(), uuid4()
    content, record = _a_total(cast, new)
    # named by the old connection and never read there; booked by the new one
    _figure_arrives(cast, old, closing_day(), totals=(content,), application="sub")
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, content)
    _figure_arrives(cast, new, _month_end(), totals=(content,), application="sub")
    assert _filing(cast) == ""
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_a_replaced_connection_that_sent_no_total_holds_nothing(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    old, new = uuid4(), uuid4()
    start = closing_day().replace(day=1)
    _figure_arrives(cast, old, start, high=0, application="sub")
    _figure_arrives(cast, new, _month_end(), high=0, application="sub")
    assert _filing(cast) == ""
    _do(cast, PRESSES, month, "close", f"{key}:close")
    assert _status(cast, month) == "SOFT_CLOSED"


def test_a_retired_connection_owes_no_later_figure(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    content, record = _a_total(cast, sender)
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, content)
    # its last figure is of the day of the total, before the month ends
    _figure_arrives(cast, sender, closing_day())
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:sending")
    _retired(monkeypatch, sender, closing_day())
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:retired")
    assert any("goes up to" in line for line in _open(cast, month))
    after = _month_after(cast)
    _do(cast, PRESSES, after, "close", f"{key}:later")
    assert _status(cast, after) == "SOFT_CLOSED"


def test_a_retired_connections_figure_reaches_its_last_total(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    for number in (1, 2):
        content, record = _a_total(cast, sender, number)
        with cast.staff("integrator", frozenset()) as ctx:
            queue_total(ctx.db, record)
        _book(cast, content)
    # it stopped before the month; its figure knows of number 1 only
    _figure_arrives(cast, sender, closing_day().replace(day=1) - timedelta(days=1))
    _retired(monkeypatch, sender, closing_day().replace(day=1) - timedelta(days=1))
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:close")
    assert any("came after" in line for line in _open(cast, month))


def _retired(monkeypatch: pytest.MonkeyPatch, sender: UUID, on: date) -> None:
    """Stands for a person retiring the connection on its page, ``on`` that day."""
    monkeypatch.setattr(
        total_vat,
        "ENDED",
        [lambda db, tenant_id, one: (on,) if one == str(sender) else ()],
    )


def _asked_of(cast: Cast, first: date) -> str:
    """What the sending connections still owe for the four weeks from ``first``."""
    with cast.staff("controller", CONTROLLER) as ctx:
        last = first + timedelta(days=27)
        return total_vat._not_all_here(ctx.db, ctx.tenant_id, first, last)


def test_a_connection_retired_after_the_month_still_owes_that_month(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    sender = uuid4()
    content, record = _a_total(cast, sender)
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, content)
    # nothing was read after the month before; it was retired after this one
    start = closing_day().replace(day=1)
    _figure_arrives(cast, sender, start - timedelta(days=1))
    retired = _month_end() + timedelta(days=5)
    _retired(monkeypatch, sender, retired)
    with pytest.raises(ConflictError, match="Daily totals"):
        _do(cast, PRESSES, month, "close", f"{key}:close")
    assert any(retired.isoformat() in line for line in _open(cast, month))
    assert _asked_of(cast, retired + timedelta(days=1)) == ""


def test_a_connection_retired_the_day_after_its_last_figure_owes_that_month(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _books(cast, held, key)
    sender = uuid4()
    content, record = _a_total(cast, sender)
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
    _book(cast, content)
    _figure_arrives(cast, sender, _month_end())
    next_day = _month_end() + timedelta(days=1)
    _retired(monkeypatch, sender, next_day)
    assert "retired" in _asked_of(cast, next_day)


def _open(cast: Cast, month: UUID) -> list[str]:
    with cast.staff("controller", CONTROLLER) as ctx:
        return month_end.open_controls(ctx.db, ctx.db.get(FiscalPeriod, month))


def _month_after(cast: Cast) -> UUID:
    with cast.staff("controller", CONTROLLER) as ctx:
        return UUID(
            str(
                ctx.db.scalars(
                    select(FiscalPeriod.id)
                    .where(
                        FiscalPeriod.tenant_id == ctx.tenant_id,
                        FiscalPeriod.start_date > _month_end(),
                    )
                    .order_by(FiscalPeriod.start_date)
                    .limit(1)
                ).one()
            )
        )


def test_the_tax_check_compares_up_to_the_end_of_the_month(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    # 7,500 short when the month ended, and made good the day after
    _tax_total(monkeypatch, held, "7550")
    booked(
        cast,
        held,
        f"{key}:made-good",
        "accrual",
        _month_end() + timedelta(days=1),
        ((held.ids["cost"], held.ids["owed"], "7500.00"),),
    )
    with pytest.raises(ConflictError, match="VAT register"):
        _do(cast, PRESSES, month, "close", f"{key}:short")


def test_two_presses_at_the_same_moment_close_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    month = _books(cast, held, key)
    cast.hired(*ASKS)
    cast.hired(*PRESSES)
    failed: list[BaseException] = []

    # the second press's session is made here, so its thread swaps nothing
    with cast.app_key(), cast.acting(*PRESSES) as theirs:

        def other() -> None:
            try:
                carry_out(theirs, FiscalPeriod, "close", month, key=f"{key}:second")
            except BaseException as error:  # said by the case, not lost in a thread
                theirs.db.rollback()
                failed.append(error)

        second = Thread(target=copy_context().run, args=(other,))
        with cast.acting(*ASKS) as ctx:
            carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:first")
            second.start()
            second.join(timeout=2)
        second.join(timeout=60)
    assert not second.is_alive() and len(failed) == 1, failed
    assert isinstance(failed[0], ConflictError), failed
    assert len(_events(cast, month, "soft_close")) == 1
