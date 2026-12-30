"""The reference transaction again with a second company: one company per
installation, so a second pair of applications.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_kernel.testing.template_database import TemplateDatabases

from tests.scenarios.reference_run import (
    DAILY,
    connect,
    moved_in,
    pair,
    proves,
    small_erp,
    small_sub,
)


def test_the_second_company(templates: TemplateDatabases, tmp_path: Path) -> None:
    """One company per installation: a second pair, carried to its own closed
    month. A further ERP, given the second's key, gets nothing from the first's
    Sub, and the first's books are as they were."""
    with (
        pair(templates, tmp_path / "first") as (first_sub, first_erp),
        small_sub(templates, tmp_path / "second" / "sub") as second_sub,
        small_erp(templates, tmp_path / "second" / "erp") as second_erp,
        small_erp(templates, tmp_path / "stranger") as stranger,
    ):
        first_erp.run("transfer")
        second_sub.run("story")
        moved_in(stranger, second_sub, first_erp.said()["port"])
        with proves(DAILY, "second_company", "G1"):
            stranger.run("refused_sender")
        with second_sub.serving() as port:
            connect(second_erp, second_sub, port)
            second_erp.run("transfer")
            second_erp.run("close")
        first_erp.run("again")
        first_erp.run("close")
        assert first_sub.said()["read_key"] != second_sub.said()["read_key"]
