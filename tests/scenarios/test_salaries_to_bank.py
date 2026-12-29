"""A month's salaries for two people, through the bank file: agreed pay, the run
proposed, approved and posted, the account numbers entered and approved, one
file, its download, and the bank's answer.

One person with the rights does all of it: a second person is never compulsory,
only a setting. The second case switches it on.

Stand-ins: the bank's answer about each name (`name_check`). The layout is made
by a hired administrator, the file taken by a hired head of finance, and the
payroll reports read by a hired payroll officer.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking import takes
from dotmac_banking.filelines import BANK_FILE_LINES
from dotmac_banking.models import BankFile
from dotmac_durable_timers import list_runs
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import ALREADY_DONE
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import write_secret
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.money import Currency
from dotmac_kernel.report_declarations import ReportShape, Total
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import service
from dotmac_payroll import settings as payroll_settings
from dotmac_payroll.contracts import PayComponentInput
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.records import PayPart, Payslip
from dotmac_payroll.settlement_books import part_returned
from dotmac_reporting import layouts
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, run_report
from sqlalchemy import select

from tests.scenarios import pay_structure
from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.name_check import app_key, name_check
from tests.scenarios.people import Cast, balance, reached_at, sees
from tests.scenarios.roles import (
    BANK_CONFIRMER,
    BANK_FILE_MAKER,
    HR,
    LAYOUT_MAKER,
    PAY_ACCOUNT_APPROVER,
    PAY_ACCOUNT_CLERK,
    PAY_APPROVER,
    PAY_MAKER,
    PAY_POSTER,
    PAY_SETUP,
    SETUP,
    TREASURY,
    of,
)
from tests.scenarios.test_new_employee import _ACCOUNTS, _account, _last_day

__all__ = ["app_key"]

SALARIES = (Decimal("100000.00"), Decimal("80000.00"))


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


#: The one person who runs the salaries.
PAY_OFFICER = of(
    PAY_ACCOUNT_CLERK,
    PAY_ACCOUNT_APPROVER,
    BANK_FILE_MAKER,
    BANK_CONFIRMER,
    LAYOUT_MAKER,
    HR,
    PAY_SETUP,
    TREASURY,
    PAY_MAKER,
    PAY_APPROVER,
    PAY_POSTER,
)


@pytest.mark.journey("E60")
@pytest.mark.journey("E26", part=True)
def test_a_second_person_is_off_until_switched_on() -> None:
    """Fails until payroll's two defaults are off: see its settings.py."""
    on = [
        spec.key
        for spec in (payroll_settings.SECOND_PERSON, payroll_settings.SECOND_ACCOUNT)
        if spec.default
    ]
    assert not on, (
        f"payroll (packages/dotmac-payroll/src/dotmac_payroll/settings.py) asks "
        f"for a second person without being switched on: {on}"
    )


def _switch(ctx, on: bool) -> None:  # type: ignore[no-untyped-def]
    for spec in (payroll_settings.SECOND_PERSON, payroll_settings.SECOND_ACCOUNT):
        upsert_by_key(
            ctx.db,
            payroll_settings.DOMAIN,
            spec.key,
            "true" if on else "false",
            tenant_id=ctx.tenant_id,
        )


@pytest.mark.journey("E60")
@pytest.mark.journey("E24")
@pytest.mark.journey("E26", part=True)
def test_a_month_of_salaries_leaves_by_one_bank_file(cast: Cast, app_key: None) -> None:
    _month(cast, second=False)


