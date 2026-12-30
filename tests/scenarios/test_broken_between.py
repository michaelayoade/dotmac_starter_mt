"""Money work over several transactions, cut between two of them and inside the
one that books: run again, each obligation once, nothing lost (MF16, the
reading of the 187th, point 3).

Each subject is run once whole. Then, each time in a new company, it is cut
after every transaction, and after every write of one transaction: the first
that books in the ledger, or where none does, the first that changes a money
row. After a cut inside it, that one and no earlier one is undone. The
money checks find nothing, the run is made again to its end, the accounts stand
as after the whole run, and one more run changes no money row
(`money_checks.broken_between`).

A subject's own assertions say "once": one invoice for each period, one
settlement for each payment or part, one run for the month.

Not here, by name: the question that was not answered
(``note_provider_state``), which no walk reaches; a stop between two presses of
the salary run, which is a press not made (each press is broken off in
test_broken_off).

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from itertools import count
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_accounting.models import Account, JournalLine
from dotmac_banking.models import BankFile
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_integration import engine_context
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import (
    assert_money_whole,
    broken_between,
    company_rows,
    money_rows,
)
from dotmac_money_flows.provider_money import (
    AskArgs,
    PlaceArgs,
    book_report,
    provider_payment,
)
from dotmac_payments.models import ProviderReport
from dotmac_payments.provider import provider_ask
from dotmac_payroll.models import PayrollLiabilitySettlement, PayrollRun
from dotmac_payroll.records import PayPart
from dotmac_subscriptions import jobs
from sqlalchemy import func, select, text

from tests.scenarios import people, queued
from tests.scenarios import test_online_payment as online
from tests.scenarios import test_payroll_month as payroll_month
from tests.scenarios import test_salaries_to_bank as salaries
from tests.scenarios.books import ACCOUNTANT, open_account
from tests.scenarios.charging_pressed import charge_services, periods, run_charges
from tests.scenarios.conftest import _own_company
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast
from tests.scenarios.roles import FINANCE
from tests.scenarios.selling import _pay
from tests.scenarios.test_first_payslip import own_address
from tests.test_integration_organisation_pg import _activate, _key

__all__ = ["app_key", "own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def online_key(database: dict[str, str]) -> Iterator[None]:
    """The made-up app key that seals what the provider sends."""
    key = _key("ak-walk")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@contextmanager
def _company(database: dict[str, str]) -> Iterator[Cast]:
    """A new company, as each walk has one of its own."""
    with contextmanager(_own_company)(database) as world:
        made = Cast(world, database)
        try:
            yield made
        finally:
            made.close()


def _read(cast: Cast, what: Callable[[Any], Any]) -> Any:
    with tenant_session(cast.engine, cast.organisation) as db:
        return what(db)


def _balances(cast: Cast, db: Any) -> dict[str, Decimal]:
    """Every ledger account that was booked on, by its code."""
    return dict(
        db.execute(
            select(
                Account.code,
                func.sum(JournalLine.debit_functional - JournalLine.credit_functional),
            )
            .join(Account, Account.id == JournalLine.account_id)
            .where(JournalLine.tenant_id == cast.organisation)
            .group_by(Account.code)
        ).all()
    )


@dataclass
class _Cutting:
    """One run of a subject's work, cut as said."""

    cast: Cast
    after: int = 0
    write: tuple[int, int] | None = None
    stopped: bool = False
    #: Columns not compared by "run once more" (when something was asked).
    stamps: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: The first transaction that changed a money row, and that booked.
    money_at: int = 0
    booked_at: int = 0
    balances: dict[str, Decimal] = field(default_factory=dict)

    def __call__(
        self,
        run: Callable[[Any], object],
        once_more: Callable[[Any], object] | None = None,
    ) -> None:
        """``run(sessions)`` cut, then to its end, then once more (with
        ``once_more`` where one more run needs something first)."""
        company = self.cast.organisation
        base = SimpleNamespace(
            transaction=lambda: tenant_session(self.cast.engine, company)
        )
        rows = partial(_read, self.cast, partial(company_rows, company=company))
        money = partial(_read, self.cast, lambda db: money_rows(db, company))
        unstamped = partial(
            _read,
            self.cast,
            lambda db: money_rows(db, company, without=self.stamps),
        )
        booked = partial(_read, self.cast, partial(_balances, self.cast))
        left = [rows()]
        held = [money()]
        books = [booked()]

        def kept(number: int) -> None:
            left[0] = rows()
            now = money()
            if now != held[0] and not self.money_at:
                self.money_at = number
            held[0] = now
            now_booked = booked()
            if now_booked != books[0] and not self.booked_at:
                self.booked_at = number
            books[0] = now_booked

        self.stopped = broken_between(
            run, base, after=self.after, write=self.write, kept=kept
        )
        if self.stopped:
            if self.write is not None:
                assert rows() == left[0], "more than the cut transaction was undone"
            _read(self.cast, lambda db: assert_money_whole(db, company))
            run(base)
        whole = partial(
            _read,
            self.cast,
            lambda db: assert_money_whole(db, company, expected=(1, 2, 9)),
        )
        whole()
        once = unstamped()
        (once_more or run)(base)
        assert unstamped() == once, "run once more: money rows changed"
        whole()
        self.balances = booked()


