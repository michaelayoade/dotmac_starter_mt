"""The reference transaction again: an interrupted transfer or close.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import DAILY, pair, proves


@pytest.mark.parametrize(
    "variation", ["lost_answer", "interrupted_transfer", "interrupted_close"]
)
def test_an_interrupted_transfer_or_close(
    templates: TemplateDatabases, tmp_path: Path, variation: str
) -> None:
    with pair(templates, tmp_path) as (_, erp), proves(DAILY, variation, "G9"):
        if variation == "interrupted_close":
            erp.run("transfer")
        erp.run(variation)
