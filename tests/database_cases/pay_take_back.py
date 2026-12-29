"""The company the take-back cases stand on: one employee paid 100,000 with
8,000 of pension kept back, this month's run posted and paid by hand, and then
a day of unpaid leave of that month approved. By commands and pages' actions.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_accounting.contracts import SavePostingRules
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payroll import settings as payroll_settings
from dotmac_payroll.books import catalogue_data
from dotmac_payroll.models import PayrollCalculation
from dotmac_payroll.records import Loan, PayTakeBack
from dotmac_people import work
from dotmac_people.records import LeaveRequest
from sqlalchemy import select

from tests.scenarios.books import _NoTaxKeys, open_account, open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.pay_forms import SETUP_PAY, agree, assign, component
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    HR,
    LEAVE_DESK,
    PAY_APPROVER,
    PAY_MAKER,
    PAY_PAYER,
    PAY_POSTER,
    SETUP,
    TREASURY,
    of,
)
from tests.scenarios.test_new_employee import _ACCOUNTS, _account

SALARY = Decimal("100000.00")
PENSION = Decimal("8000.00")
#: What a whole month pays the person.
NET = SALARY - PENSION
OFFICER = of(PAY_MAKER, PAY_APPROVER, PAY_POSTER)
LENDER = frozenset(
    {
        "payroll.loan.read",
        "payroll.loan.change",
        "payroll.loan.approve",
        "payroll.loan.write_off",
    }
)
HR_LEAVE = of(LEAVE_DESK) | {"people.leave.decide", "people.employee.read"}


def month(offset: int = 0) -> tuple[date, date]:
    """(first, last) day of this month, or of the one ``offset`` months on."""
    today = datetime.now(UTC).date()
    year, number = divmod(today.year * 12 + today.month - 1 + offset, 12)
    first = date(year, number + 1, 1)
    return first, first.replace(day=monthrange(year, number + 1)[1])


@dataclass
class Payroll:
    cast: Cast
    held: Held
    key: str
    person: UUID


def _rules(made: Payroll, ctx: ListContext) -> None:
    roles = {
        role: open_account(ctx, made.held, role, group)
        for role, group in (
            ("staff_loans", "asset"),
            ("loan_written_off", "cost"),
            ("overpaid_pay", "owed"),
            ("loan_paid_from", "asset"),
            ("loan_repaid_into", "asset"),
        )
    }
    catalogues = RoleCatalogueRegistry()
    catalogues.register(RoleCatalogue.from_data(catalogue_data()))
    save_posting_rules(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=SavePostingRules("payroll", roles, "case", ctx.actor_id),
        catalogues=catalogues,
        tax_keys=_NoTaxKeys(),
        idempotency_key=f"{made.key}:rules",
        idempotency_expires_at=None,
    )


def _structure(made: Payroll, first: date) -> None:
    """Both lines are less for part of a month."""
    cast, held, key = made.cast, made.held, made.key
    component(cast, held, key, "BASIC", "earning", expense=_ACCOUNTS["salaries"][0])
    component(cast, held, key, "PENSION", "deduction", owed="2320", owed_to="employer")
    with cast.staff("payroll", SETUP_PAY) as ctx:
        make(
            ctx,
            held,
            f"{key}:structure",
            "structure",
            "pay_structure",
            given={"new_code": "STAFF", "new_name": "Staff", "new_currency": "NGN"},
        )
    with cast.staff("payroll", SETUP_PAY) as ctx:
        make(
            ctx,
            held,
            f"{key}:version",
            "version",
            "pay_structure_version",
            given={
                "of_structure": held.ids["structure"],
                "first": first.isoformat(),
                "net_account": _ACCOUNTS["salaries_owed"][0],
                "component": held.ids["component:BASIC"],
                "method": "input",
                "last": "",
                "value": "",
                "bases": "",
                "order": "",
                "prorates": "true",
                "recovery": "false",
                "leave_out": "false",
            },
        )
    with cast.staff("payroll", SETUP_PAY) as ctx:
        carry_out(
            ctx,
            kind("pay_structure_version").model,
            "set_component",
            UUID(held.ids["version"]),
            key=f"{key}:set:PENSION",
            values={
                "component": held.ids["component:PENSION"],
                "method": "input",
                "prorates": "true",
                "recovery": "false",
            },
        )


def paid_month(
    cast: Cast,
    before_run: Callable[[Payroll], None] | None = None,
    pays: Decimal = NET,
    joined: int = 0,
) -> Payroll:
    """This month's pay, posted and paid; taking changed days back is on.
    ``before_run``: what is decided before the run, which then pays less than
    ``pays``. ``joined``: months before this one they started."""
    held = Held()
    made = Payroll(cast, held, f"case:{held.run}", cast.person("employee"))
    first, _ = month()
    started, _ = month(-joined)
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{made.key}:books")
    with cast.staff("setup", SETUP) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = str(_account(ctx, held, name, code, group))
        _account(ctx, held, "pension_owed", "2320", "owed")
        bank = _account(ctx, held, "bank", "1010", "asset")
        _rules(made, ctx)
        for spec, value in (
            (payroll_settings.SECOND_PERSON, "false"),
            (payroll_settings.TAKE_BACK, "true"),
        ):
            upsert_by_key(
                ctx.db,
                payroll_settings.DOMAIN,
                spec.key,
                value,
                tenant_id=ctx.tenant_id,
            )
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{made.key}:employee",
            "employee",
            "employee",
            given={"person": str(made.person), "joined_on": started.isoformat()},
        )
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{made.key}:contract",
            "contract",
            "employment_contract",
            given={
                "employee_id": held.ids["employee"],
                "reference": f"C-{held.run[:8]}",
                "starts_on": started.isoformat(),
            },
        )
    _structure(made, first)
    assign(cast, held, made.key, made.person, first)
    agree(cast, held, made.key, made.person, "BASIC", str(SALARY), first)
    agree(cast, held, made.key, made.person, "PENSION", str(PENSION), first)
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{made.key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": str(bank)},
        )
    if before_run is not None:
        before_run(made)
    run = proposed_run(made, "paid", 0)
    if before_run is None:
        assert nets(made, run) == [pays]
    else:
        assert nets(made, run)[0] < pays
    for step in ("approve", "post"):
        with cast.staff("pay officer", OFFICER) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                step,
                run,
                key=f"{made.key}:paid:{step}",
            )
    with cast.staff("pay payer", of(PAY_PAYER)) as ctx:
        from dotmac_payroll.records import PayPart

        part = ctx.db.scalars(
            select(PayPart.id).where(PayPart.tenant_id == ctx.tenant_id)
        ).one()
        carry_out(
            ctx,
            kind("pay_part").model,
            "hand",
            part,
            key=f"{made.key}:hand",
            values={
                "paid_from": held.ids["bank"],
                "paid_day": datetime.now(UTC).date().isoformat(),
                "reference": "case",
            },
        )
    return made


def proposed_run(made: Payroll, name: str, offset: int) -> UUID:
    """ "New salary run" for this month, or one ``offset`` months on. Proposing
    one also drafts the take-backs that are due."""
    first, last = month(offset)
    with made.cast.staff("pay officer", OFFICER) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:run:{name}",
            f"run:{name}",
            "payroll_run",
            given={
                "run_name": f"Salaries {name} {made.held.run[:8]}",
                "first_day_paid": first.isoformat(),
                "last_day_paid": last.isoformat(),
                "pay_currency": "NGN",
            },
        )
    return UUID(made.held.ids[f"run:{name}"])


def cancel_run(made: Payroll, run: UUID) -> None:
    with made.cast.staff("pay officer", OFFICER) as ctx:
        carry_out(
            ctx,
            kind("payroll_run").model,
            "cancel",
            run,
            key=f"{made.key}:cancel:{run}",
            reason="Made-up reason",
        )


def nets(made: Payroll, run: UUID) -> list[Decimal]:
    with made.cast.staff("pay officer", OFFICER) as ctx:
        return [
            Decimal(x)
            for x in ctx.db.scalars(
                select(PayrollCalculation.net_amount).where(
                    PayrollCalculation.run_id == run
                )
            )
        ]


def unpaid_day(made: Payroll) -> UUID:
    """A day of unpaid leave of the paid month, asked and approved after pay."""
    first, _ = month()
    day = first
    while day.weekday() > 4:
        day += timedelta(days=1)
    with made.cast.staff("hr", of(LEAVE_DESK)) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:leave_type",
            "leave_type",
            "leave_type",
            given={
                "code": f"UL{made.held.run[:5]}",
                "name": "Unpaid leave",
                "unpaid": "true",
            },
        )
    with made.cast.staff("employee", frozenset()) as ctx:
        row = work.ask_leave(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=made.person,
            employee_id=UUID(made.held.ids["employee"]),
            leave_type_id=UUID(made.held.ids["leave_type"]),
            first=day,
            last=day,
        )
        leave = row.id
    with made.cast.staff("hr", of(LEAVE_DESK)) as ctx:
        carry_out(ctx, LeaveRequest, "approve", leave, key=f"{made.key}:leave")
    return leave


def cancel_leave(made: Payroll, name: str, leave: UUID) -> None:
    """HR takes approved leave back. ``name``: who holds the company's every
    right (the leave's rule asks the database)."""
    with made.cast.staff(name, HR_LEAVE) as ctx:
        carry_out(ctx, LeaveRequest, "cancel", leave, key=f"{made.key}:leave:cancel")


def take_back(made: Payroll) -> tuple[UUID, Decimal, str]:
    """The one take-back: (loan, principal, status)."""
    with made.cast.staff("lender", LENDER) as ctx:
        loan = ctx.db.scalars(
            select(Loan).where(
                Loan.tenant_id == ctx.tenant_id,
                Loan.id.in_(
                    select(PayTakeBack.loan_id).where(
                        PayTakeBack.tenant_id == ctx.tenant_id
                    )
                ),
            )
        ).one()
        return loan.id, Decimal(loan.principal), str(loan.status)


def press(
    made: Payroll,
    ctx: ListContext,
    loan: UUID,
    action: str,
    again: str = "",
    **more: Any,
) -> None:
    """One button of the loan's page. ``again``: a second filled form."""
    key = f"{made.key}:{action}:{loan}:{again}"
    carry_out(ctx, Loan, action, loan, key=key, **more)
