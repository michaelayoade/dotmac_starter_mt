"""A salary with a deduction: the run owes the receiver, the statutory payment
pays it from the bank once, and the net salary leaves by bank file with the
account name checked. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankFile
from dotmac_kernel.display import company_day
from dotmac_kernel.money import Currency
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payroll import payment_actions, service
from dotmac_payroll.contracts import PayComponentInput
from sqlalchemy import select

from tests.scenarios import pay_structure
from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast, balance, reached_at
from tests.scenarios.roles import SETUP
from tests.scenarios.test_new_employee import _ACCOUNTS, _account, _last_day
from tests.scenarios.test_salaries_to_bank import (
    PAY_OFFICER,
    _switch,
    account_to_pay,
    leaves_by_file,
)

__all__ = ["app_key"]

PAY, DEDUCTED = Decimal("100000.00"), Decimal("8000.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E58")
def test_a_deduction_is_remitted(cast: Cast, app_key: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = datetime.now(UTC).date().replace(day=1)
    person = cast.person("newcomer")
    officer = PAY_OFFICER | {"payroll.statutory.pay"}
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        for name, (code, group) in _ACCOUNTS.items():
            held.ids[name] = str(_account(ctx, held, name, code, group))
        held.ids["tax_owed"] = str(_account(ctx, held, "tax_owed", "2310", "owed"))
        bank = str(_account(ctx, held, "bank", "1010", "asset"))
    with cast.staff("pay officer", officer) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": first.isoformat(),
            },
        )
    with cast.staff("pay officer", officer) as ctx:
        parts = [
            service.create_pay_component(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=PayComponentInput(
                    component_code=code,
                    name=code,
                    kind=sort,
                    expense_account_ref=expense,
                    liability_account_ref=owed,
                    liability_destination_ref=receiver,
                ),
            )
            for code, sort, expense, owed, receiver in (
                ("BASIC", "earning", _ACCOUNTS["salaries"][0], None, None),
                ("TAX", "deduction", None, "2310", "tax-office"),
            )
        ]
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
            tuple(part.id for part in parts),
        )
    for code, amount in (("BASIC", PAY), ("TAX", DEDUCTED)):
        with cast.staff("pay officer", officer) as ctx:
            make(
                ctx,
                held,
                f"{key}:agreement:{code}",
                f"agreement:{code}",
                "pay_agreement",
                given={
                    "paid_person": str(person),
                    "pay_component": code,
                    "amount": str(amount),
                    "from_day": first.isoformat(),
                },
            )
    with cast.staff("pay officer", officer) as ctx:
        pay_structure.assign(ctx, person, first)
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )
    with cast.staff("pay officer", officer) as ctx:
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
    for step in ("approve", "post"):
        with cast.staff("pay officer", officer) as ctx:
            carry_out(
                ctx,
                kind("payroll_run").model,
                step,
                UUID(held.ids["run"]),
                key=f"{key}:{step}",
            )
    with cast.staff("pay officer", officer) as ctx:
        ((owed, _label),) = payment_actions._owed_choices(ctx)
        make(
            ctx,
            held,
            f"{key}:remit",
            "remit",
            "payroll_payment",
            given={
                "owed": owed,
                "paying": str(DEDUCTED),
                "paid_from": held.ids["bank"],
                "paid_day": ctx.now.date().isoformat(),
                "bank_reference": "walk",
            },
        )
    with cast.staff("pay officer", officer) as ctx:
        assert balance(ctx, held.ids["tax_owed"]) == 0, "the deduction is still owed"
        assert balance(ctx, held.ids["salaries_owed"]) == -(PAY - DEDUCTED)
        assert balance(ctx, bank) == -DEDUCTED
        assert not payment_actions._owed_choices(ctx), "offered to be paid again"

    # the salary itself: the account approved, its name checked, one bank file
    with cast.staff("setup", SETUP) as ctx:
        _switch(ctx, False)
    account_to_pay(cast, held, key, person, 1, "pay officer")
    leaves_by_file(cast, held, key, {"0000000001": "Walk Person 1"})
    with cast.staff("pay officer", officer) as ctx:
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
                "paid_on": company_day(ctx.db, ctx.tenant_id, ctx.now).isoformat(),
                "reference": "walk",
            },
        )
    with cast.staff("pay officer", officer) as ctx:
        assert balance(ctx, held.ids["salaries_owed"]) == 0, "pay is still owed"
        assert balance(ctx, bank) == -PAY