def _every_cut(
    database: dict[str, str],
    subject: Callable[[Cast, _Cutting], None],
    *,
    stamps: Mapping[str, tuple[str, ...]] | None = None,
) -> None:
    stamps = stamps or {}
    with _company(database) as cast:
        unbroken = _Cutting(cast, stamps=stamps)
        subject(cast, unbroken)
    assert unbroken.money_at, "no transaction changed money: nothing was proven"
    books = unbroken.booked_at or unbroken.money_at
    for after in count(1):
        with _company(database) as cast:
            cut = _Cutting(cast, after=after, stamps=stamps)
            subject(cast, cut)
        assert cut.balances == unbroken.balances, f"cut after transaction {after}"
        if not cut.stopped:
            break
    assert after > 1, "never cut between two transactions"
    for write in count(1):
        with _company(database) as cast:
            cut = _Cutting(cast, write=(books, write), stamps=stamps)
            subject(cast, cut)
        assert cut.balances == unbroken.balances, f"cut at write {write}"
        if not cut.stopped:
            break
    assert write > 1, "never cut inside that transaction"


@contextmanager
def _transactions_of(module: Any, sessions: Any) -> Iterator[None]:
    """The transactions ``module`` opens are those of ``sessions``."""
    with planted(
        module, "tenant_session", lambda engine, company: sessions.transaction()
    ):
        yield


# the charge run
def _two_to_charge(cast: Cast) -> tuple[Held, Held]:
    """Two customers who paid for a period that no run has charged yet."""
    held, second = Held(), Held()
    key = f"walk:{held.run}"
    ones = ((held, key, None), (second, f"{key}:two", held))
    for one, its, beside in ones:
        invoiced(cast, one, its, "prepaid", charged=False, service=True, beside=beside)
        with cast.acting("money clerk", "receivables_clerk") as ctx:
            _pay(ctx, one, f"{its}:_pay")
    charge_services(cast, held, key)
    return held, second


def _invoices(cast: Cast, held: Held) -> list[Any]:
    return [one.invoice_id for one in periods(cast, held) if one.invoice_id]


def test_the_charge_run_cut(database: dict[str, str], reaches_nobody: None) -> None:
    def subject(cast: Cast, cutting: _Cutting) -> None:
        ones = _two_to_charge(cast)

        def run(sessions: Any) -> None:
            with _transactions_of(people, sessions):
                cast.run_job("subscriptions", "charge_run")

        cutting(run)
        made = [_invoices(cast, one) for one in ones]
        assert [len(x) for x in made] == [1, 1], "not one invoice for each period"
        assert made[0] != made[1]

    _every_cut(database, subject)


def test_one_account_that_fails_stops_no_other(
    cast: Cast, reaches_nobody: None
) -> None:
    ones = _two_to_charge(cast)
    real = jobs.charge_account
    failed: list[UUID] = []

    def fails_once(ctx: Any, account: UUID, *args: Any) -> Any:
        if not failed:
            failed.append(account)
            raise RuntimeError("made up")
        return real(ctx, account, *args)

    with planted(jobs, "charge_account", fails_once):
        done: Any = cast.run_job("subscriptions", "charge_run")
    # what waits is listed
    assert done.counters["failed"] == 1 and "RuntimeError" in done.detail, done
    assert sorted(len(_invoices(cast, one)) for one in ones) == [0, 1]
    run_charges(cast)
    assert [len(_invoices(cast, one)) for one in ones] == [1, 1]


