"""The reference transaction, company to closed month, over a small Sub and a
small ERP: two applications, each with its own database and processes, the
totals read by the real connector from the Sub served on this computer.

The story is `reference_sub` (steps 1 to 7, the totals made) and
`reference_erp` (steps 8 to 10). Amounts are worked out in those two files. The
variations are in `test_reference_variations`. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import (
    DAILY,
    FIGURES,
    LINES,
    pair,
    proves,
    templates_of_a_run,
)


@pytest.fixture
def templates() -> Iterator[TemplateDatabases]:
    with templates_of_a_run() as made:
        yield made


@pytest.mark.journey("E11", also=True)
def test_company_to_closed_month(templates: TemplateDatabases, tmp_path: Path) -> None:
    with pair(templates, tmp_path) as (_, erp):
        with proves(DAILY, "transfer_once", "G9"), proves(LINES, "balanced", "G2"):
            erp.run("transfer")
        with proves(FIGURES, "month_reconciled", "G9"):
            erp.run("close")
