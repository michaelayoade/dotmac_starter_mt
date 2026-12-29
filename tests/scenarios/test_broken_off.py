"""A money press broken off after every write leaves nothing, and pressed again
posts once (MF16).

One case a command. Each runs the walk that already gets there and breaks off
that one press (`journey.broken_off`, `money_checks.assert_nothing_left`); the
walk's own assertions follow. In the walks that `play` runs, the steps are run
once each (`journey.run_once`): what `play` asks stays the walk's own case.

Work over several transactions is in test_broken_between.

In the order of the money at risk (the reading of the 183rd, 28 December,
impact/starter-money-checks-2.md), then further presses. Not here, by name: a
payment the provider tells of and the charge and salary runs are jobs of several
transactions (test_broken_between); a provider's dispute or refund has no press
yet (MF02).

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from itertools import count
from typing import Any
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_accounting import commands as accounting_commands
from dotmac_approvals import ApprovalError, registry
from dotmac_banking.models import BankAccount
from dotmac_durable_timers import list_runs
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole, money_rows
from dotmac_payroll import payment_actions
from dotmac_payroll.models import PayrollPayment
from dotmac_payroll.records import PayPart
from sqlalchemy import select

from tests.database_cases import test_supplier_money_undone as undone
from tests.scenarios import journey, quoted, selling, supplying
from tests.scenarios import test_asset_sale as asset_sale
from tests.scenarios import test_bounced_payment as bounced
from tests.scenarios import test_buying as buying
from tests.scenarios import test_cash_advance as cash_advance
from tests.scenarios import test_credit_note as credit_note
from tests.scenarios import test_daily_total_from_sub as daily_total
from tests.scenarios import test_deductions_remitted as deductions
from tests.scenarios import test_equipment_is_installed as equipment
from tests.scenarios import test_expense_claim as expense
from tests.scenarios import test_first_payslip as payslip
from tests.scenarios import test_held_supplier_vat as held_vat_walk
from tests.scenarios import test_journal_in_bulk as journals
from tests.scenarios import test_new_customer as new_customer
from tests.scenarios import test_new_employee as new_employee
from tests.scenarios import test_payment_is_reversed as reversed_payment
from tests.scenarios import test_provider_payout_booked as payout
from tests.scenarios import test_salaries_to_bank as salaries
from tests.scenarios import test_supplier_is_paid as supplier
from tests.scenarios import test_vat_return as vat_return
from tests.scenarios import test_year_is_closed as year
from tests.scenarios.journey import Held, broken_off, run_once
from tests.scenarios.name_check import app_key
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_first_payslip import own_address
from tests.scenarios.test_salaries_to_bank import PAY_OFFICER
from tests.test_integration_organisation_pg import _activate, _key

__all__ = ["app_key", "own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def paid_cast(cast: Cast, database: dict[str, str]) -> Iterator[Cast]:
    """With the made-up app key the online payment seals the provider's by."""
    key = _key("ak-walk-broken-off")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield cast
    sc.clear_app_keys()


_REFUND = "test_an_advance_is_partly_paid_back_and_all_of_it_undone"
_VAT = "test_vat_is_claimed_when_the_bill_is_booked_and_taken_back"


def _action(code: str, action: str) -> Any:
    """``act(ctx, held, key, name, code, action)``."""
    return lambda args, kwargs: args[4:6] == (code, action)


def _step(action: str, model: str = "") -> Any:
    """``carry_out(ctx, model, action, record_id)``."""
    return lambda args, kwargs: args[2] == action and (
        not model or args[1].__name__ == model
    )


@contextmanager
def _in_a_play_walk(module: Any, code: str, action: str) -> Iterator[None]:
    with (
        planted(module, "play", run_once),
        broken_off(module, "act", _action(code, action)),
    ):
        yield


# 1. a payment given back, or bounced
def test_a_payment_is_taken_back(world: World, cast: Cast) -> None:
    with (
        planted(reversed_payment, "play", run_once),
        broken_off(
            reversed_payment,
            "billing",
            lambda args, kwargs: args[1] == "billing.payment.give_back",
        ),
    ):
        reversed_payment.test_a_payment_is_reversed(world, cast)


