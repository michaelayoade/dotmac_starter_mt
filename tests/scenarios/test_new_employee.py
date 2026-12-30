"""A new employee, from agreement to first payslip: record, contract, agreed
pay, pay setup, then the salary run made and posted by payroll, approved by
HR's manager and paid by the head of finance.

Each step is the command its page presses, with a role of the pack; no page is
driven over HTTP.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.contracts import AccountKind, CreateAccount
from dotmac_accounting.service import create_account
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import change_own, do_own, give_secret, own_version
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_payroll.models import PayrollCalculation, PayrollRun
from dotmac_payroll.records import PayAccount, PayPart, Payslip
from dotmac_people.records import Employee
from dotmac_template_studio.service import (
    create_template,
    create_version,
    publish_version,
)
from sqlalchemy import select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books_hired,
)
from tests.scenarios.hired_staff import (
    HR_MANAGER,
    HR_OFFICER,
    at_own_address,
    employed,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.pay_forms import OFFICER, agree, assign, component, structure
from tests.scenarios.people import Cast, balance, sees

SALARY = Decimal("100000.00")
LETTERS = frozenset(
    {
        "people.employee.read",
        "document_rendering.letters.write",
    }
)
# account codes a pay component and a structure name
_ACCOUNTS = {"salaries": ("6000", "cost"), "salaries_owed": ("2300", "owed")}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E46", "E47")
def test_a_new_employee_is_paid(cast: Cast) -> None:
    _walk(cast, before_the_run=_gives_their_account, after_pay=_payslip_and_letter)


def _gives_their_account(cast: Cast, held: Held, key: str, person: UUID) -> None:
    """Their own salary account, from their own pages; somebody approves it."""
    item = kind("pay_account")
    with cast.outside(OWN, person) as ctx:
        do_own(ctx, kind("payslip"), "add_salary_account")
    with cast.outside(OWN, person) as ctx:
        row = ctx.db.scalars(
            select(PayAccount).where(PayAccount.employee_ref == str(person))
        ).one()
        change_own(
            ctx,
            item,
            row.id,
            {"account_name": "Made-up Newcomer", "bank_code": "000"},
            own_version(row),
        )
        give_secret(ctx, item, row.id, "number_secret_sealed", "0000000001")
    with cast.acting(*HR_MANAGER) as ctx:
        carry_out(ctx, item.model, "approve_account", row.id, key=f"{key}:account:ok")


def _payslip_and_letter(cast: Cast, held: Held, person: UUID) -> None:
    """ "My payslips" shows the pay; a letter is made from the company's template."""
    with cast.outside(OWN, person) as ctx:
        slip = ctx.db.scalars(
            select(Payslip).where(Payslip.employee_ref == str(person))
        ).one()
        sees(ctx, "payslip", slip.id)
        shown = kind("payslip").own_record(ctx, slip.id)
        assert dict(shown.figures)["Net"] == f"{SALARY:,.2f} NGN"
    make_a_letter(cast, held, person)


def make_a_letter(cast: Cast, held: Held, person: UUID) -> None:
    slug = f"walk-{held.run[:8]}"
    with cast.staff("hr", LETTERS) as ctx:
        template = create_template(
            ctx.db,
            ctx.tenant_id,
            slug=slug,
            channel="email",
            context="people.letter",
            name="Made-up letter",
        )
        version = create_version(
            ctx.db,
            ctx.tenant_id,
            template.id,
            subject="Letter",
            body="To {{ name }}.",
            author_party_id=ctx.actor.id,
        )
        publish_version(
            ctx.db,
            ctx.tenant_id,
            template.id,
            version.version,
            actor_party_id=ctx.actor.id,
        )
        found = ctx.db.scalars(
            select(Employee.id).where(Employee.party_id == person)
        ).one()
        held.ids["employee"] = str(found)
        act(
            ctx,
            held,
            f"walk:{held.run}:letter",
            "employee",
            "employee",
            "make_letter",
            values={"template": slug},
        )


