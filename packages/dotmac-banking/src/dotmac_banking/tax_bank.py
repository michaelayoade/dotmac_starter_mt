"""The accounts a payment leaves from, offered to tax and to payroll."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import LetsSee, Partner
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.modules import Contribution, ModuleManifest
from dotmac_kernel.money import Money
from dotmac_kernel.outbox_event_types import active_outbox_event_types
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import BankAccount
from dotmac_banking.paid_out import bind_timers, note_held
from dotmac_banking.statement_import import module_with_imports
from dotmac_banking.told import (
    BACK_TASK,
    OUT_TASK,
    TAKEN_BACK_TASK,
    MoneyBack,
    MoneyOut,
    MoneyTakenBack,
    NotNotedYet,
    noted,
)


def _ledger(account: Any) -> UUID | None:
    try:
        return UUID(account.cash_account_ref or "")
    except ValueError:
        return None


class _TaxBank:
    def options(self, ctx: Any) -> list[tuple[str, str]]:
        rows = ctx.db.scalars(
            select(BankAccount)
            .where(
                BankAccount.tenant_id == ctx.tenant_id,
                BankAccount.status == "active",
                BankAccount.holds == "our_money",
            )
            .order_by(BankAccount.account_name)
        )
        return [(str(r.id), r.account_name) for r in rows if _ledger(r)]

    def account(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> tuple[UUID, str] | None:
        row = db.get(BankAccount, account_id)
        if (
            row is None
            or row.tenant_id != tenant_id
            or row.status != "active"
            or row.holds != "our_money"
        ):
            return None
        ledger = _ledger(row)
        return None if ledger is None else (ledger, row.currency_code)

    def out(
        self,
        ctx: Any,
        account_id: UUID,
        day: date,
        amount: Money,
        ref: str,
        words: str,
        *,
        reference: str = "",
        again: str = "",
    ) -> None:
        self._note(
            ctx,
            account_id,
            day,
            amount,
            ref,
            words,
            incoming=False,
            reference=reference,
            again=again,
        )

    def came_in(
        self,
        ctx: Any,
        account_id: UUID,
        day: date,
        amount: Money,
        ref: str,
        words: str,
        *,
        reference: str = "",
    ) -> None:
        """Money that had left this account came back to it."""
        self._note(
            ctx,
            account_id,
            day,
            amount,
            ref,
            words,
            incoming=True,
            reference=reference,
        )

    def _note(
        self,
        ctx: Any,
        account_id: UUID,
        day: date,
        amount: Money,
        ref: str,
        words: str,
        *,
        incoming: bool,
        reference: str = "",
        again: str = "",
    ) -> None:
        from dotmac_durable_timers import enqueue_task

        args = MoneyOut(
            account_id=account_id,
            day=day,
            amount=amount.amount,
            currency=amount.currency.code,
            minor_units=amount.currency.minor_units,
            ref=ref,
            words=words,
            incoming=incoming,
            reference=reference,
        )
        enqueue_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task=OUT_TASK,
            args=args,
            dedupe_key=f"banking.out:{ref}:{again}" if again else f"banking.out:{ref}",
        )

    def noted(self, db: Session, tenant_id: UUID, ref: str) -> bool:
        return noted(db, tenant_id, ref) is not None

    def standing(self, db: Session, tenant_id: UUID, ref: str) -> bool:
        """The note is there and was not withdrawn."""
        found = noted(db, tenant_id, ref)
        return found is not None and found.status == "standing"

    def held(
        self, db: Session, tenant_id: UUID, ref: str, *, lock: bool = True
    ) -> str | None:
        """Banking's own reasons against withdrawing the note."""
        return note_held(db, tenant_id, ref, lock=lock)

    def back(self, ctx: Any, ref: str, reason: str) -> None:
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task=BACK_TASK,
            args=MoneyBack(ref=ref, reason=reason),
            dedupe_key=f"banking.back:{ref}",
        )


TAX_BANK: Final = Partner("banking_accounts", _TaxBank())


def _enqueue(db: Session, **task: Any) -> None:
    from dotmac_durable_timers import enqueue_task

    enqueue_task(db, **task)


def _waiting(db: Session, tenant_id: UUID, task: str, lane: str) -> bool:
    from dotmac_durable_timers import list_runs, task_event_type

    registry = active_outbox_event_types()
    if registry.claimant(task_event_type(lane)) != "durable_timers":
        return False
    return bool(
        list_runs(
            db,
            tenant_id=tenant_id,
            task=task,
            statuses=("queued", "running", "waiting"),
            limit=1,
        )
    )


bind_timers(enqueue=_enqueue, waiting=_waiting)


#: Banking told of money by others, no outside connection.
module_told: ModuleManifest = replace(
    module_with_imports,
    dependencies=(*module_with_imports.dependencies, "durable_timers"),
    contributions=(
        *module_with_imports.contributions,
        Contribution(
            "tax.bank",
            TAX_BANK,
            lets_see=LetsSee(
                ("banking.bank_account.account_name",),
                "To choose the company account that pays. Never a number or balance.",
            ),
        ),
        Contribution(
            "payroll.bank",
            TAX_BANK,
            lets_see=LetsSee(
                ("banking.bank_account.account_name",),
                "To choose the company account that pays. Never a number or balance.",
            ),
        ),
    ),
    tasks=(
        *module_with_imports.tasks,
        TaskSpec(
            code="note_money_out",
            handler="dotmac_banking.told:note_money_out",
            args_model=MoneyOut,
            safe_to_repeat=True,
            permissions=("banking.statement.match",),
            description="Note money another module says left an account.",
        ),
        TaskSpec(
            code="note_money_back",
            handler="dotmac_banking.told:note_money_back",
            args_model=MoneyBack,
            safe_to_repeat=True,
            retry_on=(NotNotedYet,),
            permissions=("banking.statement.match",),
            description="Take back money noted as left.",
        ),
        TaskSpec(
            code=TAKEN_BACK_TASK.split(":")[1],
            handler="dotmac_banking.told:note_money_taken_back",
            args_model=MoneyTakenBack,
            safe_to_repeat=True,
            retry_on=(NotNotedYet,),
            permissions=("banking.statement.match",),
            description="Settle the note of a payment taken back.",
        ),
    ),
)

__all__ = ["TAX_BANK"]
