"""Where an account's money goes changes only by its own action."""

from __future__ import annotations

from dotmac_banking import account_changes
from dotmac_banking.manifest import module
from dotmac_banking.models import BankAccount


def test_name_stays_open_and_the_rest_is_fixed_when_suspended() -> None:
    life = BankAccount.__kind__.lifecycle
    assert life.is_open("account_name", "suspended")
    for name in ("institution_id", "currency_code", "cash_account_ref"):
        assert not life.is_open(name, "suspended")


def test_changing_the_number_and_the_ledger_account_have_their_own_rights() -> None:
    rights = {p.code for p in module.permissions}
    assert account_changes.CHANGE_NUMBER in rights
    assert account_changes.CHANGE_LEDGER in rights
