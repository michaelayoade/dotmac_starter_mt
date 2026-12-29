"""The modules that keep ledger accounts say which ledger accounts they book on."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "module", ["assets", "expenses", "inventory", "payables", "payroll", "tax"]
)
def test_the_module_says_which_accounts_it_holds(module: str) -> None:
    manifest = __import__(f"dotmac_{module}.manifest", fromlist=["module"]).module

    points = [c.point for c in manifest.contributions]

    assert points.count("accounting.held_accounts") == 1
