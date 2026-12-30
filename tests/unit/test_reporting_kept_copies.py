"""Kept copies of a period: their differences, fingerprint and file."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_reporting import figures, web
from dotmac_reporting.figures import ReportShape


def _copy(*rows: tuple[str, ...]) -> SimpleNamespace:
    return SimpleNamespace(rows=rows)


def test_differences_count_each_line() -> None:
    before = _copy(("a", "1"), ("a", "1"), ("b", "2"))
    after = _copy(("a", "1"), ("b", "3"))
    assert figures.differences(before, after) == (  # type: ignore[arg-type]
        ("-", "a", "1"),
        ("-", "b", "2"),
        ("+", "b", "3"),
    )


def test_the_fingerprint_changes_with_what_is_asked() -> None:
    dataset = SimpleNamespace(columns=())
    one = figures._fingerprint(dataset, ReportShape("a", {}, (), ()))  # type: ignore[arg-type]
    two = figures._fingerprint(dataset, ReportShape("a", {"x": "1"}, (), ()))  # type: ignore[arg-type]
    assert one != two


def test_a_formula_is_written_as_text_and_a_number_is_not() -> None:
    assert web._safe("=1+1") == "'=1+1"
    assert web._safe("-1,200.50") == "-1,200.50"


def test_signing_is_its_own_right_and_off_by_default() -> None:
    assert figures.SIGN == "reporting.kept.sign"
    assert figures.SIGN_NOT_MAKER.default is False


def test_no_layout_asks_a_signed_copy_unless_named() -> None:
    from dotmac_reporting import layouts

    assert layouts.SIGNED_ONLY.default == ""
