"""The reference transaction again: a difference before the close, and what comes
after it.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import DAILY, FIGURES, pair, proves


def test_the_month_stays_open_with_a_difference_in_what_is_owed(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path) as (_, erp),
        proves(FIGURES, "owed_differs", "G9"),
    ):
        erp.run("owed_differs")


def test_what_comes_after_the_close(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Into the closed month nothing is posted: a journal by hand is refused, and
    totals told late go where the company's rule says."""
    with pair(templates, tmp_path) as (sub, erp):
        erp.run("transfer")
        erp.run("close")
        erp.run("after_close")
        sub.run("late_sale_and_receipt")
        with proves(DAILY, "late_totals", "G9"):
            erp.run("late_totals")