def _month(cast: Cast, second: bool, returned: bool = False) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    first = today.replace(day=1)
    people = [cast.person(f"employee {n}") for n in (1, 2)]

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = str(_account(ctx, held, name, code, group))
        bank = str(_account(ctx, held, "bank", "1010", "asset"))
        upsert_by_key(
            ctx.db,
            SettingDomain("banking"),
            "bank_file_needs_name_check",
            "true",
            tenant_id=ctx.tenant_id,
        )
        _switch(ctx, second)
    #: who approves and posts: the same person, unless the company wants two
    other = "second officer" if second else "pay officer"

    for n, person in enumerate(people, 1):
        with cast.staff("pay officer", PAY_OFFICER) as ctx:
            make(
                ctx,
                held,
                f"{key}:employee:{n}",
                f"employee{n}",
                "employee",
                given={
                    "contact": reached_at(ctx, person),
                    "use_them": "on",
                    "joined_on": first.isoformat(),
                },
            )

    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        component = service.create_pay_component(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=PayComponentInput(
                component_code="BASIC",
                name="Basic salary",
                kind="earning",
                expense_account_ref=_ACCOUNTS["salaries"][0],
                liability_account_ref=None,
                liability_destination_ref=None,
            ),
        )
        structure = service.create_pay_structure(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code="STAFF",
            name="Staff",
            currency=Currency("NGN", 2),
        )
        pay_structure.publish(
            ctx,
            structure.id,
            first,
            _ACCOUNTS["salaries_owed"][0],
            (component.id,),
        )
    for n, (person, salary) in enumerate(zip(people, SALARIES, strict=True), 1):
        with cast.staff("pay officer", PAY_OFFICER) as ctx:
            make(
                ctx,
                held,
                f"{key}:agreement:{n}",
                f"agreement{n}",
                "pay_agreement",
                given={
                    "paid_person": str(person),
                    "pay_component": "BASIC",
                    "amount": str(salary),
                    "from_day": first.isoformat(),
                },
            )
            pay_structure.assign(ctx, person, first)
        account_to_pay(cast, held, key, person, n, other, second=second)

    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )
    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "payroll_run",
            given={
                "run_name": f"Salaries {held.run[:8]}",
                "first_day_paid": first.isoformat(),
                "last_day_paid": _last_day(first).isoformat(),
                "pay_currency": "NGN",
            },
        )
    run = UUID(held.ids["run"])

    def run_step(who: str, action: str, suffix: str = "") -> None:
        with cast.staff(who, PAY_OFFICER) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                action,
                run,
                key=f"{key}:{action}{suffix}",
            )

    if second:
        # the module's refusal
        with pytest.raises(ConflictError, match="payroll run creator cannot approve"):
            run_step("pay officer", "approve", ":own")
    run_step(other, "approve")
    run_step("pay officer", "post")

    # one file of both, each name checked at the bank
    file_id = leaves_by_file(
        cast,
        held,
        key,
        {f"000000000{n}": f"Walk Person {n}" for n in (1, 2)},
    )

    if returned:
        _one_comes_back(cast, held, key, file_id, run, bank)
        return

    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        carry_out(
            ctx,
            BankFile,
            "paid_all",
            file_id,
            key=f"{key}:paid",
            values={
                "paid_on": company_day(ctx.db, ctx.tenant_id, ctx.now).isoformat(),
                "reference": "walk",
            },
        )

    # at the end: nothing is owed, the money left once, the run is finished
    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        assert balance(ctx, held.ids["salaries"]) == sum(SALARIES)
        assert balance(ctx, held.ids["salaries_owed"]) == 0, "pay is still owed"
        assert balance(ctx, bank) == -sum(SALARIES)
        assert ctx.db.get(PayrollRun, run).status == "finalized"

    # the payroll reports: by component, by department, and month by month
    with cast.acting("payroll reader", "payroll") as ctx:
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        offered = {item.code: item.shape for item in reports_for(viewer)}
        trend = ReportShape(
            "payroll.deduction_lines",
            group_by=("period_start",),
            totals=(Total("amount"),),
        )
        shapes = [
            offered["payroll.by_component"],
            offered["payroll.by_department"],
            trend,
        ]
        for shape in shapes:
            figures = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=shape,
                now=datetime.now(UTC),
                period=(first, _last_day(first)),
            )
            said = sum(Decimal(row[-1]) for row in figures.rows)
            assert said == sum(SALARIES), (shape.group_by, figures.rows)

    # each person reads their own payslip and nobody else's
    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        slips = {
            str(slip.employee_ref): str(slip.id)
            for slip in ctx.db.scalars(
                select(Payslip).where(Payslip.tenant_id == ctx.tenant_id)
            )
        }
    for person, another in zip(people, reversed(people), strict=True):
        with cast.outside("own", person) as ctx:
            sees(ctx, "payslip", slips[str(person)])
            with pytest.raises(AssertionError):
                sees(ctx, "payslip", slips[str(another)])


def account_to_pay(
    cast: Cast,
    held: Held,
    key: str,
    person: UUID,
    n: int,
    approver: str,
    *,
    second: bool = False,
) -> None:
    """The salary account of one person, number entered and approved."""
    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        record = make(
            ctx,
            held,
            f"{key}:account:{n}",
            f"account{n}",
            "pay_account",
            given={
                "paid_person": str(person),
                "account_name": f"Walk Person {n}",
                "bank_code": "000",
            },
        )
    record = held.ids[f"account{n}"]
    item = kind("pay_account")
    with cast.staff("pay officer", PAY_OFFICER) as ctx:
        write_secret(
            ctx,
            item,
            record,
            "number_secret_sealed",
            f"000000000{n}",
            item.kind.declared.spec.version.read(ctx, record),
        )
    if second:
        # the module's refusal
        # today this ends in ActionFailed: the action lets ConflictError out
        with pytest.raises(ActionRefused) as said:
            _approve_account(cast, "pay officer", record, f"{key}:own:{n}")
        assert said.value.word is not None
        assert said.value.word.default == "Somebody else approves this account."
    _approve_account(cast, approver, record, f"{key}:account:{n}:approve")