# a payment the provider tells of: asked and kept, then settled by its task
def _settlements(cast: Cast) -> int:
    return _read(
        cast,
        lambda db: db.scalar(
            select(func.count())
            .select_from(ConfirmedSettlement)
            .where(ConfirmedSettlement.tenant_id == cast.organisation)
        ),
    )


def _paid_online(cast: Cast, then: Callable[[], None] | None = None) -> None:
    def once(*_: object) -> None:
        assert _settlements(cast) == 1, "not one settlement for the reference"
        if then is not None:
            then()

    online.paid_online(cast, online._desk_asks, then=lambda *_: once())


def test_a_provider_payment_asked_and_kept_cut(
    database: dict[str, str], online_key: None
) -> None:
    def subject(cast: Cast, cutting: _Cutting) -> None:
        done: list[bool] = []

        def asked(sessions: Any, args: AskArgs, context: Any) -> Any:
            if done:
                return provider_payment(sessions, args, context)
            done.append(True)
            cutting(lambda cut: provider_payment(cut, args, context))
            return "cut and run again"

        with planted(online, "provider_payment", asked):
            _paid_online(cast)

    # each ask says again when it was asked and answered: no amount, state or link
    _every_cut(
        database,
        subject,
        stamps={"mod_payments.payment_intents": ("last_asked_at", "answered_at")},
    )


def _again_queued(cast: Cast, status: str) -> None:
    """The settle runs in ``status`` wait again: ``running`` as a lease that ran
    out does; ``succeeded`` only to run a finished one once more."""
    with tenant_session(cast.engine, cast.organisation) as db:
        db.execute(
            text(
                f"UPDATE {queued.SCHEMA}.task_runs SET status = 'queued' "  # noqa: S608
                "WHERE dedupe_key LIKE 'money_flows.settle%' AND status = :status"
            ),
            {"status": status},
        )


def _settle_waits(cast: Cast) -> int:
    with tenant_session(cast.engine, cast.organisation) as db:
        return db.scalar(
            text(
                f"SELECT count(*) FROM {queued.SCHEMA}.task_runs "  # noqa: S608
                "WHERE dedupe_key LIKE 'money_flows.settle:%' "
                "AND status IN ('queued', 'running')"
            )
        )


def test_a_provider_payment_settled_cut(
    database: dict[str, str], online_key: None
) -> None:
    def subject(cast: Cast, cutting: _Cutting) -> None:
        def run(sessions: Any) -> None:
            if cutting.stopped and not _settlements(cast):
                assert _settle_waits(cast) == 1, "cut, and no settle run waits"
            _again_queued(cast, "running")
            with _transactions_of(queued, sessions):
                queued.run_queued(cast, "money_flows:settle", "money_flows.settle:%")
                queued.run_queued(cast, "money_flows:settled", "money_flows.settled:%")

        def once_more(sessions: Any) -> None:
            _again_queued(cast, "succeeded")
            run(sessions)

        with planted(online, "money_settles", lambda _: cutting(run, once_more)):
            _paid_online(cast)

    _every_cut(database, subject)


