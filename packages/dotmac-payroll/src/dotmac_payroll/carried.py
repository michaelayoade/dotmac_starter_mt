"""The actions of a run, payslip or loan that are written in the books (D-389).

Each is carried by a function here: the declared action's own command runs (the
right asked, the rows locked in the one order, the status moved, everything that
is payroll's), keeping back what would be booked, and the entries are written as
that command's ``then``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.commands import Answer, Key, run_command
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act, asked_command, carried_by
from dotmac_kernel.transactions import conflict_savepoint

from dotmac_payroll import books, pay, service
from dotmac_payroll.records import Loan, PayrollRun, Payslip

#: After the entries, only when it was really done.
Then = Callable[[ListContext, UUID, Mapping[str, Any]], None]


def _by_hand(ctx: ListContext, loan_id: UUID) -> None:
    # a mark left by a bank road that failed must not keep this from booking
    ctx.db.info.get(pay.BOOKED_BY_BANK, set()).discard(loan_id)
    pay.hold_loan(ctx.db, ctx.tenant_id, loan_id)


def _hold_loan(ctx: ListContext, loan_id: UUID, values: Mapping[str, Any]) -> None:
    """So that a bank file can't pay it too."""
    pay.refuse_without_instalments(ctx.db, ctx.tenant_id, loan_id)
    pay.claim_loan_by_hand(ctx, loan_id, str(values["reference"]))


#: Before the command, under the same save.
First = Callable[[ListContext, UUID], None]


def _carried(
    model: type, code: str, then: Then | None, first: First | None
) -> Callable[..., Answer]:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str | None,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        command = asked_command(ctx, model, code, record_id)
        act = Act(record_id, reason or "", day, dict(values))
        try:
            with conflict_savepoint(ctx.db):
                if first is not None:
                    first(ctx, record_id)
                with books.kept_back() as entries:

                    def after() -> None:
                        """After the status, in the same command and save."""
                        books.write_kept(entries)
                        if then is not None:
                            then(ctx, record_id, values)

                    return run_command(ctx, command, act, key, then=after)
        except (
            LedgerRefusal,
            service.PayrollConflict,
            service.PayrollNotFound,
            service.PayrollRuleViolation,
        ) as exc:
            # said as a sentence, never a fault page
            raise ConflictError(str(exc), code="blocked") from exc

    return run


_CARRIED: tuple[tuple[type, str, Then | None, First | None], ...] = (
    (PayrollRun, "post", None, None),
    (Payslip, "reverse", None, None),
    # approving a claim for overpaid pay books it
    (Loan, "approve", None, None),
    (Loan, "pay_out", _hold_loan, _by_hand),
    (Loan, "write_off", None, None),
)


def wire() -> None:
    """After ``actions_of``."""
    for model, code, then, first in _CARRIED:
        carried_by(model, code, _carried(model, code, then, first))


__all__ = ["wire"]