def test_a_payment_is_bounced(cast: Cast) -> None:
    with broken_off(bounced, "carry_out", _step("bounced")):
        bounced.test_a_bounced_payment_is_owed_again(cast)


# 2. money paid back to the customer
def test_a_pay_back_is_said_paid(cast: Cast) -> None:
    with broken_off(credit_note, "act", _action("credit_pay_back", "record_sent")):
        credit_note.test_an_invoice_is_credited(cast)


def test_a_pay_back_is_asked_for(cast: Cast) -> None:
    at = _action("billing_account", "pay_credit_back")
    with broken_off(credit_note, "act", at):
        credit_note.test_an_invoice_is_credited(cast)


# 3. a supplier paid; that taken back; an advance
def test_a_supplier_is_paid(world: World) -> None:
    with _in_a_play_walk(supplier, "supplier_payment", "pay"):
        supplier.test_a_supplier_is_paid(world)


def test_a_supplier_payment_is_approved(world: World) -> None:
    """The payment, what it settles and the answer about tax: all or nothing."""
    with (
        planted(supplier, "play", run_once),
        broken_off(supplying, "act", _action("supplier_payment", "approve")),
    ):
        supplier.test_a_supplier_is_paid(world)


def test_a_supplier_payment_is_taken_back(cast: Cast) -> None:
    with broken_off(held_vat_walk, "act", _action("supplier_payment", "reverse")):
        held_vat_walk.test_a_payment_taken_back_takes_back_its_claim(cast)


def test_a_supplier_advance_is_paid(cast: Cast) -> None:
    with broken_off(held_vat_walk, "act", _action("supplier_advance", "pay")):
        held_vat_walk.test_an_advance_taken_off_the_bill_claims_and_putting_it_back_takes_back(
            cast
        )


# what is undone or comes back of it, and the VAT a bill claims when it is booked
@pytest.mark.parametrize(
    ("code", "action", "case"),
    [
        ("supplier_payment", "cancel", "test_an_approved_payment_is_cancelled"),
        ("supplier_refund", "record", _REFUND),
        ("supplier_refund", "reverse", _REFUND),
        ("supplier_advance", "reverse", _REFUND),
        ("supplier_bill", "book", _VAT),
        ("supplier_bill", "reverse", _VAT),
    ],
)
def test_supplier_money_is_undone(
    cast: Cast, code: str, action: str, case: str
) -> None:
    with broken_off(undone, "act", _action(code, action)):
        getattr(undone, case)(cast)


