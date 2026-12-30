"""Every template a page names is found and compiles (`scripts/page_templates.py`)."""

from __future__ import annotations

from pathlib import Path

from scripts.page_templates import environment, findings, folders, written


def test_every_named_template_is_there() -> None:
    declared = folders()
    read, said = findings(written(declared), environment(declared))
    assert read > 80, "too few templates were found"
    assert not said


def test_a_folder_one_level_too_high_is_said(tmp_path: Path) -> None:
    inside = tmp_path / "planted"
    inside.mkdir()
    (inside / "page.html").write_text("{% include 'planted/part.html' %}")
    named = [("planted/page.html", "here")]
    _, wrong = findings(iter(named), environment({"planted": tmp_path}))
    assert wrong == ["planted/page.html is not there: here"]
    # the folder is right, and what the page includes is missing
    _, wrong = findings(iter(named), environment({"planted": inside}))
    assert wrong == ["planted/part.html is not there: in planted/page.html"]
