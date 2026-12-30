"""The one list of money checks: what is declared, without a database."""

from __future__ import annotations

from dotmac_accounting import money_checks as accounting
from dotmac_billing import money_checks as billing
from dotmac_inventory import money_checks as inventory
from dotmac_kernel.money_checks import money_checks
from dotmac_kernel.testing.money_checks import ASKED_BY_HELPER, TWELVE
from dotmac_payables import money_checks as payables

_DECLARED = (*accounting.CHECKS, *billing.CHECKS, *payables.CHECKS, *inventory.CHECKS)


def test_every_check_is_registered_and_only_reads() -> None:
    assert set(_DECLARED) <= set(money_checks())
    for check in _DECLARED:
        assert check.number in TWELVE and check.number not in ASKED_BY_HELPER
        if check.rows is None:
            assert check.sql.strip().startswith("SELECT"), check.code
            assert ":tenant_id" in check.sql, check.code


def test_what_is_not_answered_is_known() -> None:
    answered = {check.number for check in _DECLARED}
    assert set(TWELVE) - answered - ASKED_BY_HELPER == set()