def test_a_reported_payment_booked_cut(
    database: dict[str, str], online_key: None
) -> None:
    """Money on a reference nobody asked for: reported, then booked on the
    account a person named (`book_report`)."""

    def subject(cast: Cast, cutting: _Cutting) -> None:
        seen: list[tuple[Any, str, Any]] = []

        def asked(sessions: Any, args: AskArgs, context: Any) -> Any:
            seen.append((sessions, args.reference, context))
            return provider_payment(sessions, args, context)

        def place() -> None:
            sessions, reference, context = seen[0]
            unplaced = f"{reference}-unplaced"
            connection = _read(
                cast,
                lambda db: provider_ask(
                    db, scope=TenantScope(cast.organisation), reference=reference
                ).connection_id,
            )
            with engine_context.running_in_task():
                provider_payment(
                    sessions,
                    AskArgs(
                        reference=unplaced,
                        said_amount=Decimal(TOTAL),
                        said_currency="NGN",
                        said_provider="PAYSTACK",
                        connection_id=connection,
                    ),
                    context,
                )
            with cast.staff("finance", FINANCE) as ctx:
                args = PlaceArgs(
                    report_id=ctx.db.scalars(
                        select(ProviderReport.id).where(
                            ProviderReport.tenant_id == ctx.tenant_id,
                            ProviderReport.external_reference == unplaced,
                        )
                    ).one(),
                    billing_account_id=ctx.db.scalars(
                        select(BillingAccount.id).where(
                            BillingAccount.tenant_id == ctx.tenant_id
                        )
                    ).one(),
                    actor=ctx.actor_id,
                    why="Walk",
                )

            def closed() -> bool:
                return _read(
                    cast,
                    lambda db: db.get(ProviderReport, args.report_id).closed_at
                    is not None,
                )

            def run(cut: Any) -> None:
                try:
                    with engine_context.running_in_task():
                        book_report(cut, args, context)
                except Exception:
                    # a report already ended is not booked again
                    if not closed():
                        raise

            cutting(run)
            assert closed()
            assert _settlements(cast) == 2, "not one settlement for each reference"

        with planted(online, "provider_payment", asked):
            _paid_online(cast, then=place)

    _every_cut(database, subject)


# the salary run: drafted by its job, then paid by one bank file
def test_the_months_salary_run_cut(
    database: dict[str, str], own_address: None, app_key: None
) -> None:
    def subject(cast: Cast, cutting: _Cutting) -> None:
        held = Held()
        key = f"walk:{held.run}"
        address = f"payslip-{held.run[:8]}@example.com"
        real = cast.run_job

        def drafts(*args: Any) -> None:
            def run(sessions: Any) -> None:
                with _transactions_of(people, sessions):
                    real(*args)

            cutting(run)

        cast.run_job = drafts  # type: ignore[method-assign]
        # it asserts itself that there is one run, a draft
        person, run_id = payroll_month._job_drafts(cast, held, key, address)
        cast.run_job = real  # type: ignore[method-assign]
        _paid_by_file(cast, held, key, person, run_id)
        _read(
            cast,
            lambda db: assert_money_whole(
                db,
                cast.organisation,
                expected={1, 2, 9, "payroll.payment_unbooked_or_unequal"},
            ),
        )
        cutting.balances = _read(cast, partial(_balances, cast))

    _every_cut(database, subject)


def _paid_by_file(cast: Cast, held: Held, key: str, person: UUID, run: UUID) -> None:
    month = payroll_month
    month._press_each(
        cast,
        key,
        run,
        (month.OFFICER, "check"),
        (month.HR_MANAGER, "approve"),
        (month.OFFICER, "post"),
    )
    with cast.acting(*ACCOUNTANT) as ctx:
        ledger = open_account(ctx, held, "bank", "asset", "1010")
    with cast.staff("pay officer", salaries.PAY_OFFICER) as ctx:
        salaries._switch(ctx, False)
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger},
        )
    salaries.account_to_pay(cast, held, key, person, 1, "pay officer")
    salaries.leaves_by_file(cast, held, key, {"0000000001": "Walk Person 1"})
    for _ in range(2):
        with cast.staff("pay officer", salaries.PAY_OFFICER) as ctx:
            file_id = ctx.db.scalars(
                select(BankFile.id).where(BankFile.tenant_id == ctx.tenant_id)
            ).one()
            carry_out(
                ctx,
                BankFile,
                "paid_all",
                file_id,
                key=f"{key}:paid",
                values={
                    "paid_on": company_day(
                        ctx.db, ctx.tenant_id, datetime.now(UTC)
                    ).isoformat(),
                    "reference": "walk",
                },
            )
    with cast.staff("pay officer", salaries.PAY_OFFICER) as ctx:
        (runs,) = ctx.db.execute(
            select(func.count())
            .select_from(PayrollRun)
            .where(PayrollRun.tenant_id == ctx.tenant_id)
        ).one()
        assert runs == 1, "not one run for the month"
        parts = ctx.db.scalars(
            select(PayPart).where(PayPart.tenant_id == ctx.tenant_id)
        ).all()
        settled = ctx.db.scalars(
            select(PayrollLiabilitySettlement.id).where(
                PayrollLiabilitySettlement.tenant_id == ctx.tenant_id
            )
        ).all()
        assert parts and sorted(settled) == sorted(x.settlement_id for x in parts)