# 4. pay recorded, a part come back, and a whole payment taken back
def test_part_of_a_pay_is_paid(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    with broken_off(payslip, "carry_out", _step("hand")):
        payslip.test_a_new_employee_reads_their_first_payslip(
            cast, database, own_address
        )


def test_a_deduction_is_remitted(cast: Cast, app_key: None) -> None:
    with broken_off(
        deductions, "make", lambda args, kwargs: args[4] == "payroll_payment"
    ):
        deductions.test_a_deduction_is_remitted(cast, app_key)


def test_a_part_of_the_pay_comes_back(cast: Cast, app_key: None) -> None:
    with broken_off(salaries, "part_returned", lambda args, kwargs: True):
        salaries._month(cast, second=False, returned=True)


#: who takes a payment back, by hand-picked rights
TAKER = PAY_OFFICER | {
    "payroll.run.read",
    "payroll.run.pay",
    "payroll.statutory.pay",
    "payroll.payment.take_back",
}
#: besides the money's own checks
_WHOLE = (1, 2, 9, "payroll.payment_unbooked_or_unequal")


class _Enough(Exception):
    """The walk has come as far as this case goes on from."""


def _take_back(ctx: Any, held: Held, key: str, name: str, how: str) -> None:
    """ "Take back" on the payment."""
    journey.act(
        ctx,
        held,
        f"{key}:back:{how}",
        name,
        "payroll_payment",
        "take_back",
        values={"came_back": ctx.now.date().isoformat(), "how": how, "why": "Walk"},
    )


def _bank_balance(ctx: Any, held: Held) -> Decimal:
    """What the books say of the company's bank account the walk made."""
    account = ctx.db.get(BankAccount, UUID(held.ids["bank"]))
    return balance(ctx, account.cash_account_ref)


def _notes(ctx: Any) -> tuple[int, int]:
    """Banking told of money out or in, and of a note to withdraw."""
    return tuple(
        len(list_runs(ctx.db, tenant_id=ctx.tenant_id, task=f"banking:{task}"))
        for task in ("note_money_out", "note_money_taken_back")
    )


@pytest.mark.parametrize("how", ["returned", "mistake"])
def test_a_remittance_is_taken_back(cast: Cast, app_key: None, how: str) -> None:
    def goes_on(cast: Cast, held: Held, key: str, *_: Any) -> None:
        with cast.staff("taker", TAKER) as ctx:
            with broken_off(journey, "act", lambda args, kwargs: True):
                _take_back(ctx, held, key, "remit", how)
        with cast.staff("taker", TAKER) as ctx:
            owed = balance(ctx, held.ids["tax_owed"])
            assert owed == -deductions.DEDUCTED, "the deduction is not owed again"
            assert payment_actions._owed_choices(ctx), "not offered to be paid"
            assert _bank_balance(ctx, held) == 0
            # money in is noted; a note made by mistake is withdrawn
            assert _notes(ctx) == ((2, 0) if how == "returned" else (1, 1))
            assert_money_whole(ctx.db, ctx.tenant_id, expected=_WHOLE)
        raise _Enough

    with planted(deductions, "account_to_pay", goes_on), pytest.raises(_Enough):
        deductions.test_a_deduction_is_remitted(cast, app_key)


def test_salaries_noted_by_mistake_are_taken_back(cast: Cast) -> None:
    def goes_on(cast: Cast, held: Held, person: UUID) -> None:
        key = f"walk:{held.run}"
        with cast.staff("taker", TAKER) as ctx:
            (paid,) = ctx.db.scalars(
                select(PayrollPayment.id).where(
                    PayrollPayment.tenant_id == ctx.tenant_id
                )
            ).all()
            held.ids["paid"] = str(paid)
        # salaries don't come back whole from the bank: refused each time
        for _ in range(2):
            with cast.staff("taker", TAKER) as ctx:
                before = money_rows(ctx.db, ctx.tenant_id)
                with pytest.raises((ActionRefused, DomainError)):
                    _take_back(ctx, held, key, "paid", "returned")
            with cast.staff("taker", TAKER) as ctx:
                assert money_rows(ctx.db, ctx.tenant_id) == before
        with cast.staff("taker", TAKER) as ctx:
            with broken_off(journey, "act", lambda args, kwargs: True):
                _take_back(ctx, held, key, "paid", "mistake")
        with cast.staff("taker", TAKER) as ctx:
            owed = balance(ctx, held.ids["salaries_owed"])
            assert owed == -new_employee.SALARY, "the pay is not owed again"
            assert _bank_balance(ctx, held) == 0
            part = ctx.db.scalars(
                select(PayPart).where(PayPart.tenant_id == ctx.tenant_id)
            ).one()
            assert part.settlement_id is None
            assert _notes(ctx) == (1, 1)
            assert_money_whole(ctx.db, ctx.tenant_id, expected=_WHOLE)

    new_employee._walk(cast, after_pay=goes_on)


# 5. an expense claim paid, a cash advance handed out
def test_an_expense_claim_is_paid(cast: Cast) -> None:
    with broken_off(expense, "carry_out", _step("pay")):
        expense.test_a_claim_is_approved_twice_and_paid_back(cast)


def test_a_cash_advance_is_paid_out(cast: Cast) -> None:
    with broken_off(cash_advance, "carry_out", _step("pay_out")):
        cash_advance.test_an_advance_is_spent_and_the_rest_comes_back(cast)


# 6. a payment received, and an order's deposit
def test_a_payment_is_recorded(world: World, cast: Cast) -> None:
    with (
        planted(reversed_payment, "play", run_once),
        broken_off(selling, "carry_out", _step("record_payment")),
    ):
        reversed_payment.test_a_payment_is_reversed(world, cast)


def test_an_orders_deposit_is_taken(
    cast: Cast, database: dict[str, str], reaches_nobody: None
) -> None:
    with broken_off(quoted, "make", lambda args, kwargs: args[4] == "order_payment"):
        new_customer.test_a_new_customer(cast, database, reaches_nobody)


# 7. the charge of a period
def test_a_charge_makes_its_invoice(world: World, cast: Cast) -> None:
    with (
        planted(reversed_payment, "play", run_once),
        broken_off(selling, "charge_account", lambda args, kwargs: True),
    ):
        reversed_payment.test_a_payment_is_reversed(world, cast)


# 8. a payout closed
def test_a_payout_is_booked(paid_cast: Cast) -> None:
    with broken_off(payout, "act", _action("payout", "book")):
        payout.test_a_payout_reaches_the_bank_in_the_books(paid_cast)


# 9. a day's total: the command, not the job around it
def test_a_days_total_is_booked(cast: Cast) -> None:
    with broken_off(
        accounting_commands,
        "run_command",
        lambda args, kwargs: args[1].name == accounting_commands.BOOK_TOTAL,
    ):
        daily_total.test_a_days_total_is_booked_once(cast)


# 10. a bill booked, goods accepted, stock booked
def test_a_supplier_bill_is_booked(world: World) -> None:
    with _in_a_play_walk(supplier, "supplier_bill", "book"):
        supplier.test_a_supplier_is_paid(world)


def test_goods_are_accepted(cast: Cast) -> None:
    with broken_off(buying, "carry_out", _step("accept")):
        buying.test_something_is_bought_and_paid(cast)


def test_stock_is_received_with_its_value(world: World) -> None:
    with _in_a_play_walk(equipment, "stock_movement", "book"):
        equipment.test_equipment_is_installed(world)


def test_a_visit_takes_stock_with_its_value(world: World) -> None:
    with _in_a_play_walk(equipment, "visit", "approve"):
        equipment.test_equipment_is_installed(world)


# 11. an asset sold, an entry taken back, a year closed
def test_an_asset_disposal_is_booked(cast: Cast) -> None:
    with broken_off(asset_sale, "carry_out", _step("book", "AssetDisposal")):
        asset_sale.test_a_sold_asset_leaves_the_sale_account_at_nought(cast)


def test_a_journal_is_taken_back(cast: Cast) -> None:
    with broken_off(journals, "carry_out", _step("reverse")):
        journals.test_journals_go_through_together(cast)


def test_a_year_is_closed(cast: Cast) -> None:
    with broken_off(year, "act", _action("year_close", "book")):
        year.test_a_year_is_closed_and_the_closing_taken_back(cast)


# Further presses that move money, after the reading's eleven
def test_a_payroll_run_is_posted(cast: Cast, app_key: None) -> None:
    with broken_off(deductions, "carry_out", _step("post")):
        deductions.test_a_deduction_is_remitted(cast, app_key)


def test_a_payroll_run_is_approved(cast: Cast, app_key: None) -> None:
    with broken_off(deductions, "carry_out", _step("approve")):
        deductions.test_a_deduction_is_remitted(cast, app_key)


def test_an_expense_claim_is_approved(cast: Cast) -> None:
    votes = count(1)  # the second approver's vote is the one that books
    with broken_off(
        registry,
        "decide",
        lambda args, kwargs: next(votes) >= 2,
        on=lambda args, kwargs: (args[0], kwargs["ballot"].tenant_id),
        refused=(ApprovalError, DomainError),
    ):
        expense.test_a_claim_is_approved_twice_and_paid_back(cast)


def test_salaries_are_said_paid_by_the_bank(cast: Cast, app_key: None) -> None:
    with broken_off(salaries, "carry_out", _step("paid_all")):
        salaries.test_a_month_of_salaries_leaves_by_one_bank_file(cast, app_key)


def test_a_tax_payment_is_recorded(cast: Cast) -> None:
    with broken_off(vat_return, "carry_out", _step("record_payment")):
        vat_return.test_a_months_return_is_filed(cast)


def test_an_invoice_is_credited(cast: Cast) -> None:
    with broken_off(credit_note, "carry_out", _step("credit")):
        credit_note.test_an_invoice_is_credited(cast)
