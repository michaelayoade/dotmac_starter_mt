"""Payroll's command road, stood in for, where a test is of the functions its
commands run.

Payments, settlements and their reversals are written through commands only
(py_0008), so a test that writes them names the tables to the session and the
database as a command does, and locks the rows it changes. What the functions
do, and what a test expects of them, is the same.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from dotmac_kernel.command_guard import _hold, _road_open, _running_command
from dotmac_payroll import payment_commands, service
from dotmac_payroll.manifest import module
from dotmac_payroll.models import PayrollLiability, PayrollLiabilitySettlement
from sqlalchemy.orm import Session

WRITES = tuple(
    dict.fromkeys(
        model
        for command in (
            payment_commands.RECORD,
            payment_commands.TAKE_BACK,
            payment_commands.PART_BACK,
        )
        for model in command.writes
    )
)


@contextmanager
def the_road(db: Session, *rows: object) -> Iterator[None]:
    """A payroll payment command is running and has locked ``rows``."""
    with _running_command(module, WRITES), _road_open(db, module, WRITES):
        _hold([row for row in rows if row is not None])
        yield
        db.flush()


def record_liability_settlement(db: Session, **kw: Any) -> Any:
    with the_road(db, db.get(PayrollLiability, kw["liability_id"])):
        return service.record_liability_settlement(db, **kw)


def reverse_liability_settlement(db: Session, **kw: Any) -> Any:
    settlement = db.get(PayrollLiabilitySettlement, kw["settlement_id"])
    owed = settlement and db.get(PayrollLiability, settlement.liability_id)
    with the_road(db, owed):
        return service.reverse_liability_settlement(db, **kw)
