"""On the database: no plain road replaces where an account's money goes."""

# ruff: noqa: F811 - the imported fixtures are the arguments
from __future__ import annotations

import pytest
from dotmac_banking import account_changes
from dotmac_banking.models import BankAccount
from dotmac_kernel.exceptions import ConflictError

from tests.test_banking_commands_postgres import (  # noqa: F401
    Bank,
    bank,
    database,
    tables,
)


def test_a_set_number_is_not_replaced_by_a_plain_change(bank: Bank) -> None:
    def replace(_, db):
        row = db.get(BankAccount, bank.one)
        row.number_secret_sealed = "another"
        db.flush()

    with pytest.raises(ValueError, match="not changed like this"):
        bank.run(replace)


def test_a_change_needs_a_reason(bank: Bank) -> None:
    def change(ctx, db):
        account_changes.change_account_number(
            db,
            tenant_id=bank.actor.tenant_id,
            account_id=bank.one,
            number="0000000000",
            reason="",
            actor_id=str(ctx.actor_id),
        )

    with pytest.raises(ConflictError):
        bank.run(change)
