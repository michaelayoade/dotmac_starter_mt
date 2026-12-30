"""What the books answer whoever books a supplier's price. Written; not run."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid

import pytest
from dotmac_accounting import own_journals
from dotmac_accounting.receipt_booking import CONTRIBUTION
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in

from tests.unit.test_accounting_service import _chart_and_period, db  # noqa: F401


def test_the_exchange_account_is_the_companys_own_or_refused(db, monkeypatch) -> None:
    scope, cash, _capital, _period = _chart_and_period(db)
    books = CONTRIBUTION.entry.target
    named: list[str] = [str(cash.id)]
    monkeypatch.setattr(
        own_journals, "setting", stand_in(own_journals.setting, lambda *_: named[0])
    )
    assert books.exchange_account(db, scope.tenant_id) == cash.id

    # another company's, none, and no id: the settings' own words
    for tenant, said in (
        (uuid.uuid4(), str(cash.id)),
        (scope.tenant_id, ""),
        (scope.tenant_id, "7000"),
    ):
        named[0] = said
        with pytest.raises(ConflictError) as refused:
            books.exchange_account(db, tenant)
        assert str(refused.value) == (
            "Choose the currency gain and loss account in the settings."
        )