def _walk(
    cast: Cast,
    before_the_run: Callable[[Cast, Held, str, UUID], None] | None = None,
    after_pay: Callable[[Cast, Held, UUID], None] | None = None,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    first = today.replace(day=1)
    contract = f"C-{held.run[:8]}"

    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = open_account(ctx, held, name, group, code)
        bank = open_account(ctx, held, "bank", "asset", "1010")

    # 1-2. HR: the record and the contract; the newcomer is invited
    with at_own_address():
        person = employed(
            cast, held, key, "employee", who="newcomer", joined_on=first.isoformat()
        )
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:contract",
            "contract",
            "employment_contract",
            given={
                "employee_id": held.ids["employee"],
                "reference": contract,
                "starts_on": first.isoformat(),
            },
        )

    # 3 and 10. agreed pay, and the structure that uses it
    component(cast, held, key, "BASIC", "earning", expense=_ACCOUNTS["salaries"][0])
    structure(cast, held, key, first, _ACCOUNTS["salaries_owed"][0], "BASIC")
    assign(cast, held, key, person, first)
    agree(cast, held, key, person, "BASIC", str(SALARY), first, contract=contract)

    # the account the money leaves from
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )

    if before_the_run is not None:
        before_the_run(cast, held, key, person)

    # 11. the run: made and posted by payroll, approved by HR's manager
    with cast.acting(*OFFICER) as ctx:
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
    with cast.acting(*OFFICER) as ctx:
        sees(ctx, "payroll_run", run)
        lines = ctx.db.scalars(
            select(PayrollCalculation).where(PayrollCalculation.run_id == run)
        ).all()
        assert [(x.employee_ref, x.net_amount) for x in lines] == [
            (str(person), SALARY)
        ], "the run does not pay exactly the newcomer their agreed pay"
        assert balance(ctx, held.ids["salaries"]) == 0, "booked before approval"
    with cast.acting(*HR_MANAGER) as ctx:
        carry_out(ctx, _model("payroll_run"), "approve", run, key=f"{key}:approve")
    with cast.acting(*OFFICER) as ctx:
        carry_out(ctx, _model("payroll_run"), "post", run, key=f"{key}:post")
    with cast.acting(*HEAD) as ctx:
        assert balance(ctx, held.ids["salaries"]) == SALARY
        assert balance(ctx, held.ids["salaries_owed"]) == -SALARY
        part = ctx.db.scalars(
            select(PayPart.id).where(PayPart.tenant_id == ctx.tenant_id)
        ).one()
        sees(ctx, "pay_part", part)

    # 12. paid by hand
    with cast.acting(*HEAD) as ctx:
        carry_out(
            ctx,
            _model("pay_part"),
            "hand",
            part,
            key=f"{key}:paid",
            values={
                "paid_from": held.ids["bank"],
                "paid_day": today.isoformat(),
                "reference": "walk",
            },
        )

    # at the end: nothing is owed, the run is finished, the money is whole
    with cast.acting(*HEAD) as ctx:
        assert balance(ctx, held.ids["salaries_owed"]) == 0, "the pay is still owed"
        assert balance(ctx, bank) == -SALARY
        assert ctx.db.get(PayrollRun, run).status == "finalized"
        assert_money_whole(
            ctx.db,
            ctx.tenant_id,
            expected={1, 2, 9, "payroll.payment_unbooked_or_unequal"},
        )
    if after_pay is not None:
        after_pay(cast, held, person)


def _account(ctx, held: Held, name: str, code: str, group: str) -> UUID:  # type: ignore[no-untyped-def]
    from dotmac_accounting.contracts import NormalBalance

    return create_account(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=CreateAccount(
            code=code,
            name=name,
            category_id=UUID(held.ids[f"category:{group}"]),
            kind=AccountKind.POSTING,
            normal_balance=NormalBalance.CREDIT
            if group == "owed"
            else NormalBalance.DEBIT,
            is_cash=name == "bank",
        ),
    ).id


def _model(code: str) -> type:
    return kind(code).model


def _last_day(first):  # type: ignore[no-untyped-def]
    from calendar import monthrange

    return first.replace(day=monthrange(first.year, first.month)[1])
