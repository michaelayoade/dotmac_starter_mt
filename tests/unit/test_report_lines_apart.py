"""Two people with one name are two lines, and the id that keeps them apart is
not shown. Written only: it has not been run."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.report_declarations import ReportShape
from dotmac_reporting.figures import _line_key, _lines, _Sums

SHAPE = ReportShape(
    "made.up",
    group_by=("person_name", "staff_number"),
    apart="person_ref",
    apart_beside=("person_name",),
)


def _groups(*rows: tuple[str, str, str]) -> dict[tuple[str, ...], _Sums]:
    groups: dict[tuple[str, ...], _Sums] = {}
    for ref, name, number in rows:
        row = {"person_ref": ref, "person_name": name, "staff_number": number}
        key = _line_key(SHAPE, row)
        groups.setdefault(key, _Sums(())).add((), row)
    return groups


def test_one_name_two_people_two_lines() -> None:
    groups = _groups(
        ("b", "Same Name", ""), ("a", "Same Name", ""), ("a", "Same Name", "")
    )
    assert _lines(SHAPE, groups) == (
        ("Same Name", "", "2"),
        ("Same Name", "", "1"),
    )


def test_the_staff_number_stands_beside_the_name() -> None:
    groups = _groups(("z", "A Name", "E-2"), ("a", "B Name", "E-1"))
    assert _lines(SHAPE, groups) == (("A Name", "E-2", "1"), ("B Name", "E-1", "1"))


def test_without_the_name_the_id_splits_nothing() -> None:
    assert SHAPE.kept_apart == "person_ref"
    # the name taken out, or not one the reader may see
    for group_by in (("staff_number",), ("component_kind",), ()):
        assert replace(SHAPE, group_by=group_by).kept_apart == ""
