"""The reference transaction again: what goes otherwise in the books.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import DAILY, FIGURES, pair, proves


@pytest.mark.journey("E11", also=True)
def test_the_reversal_reaches_the_books_first(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path) as (_, erp),
        proves(DAILY, "reversal_first", "G9"),
    ):
        erp.run("reversal_first")


def test_somebody_unauthorised_in_the_books(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Variation 1 at steps 8 to 10."""
    with pair(templates, tmp_path, vat_account="none") as (_, erp):
        erp.run("unauthorised")


def test_the_month_stays_open_with_vat_on_a_wrong_account(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path, vat_account="wrong") as (_, erp),
        proves(FIGURES, "vat_on_a_wrong_account", "G9"),
    ):
        erp.run("wrong_vat_account")
