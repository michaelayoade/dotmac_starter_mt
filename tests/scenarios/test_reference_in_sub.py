"""The reference transaction again: what goes otherwise in the Sub.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import small_sub


@pytest.mark.parametrize(
    "variation",
    [
        "unauthorised",
        "missing_field",
        "interrupted_receipt",
        "interrupted_issue_and_reversal",
    ],
)
def test_a_variation_in_the_sub(
    templates: TemplateDatabases, tmp_path: Path, variation: str
) -> None:
    with small_sub(templates, tmp_path / "sub") as sub:
        sub.run(variation)