def _payer(cast: Cast) -> str:
    """Who checks the names, makes the file and says what the bank did: each
    asks the person's own grant for what is paid."""
    cast.hired("paying officer", "head_of_finance")
    return "paying officer"


def leaves_by_file(
    cast: Cast, held: Held, key: str, holders: Mapping[str, str]
) -> UUID:
    """Every name asked at the bank, one file from ``held.ids["bank"]``, and its
    download in a layout somebody published."""
    with name_check(cast, holders) as answer:
        with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
            carry_out(
                ctx,
                kind("bank_account").model,
                "check_names",
                UUID(held.ids["bank"]),
                key=f"{key}:names",
            )
        answer()
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "bank_file",
            UUID(held.ids["bank"]),
            key=f"{key}:file",
        )
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        file = ctx.db.scalars(
            select(BankFile).where(BankFile.tenant_id == ctx.tenant_id)
        ).one()
        file_id, status = file.id, str(file.status)
        if status == "draft":
            carry_out(ctx, BankFile, "finish", file_id, key=f"{key}:finish")

    # the download, in a layout somebody published
    code = f"walk-{held.run[:8]}"
    with cast.acting("layout maker", "admin") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        columns = [
            {"heading": name, "sources": [{"field": name}]}
            for name in ("payee_name", "bank_code", "account_number", "amount")
        ]
        layouts.save_draft(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            name="Walk bank",
            spec={
                "data": BANK_FILE_LINES.code,
                "name": "Walk bank",
                "file_type": "csv",
                "columns": columns,
            },
        )
        _, seen = layouts.preview(ctx.db, scope=scope, viewer=viewer, code=code)
        layouts.publish(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            previewed=seen,
            now=ctx.now,
        )
    with cast.acting(_payer(cast), "head_of_finance") as ctx:
        given = takes.take_file(
            ctx, file_id, {"layout": f"{code}:1", "accept_warnings": "true"}
        )
        assert given is not None, "no file was given"
    return file_id


def _one_comes_back(
    cast: Cast, held: Held, key: str, file_id: UUID, run: UUID, bank: str
) -> None:
    """The bank pays the first and returns the second: one is still owed, and
    saying "paid" again moves nothing."""
    model = kind("bank_payment").model
    with cast.acting(_payer(cast), "head_of_finance") as ctx:
        first, second = ctx.db.scalars(
            select(model.id).where(model.file_id == file_id).order_by(model.line_number)
        ).all()
        told = {
            "day_paid": company_day(ctx.db, ctx.tenant_id, ctx.now).isoformat(),
            "payment_reference": "walk",
        }
        carry_out(ctx, model, "paid", first, key=f"{key}:one", values=told)
        carry_out(
            ctx,
            model,
            "not_paid",
            second,
            key=f"{key}:two",
            reason="Account closed",
        )
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        owed = balance(ctx, held.ids["salaries_owed"])
        assert abs(owed) in SALARIES, "one salary is not left owing"
        assert -balance(ctx, bank) == sum(SALARIES) - abs(owed)
    # already said: the payment stands there
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        answer = carry_out(ctx, model, "paid", first, key=f"{key}:again", values=told)
    assert answer.outcome == ALREADY_DONE
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        assert balance(ctx, held.ids["salaries_owed"]) == owed, "paid twice"
        assert -balance(ctx, bank) == sum(SALARIES) - abs(owed)

    # P1: the bank sends the paid one back. It is noted coming in once, by
    # banking, which wrote the note going out; payroll writes none of its own.
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        settlement = ctx.db.scalars(
            select(PayPart.settlement_id).where(
                PayPart.tenant_id == ctx.tenant_id,
                PayPart.settlement_id.is_not(None),
            )
        ).one()
        part_returned(ctx, settlement, datetime.now(UTC).date(), "Returned", key)
    with cast.staff(_payer(cast), PAY_OFFICER) as ctx:
        for task, count in (("note_money_out", 1), ("note_money_taken_back", 1)):
            runs = list_runs(ctx.db, tenant_id=ctx.tenant_id, task=f"banking:{task}")
            assert len(runs) == count, task


def _approve_account(cast: Cast, who: str, record: str, key: str) -> None:
    with cast.staff(who, PAY_OFFICER) as ctx:
        carry_out(
            ctx,
            kind("pay_account").model,
            "approve_account",
            UUID(record),
            key=key,
        )
