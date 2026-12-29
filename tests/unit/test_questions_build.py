"""Over every record kind and every audience of the portal: its list and record
page build a question the reader takes, and no reader names data nobody
declares. ``scripts/questions_build.py`` asks; nothing is sent to a database."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import InvalidRequestError

from scripts import questions_build


def test_every_portal_list_and_record_page_is_asked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    questions_build.main([])
    lines = capsys.readouterr().out.splitlines()
    assert lines and "apps not judged: 0;" in lines[-1], lines[-20:]
    refused = [line.split(" | ") for line in lines if line.startswith("refused: ")]
    assert [r for r in refused if r[1] in ("portal list", "portal record page")] == []
    assert [r for r in refused if r[-1].endswith(" read_data")] == []
    # who holds only the right that opens a page is answered, over every kind,
    # and so is who holds every right but the "sees all" ones
    assert [r for r in refused if r[2] == "staff, one right"] == []
    assert [r for r in refused if r[2] == "staff, own only"] == []
    # an Export button with no column for its file is a finding, not an unknown
    assert not [
        line
        for line in lines
        if line.startswith("not judged: ") and "marked for a file" in line
    ]
    # every shown line of a shown parent can give a row
    assert [r for r in refused if r[1] == "portal shown lines"] == []


def test_a_statement_that_cannot_be_composed_is_a_finding() -> None:
    """As a refusal is: D-1841 was one, and stood under "not judged"."""
    asked = questions_build._Asked()

    def broken() -> None:
        raise InvalidRequestError("returned no FROM clauses")

    asked.ask("a.kind", "list: rows", "staff", broken)
    assert not asked.not_judged
    assert [f[:3] for f in asked.findings] == [("a.kind", "list: rows", "staff")]


def test_every_error_that_is_no_refusal_is_a_finding() -> None:
    """An owner's rule that falls over is not "not judged"."""
    asked = questions_build._Asked()

    def broken() -> None:
        raise KeyError("a key the rule takes for granted")

    asked.ask("a.kind", "list: rows", "staff", broken)
    assert not asked.not_judged
    assert [f[:3] for f in asked.findings] == [("a.kind", "list: rows", "staff")]


def test_a_refusal_of_the_product_is_not_judged_and_never_built() -> None:
    from dotmac_kernel.list_export import ExportRefused

    asked = questions_build._Asked()

    def refused() -> None:
        raise ExportRefused("choose the lines of one bank file")

    asked.ask("a.kind", "data: file", "staff", refused)
    assert not asked.findings and not asked.built and not asked.judged
    assert [n[:3] for n in asked.not_judged] == [("a.kind", "data: file", "staff")]
