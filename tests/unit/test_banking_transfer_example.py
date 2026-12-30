"""The ready bank layout is a layout of a bank file's own fields (not run)."""

from __future__ import annotations

from dotmac_banking.filelines import BANK_PAYMENTS
from dotmac_banking.reports_link import EXAMPLE, module


def test_the_example_uses_only_declared_fields() -> None:
    declared = {column.name for column in BANK_PAYMENTS.fields}
    used = {column["sources"][0]["field"] for column in EXAMPLE.columns}
    assert used <= declared and set(BANK_PAYMENTS.exact) <= used
    assert EXAMPLE.data == BANK_PAYMENTS.code
    assert any(one.entry is EXAMPLE for one in module.contributions)
