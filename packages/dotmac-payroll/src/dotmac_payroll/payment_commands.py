"""The three commands of a payroll payment.

The rows are payroll's own rules (`settlement_books`), the entry is the
command's booking, and the bank is told after, in the same save. A ledger that
refuses undoes all of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import Any, Final

from dotmac_kernel.booking import Booking, Entry
from dotmac_kernel.commands import Command, Key, Move, run_command
from dotmac_kernel.lists import ListContext

from dotmac_payroll import settlement_books as rules
from dotmac_payroll.manifest import module
from dotmac_payroll.models import (
    PayrollLiability,
    PayrollLiabilitySettlement,
    PayrollPayment,
    PayrollSettlementReversal,
)
from dotmac_payroll.records import PayPart

RECORD_NAME: Final = "payroll.payment.record"
TAKE_BACK_NAME: Final = "payroll.payment.take_back"
PART_BACK_NAME: Final = "payroll.payment.part_back"
PAYMENT: Final = "payroll_payment"
RETURN: Final = "salary_return"


@dataclass
class Press:
    """What one rule worked out for after it: the entry and the bank's part."""

    made: list[Entry] = field(default_factory=list)
    after: list[Any] = field(default_factory=list)


def _declared(*_: Any) -> Any:
    raise RuntimeError("asked through `asked`, which gives it its rule")


def _no_entry(*_: Any) -> Entry | None:
    return None


RECORD: Final = Command(
    name=RECORD_NAME,
    module=module,
    # each press asks with its own right (`asked`)
    permission="payroll.run.pay",
    action=RECORD_NAME,
    record=PayrollPayment,
    find=rules.record_targets,
    rule=_declared,
    writes=(PayrollPayment, PayrollLiability, PayrollLiabilitySettlement, PayPart),
    stamp=lambda row: (str(row.recorded_by_id), row.recorded_at),
    booking=Booking(kind=PAYMENT, entry=_no_entry),
    owner_repeats=True,
    then=True,
)

TAKE_BACK: Final = Command(
    name=TAKE_BACK_NAME,
    module=module,
    permission="payroll.payment.take_back",
    action=TAKE_BACK_NAME,
    record=PayrollPayment,
    find=rules.take_back_targets,
    rule=_declared,
    writes=(PayrollPayment, PayrollLiability, PayrollSettlementReversal, PayPart),
    stamp=lambda row: (str(row.reversed_by_id), None),
    booking=Booking(kind=PAYMENT, reverses=True),
    move=Move(
        record_id=lambda value: value.record_id,
        end="reversed",
        from_states=("recorded",),
    ),
    then=True,
)

PART_BACK: Final = Command(
    name=PART_BACK_NAME,
    module=module,
    permission="payroll.run.pay",
    action=PART_BACK_NAME,
    record=PayrollSettlementReversal,
    find=rules.part_back_targets,
    rule=_declared,
    writes=(PayrollSettlementReversal, PayrollLiability, PayPart),
    stamp=lambda row: (str(row.reversed_by_id), row.reversed_at),
    booking=Booking(kind=RETURN, entry=_no_entry),
    owner_repeats=True,
    then=True,
)


def asked(
    ctx: ListContext, command: Command, right: str | None = None
) -> tuple[Command, Press]:
    """The command of one press, and what its rule will leave for after it."""
    press = Press()
    rule = {
        RECORD_NAME: rules.record_rule,
        TAKE_BACK_NAME: rules.take_back_rule,
        PART_BACK_NAME: rules.part_back_rule,
    }[command.name]

    def entry(*_: Any) -> Entry | None:
        return press.made[0] if press.made else None

    booking = command.booking
    assert booking is not None
    if not booking.reverses:
        booking = replace(booking, entry=entry)
    return (
        replace(
            command,
            rule=partial(rule, ctx, press),
            booking=booking,
            permission=right or command.permission,
        ),
        press,
    )


def tell(press: Press) -> None:
    for step in press.after:
        step()


def run(
    ctx: ListContext,
    command: Command,
    value: Any,
    key: Key,
    right: str | None = None,
) -> datetime | None:
    mine, press = asked(ctx, command, right)
    return run_command(ctx, mine, value, key, then=partial(tell, press)).at


__all__ = [
    "PART_BACK",
    "PART_BACK_NAME",
    "RECORD",
    "RECORD_NAME",
    "TAKE_BACK",
    "TAKE_BACK_NAME",
    "Press",
    "asked",
    "run",
    "tell",
]
