"""The reference transaction again: records from a file and to a file.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import DAILY, pair, proves


def test_imported_and_exported_records(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Variation 8: the receipt from a file, the files that go out, and on to the
    closed month with the same figures as when typed."""
    with pair(templates, tmp_path, story="files") as (_, erp):
        with proves(DAILY, "imported", "G9"):
            erp.run("transfer")
        erp.run("close")
