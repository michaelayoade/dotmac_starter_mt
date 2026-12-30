"""The reference transaction again: a module switched off, or added later.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases
from sqlalchemy import make_url

from tests.scenarios import test_staff_application as staff
from tests.scenarios.reference_run import database_of, pair, small_sub
from tests.test_durable_timers_isolation import _superuser_url


@pytest.mark.parametrize("side", ["erp", "sub"])
def test_an_optional_module_switched_off(
    templates: TemplateDatabases, tmp_path: Path, side: str
) -> None:
    """Variation 5: the ERP with Tax switched off once its accounts are set up,
    then the Sub without Template Studio: the same balances, to the closed month."""
    before = ("switch_off",) if side == "sub" else ()
    with pair(templates, tmp_path, before=before) as (_, erp):
        if side == "erp":
            erp.env["DISABLED_FEATURES"] = "tax"
            erp.tell(tax_off=True)
        erp.run("transfer")
        erp.run("close")


def test_accounting_added_later(templates: TemplateDatabases, tmp_path: Path) -> None:
    ini = Path(__file__).with_name("reference_sub_books.ini")
    with small_sub(templates, tmp_path / "sub") as sub:
        sub.run("more_figures")
        name = database_of(sub.database["DATABASE_URL"])
        staff._upgrade(ini, make_url(_superuser_url()).set(database=name), "heads")
        sub.env["REFERENCE_SUB_BOOKS"] = "1"
        sub.run("accounting_added")
