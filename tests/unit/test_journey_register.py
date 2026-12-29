"""The counting of business journeys, on made-up files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import journey_register as register

_WALK = """
import pytest

from tests.scenarios.shared import walk_to_the_end, walk_that_stops

_WALKS = {"a": (gap("one", "no page"),), "b": ()}


@pytest.mark.journey("E1", "E2")
def test_whole() -> None:
    walk_to_the_end()


@pytest.mark.journey("E3")
def test_stops() -> None:
    walk_that_stops()


@pytest.mark.journey("E4", part=True)
def test_some() -> None:
    walk_to_the_end()


@pytest.mark.parametrize(
    "walk", [pytest.param("a", marks=pytest.mark.journey("P1"))]
)
def test_cases(walk: str) -> None:
    assert _WALKS[walk]


def test_loose() -> None:
    walk_that_stops()
"""

_SHARED = """
def walk_to_the_end() -> None:
    if not 1:
        raise Missing("a guard is not an end")


def walk_that_stops() -> None:
    raise Missing(gap("billing", "no send"))
"""


def _tree(root: Path, walk: str = _WALK) -> Path:
    ids = ("E1", "E2", "E3", "E4", "E5", "J1", "P1")
    for name, text in (
        (register.INVENTORY, json.dumps({i: {"title": i} for i in ids})),
        ("tests/scenarios/shared.py", _SHARED),
        ("tests/scenarios/test_walk.py", walk),
        ("tests/scenarios/test_bare.py", "def test_bare() -> None:\n    pass\n"),
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _states(data: dict[str, Any]) -> dict[str, str]:
    return {j.id: j.state for j in data["journeys"]}


def test_each_journey_has_the_state_its_code_shows(tmp_path: Path) -> None:
    data = register.gather(_tree(tmp_path))
    assert _states(data) == {
        "E1": "written",
        "E2": "written",
        "E3": "incomplete",
        "E4": "incomplete",
        "E5": "no scenario",
        "J1": "no scenario",
        "P1": "incomplete",
    }
    stops = next(j for j in data["journeys"] if j.id == "E3")
    assert stops.scenarios[0].gaps == ("[billing] no send",)


def test_what_has_no_mark_is_listed(tmp_path: Path) -> None:
    assert register.gather(_tree(tmp_path))["loose"] == [
        "tests/scenarios/test_bare.py",
        "tests/scenarios/test_walk.py::test_loose (ends in Missing)",
    ]


@pytest.mark.parametrize(
    "mark",
    [
        '"E99"',
        "5",
        '"E1", part=1',
        "NAME",
        '"E1", also=1',
        '"E1", part=True, also=True',
    ],
)
def test_a_wrong_mark_is_an_error(tmp_path: Path, mark: str) -> None:
    walk = f"@pytest.mark.journey({mark})\ndef test_one() -> None:\n    pass\n"
    with pytest.raises(register.JourneyError):
        register.gather(_tree(tmp_path, walk))


def test_an_unread_walk_is_not_judged_and_a_later_part_is_listed_apart(
    tmp_path: Path,
) -> None:
    root = _tree(tmp_path)
    said = dict(register.figures(register.gather(root)))
    assert said["Honestly written"] == ["not judged"] * 3
    walk = "tests/scenarios/test_walk.py::test_whole"

    def read(*classes: str) -> list[str]:
        one = {"classes": list(classes), "typed_rights": False, "finding": False}
        (root / register.HONESTY).write_text(
            json.dumps({"walks": register.read_hash(root), "tests": {walk: one}}),
            encoding="utf-8",
        )
        return dict(register.figures(register.gather(root)))["Honestly written"]

    # E1 and E2 are both played by that one walk
    assert read("5") == ["2 of 5", "0 of 1", "0 of 1"]
    assert read("5", "8") == ["0 of 5", "0 of 1", "0 of 1"]
    assert read("5", "not judged") == ["0 of 5", "0 of 1", "0 of 1"]
    for changed in (
        "tests/scenarios/test_bare.py",
        "packages/some-module/src/some_module/rights.py",
    ):
        assert read("5") == ["2 of 5", "0 of 1", "0 of 1"]
        (root / changed).parent.mkdir(parents=True, exist_ok=True)
        (root / changed).write_text("x = 1\n", encoding="utf-8")
        said = dict(register.figures(register.gather(root)))
        assert said["Honestly written"] == ["not judged"] * 3


def test_a_decided_part_leaves_a_journey_written_and_is_listed_apart(
    tmp_path: Path,
) -> None:
    def walk(journey: str, topic: str, rest: str) -> str:
        return (
            f'@pytest.mark.journey("{journey}")\n'
            "def test_one() -> None:\n"
            f'    later("{topic}", "the rest"{rest})\n'
        )

    said = ', decided="2026-12-27", paper="ruling.md"'
    data = register.gather(_tree(tmp_path, walk("E1", "staff chat", said)))
    assert _states(data)["E1"] == "written"
    assert dict(register.figures(data))["Written, with a part later by decision"] == [
        "1 of 5",
        "0 of 1",
        "0 of 1",
    ]
    assert "- E1 E1: [later, by decision] staff chat" in register.render_page(data)
    for wrong in (
        walk("E1", "refunds", said),
        walk("E1", "staff chat", ""),
        walk("E1", "journey", said),
        walk("J5", "journey", said),
    ):
        with pytest.raises(register.JourneyError):
            register.gather(_tree(tmp_path, wrong))


def test_a_walk_that_ends_in_missing_stays_incomplete_whatever_is_later(
    tmp_path: Path,
) -> None:
    walk = (
        'import pytest\n@pytest.mark.journey("E1")\ndef test_one() -> None:\n'
        '    later("AI", "the insight", decided="2026-12-27", paper="ruling.md")\n'
        '    raise Missing("the rest")\n'
    )
    assert _states(register.gather(_tree(tmp_path, walk)))["E1"] == "incomplete"


def test_the_figures_and_nothing_run_is_not_zero(tmp_path: Path) -> None:
    said = dict(register.figures(register.gather(_tree(tmp_path))))
    assert list(said) == [
        "No scenario",
        "Incomplete",
        "Written",
        "Honestly written",
        "Honestly written, with hired roles only",
        "Written, with rights handed out by the walk",
        "Written, with a part later by decision",
        "Written, without a known stop",
        "Executed",
        "Accepted",
    ]
    assert said["Written"] == ["2 of 5", "0 of 1", "0 of 1"]
    assert said["Executed"] == ["not run"] * 3


def test_a_part_mark_shows_its_own_missing_words(tmp_path: Path) -> None:
    walk = _WALK.replace(
        '@pytest.mark.journey("E3")\n',
        '@pytest.mark.journey("E3")\n@pytest.mark.journey("E5", part=True)\n',
    )
    root = _tree(tmp_path, walk)
    listed = json.loads((root / register.INVENTORY).read_text("utf-8"))
    listed["E5"].update(missing="no transfer", owner="design")
    (root / register.INVENTORY).write_text(json.dumps(listed), encoding="utf-8")
    page = register.render_page(register.gather(root))
    rows = {
        line.split("|")[1].strip(): line for line in page.splitlines() if "|" in line
    }
    assert "[billing] no send" in rows["E3"]
    assert "[billing] no send" not in rows["E5"]
    assert "[design] no transfer" in rows["E5"]


def test_a_walk_again_says_nothing_of_completeness(tmp_path: Path) -> None:
    """D-2312: beside a walk that claims E1 it changes nothing; alone, and
    beside one in part, the journey stays incomplete."""
    again = (
        _WALK
        + """

@pytest.mark.journey("E1", "E4", "E5", also=True)
def test_elsewhere() -> None:
    walk_to_the_end()
"""
    )
    before = _states(register.gather(_tree(tmp_path / "before", _WALK)))
    data = register.gather(_tree(tmp_path / "after", again))
    after = _states(data)
    assert after["E1"] == before["E1"] == register.WRITTEN
    assert after["E4"] == before["E4"] == register.INCOMPLETE
    assert after["E5"] == register.INCOMPLETE
    assert "only walked again" in register.render_page(data)


def test_a_run_counts_passed_and_failed_apart(tmp_path: Path) -> None:
    path = "tests/scenarios/test_walk.py"
    run = {
        "passed": [f"{path}::test_whole"],
        "failed": [f"{path}::test_stops"],
    }
    data = register.gather(_tree(tmp_path), run)
    assert data["executed"]["E1"] == "passed"
    assert data["executed"]["E3"] == "failed"
    assert data["executed"]["E4"] == "not run"


def test_a_yes_without_its_report_cases_and_evidence_is_refused(
    tmp_path: Path,
) -> None:
    """The yes that counts is in ``test_component_register``."""
    root = _tree(tmp_path)
    data = register.gather(root)
    one = next(j for j in data["journeys"] if j.id == "E1")
    _, _, code = register.scenarios(root)
    yes = {
        "by": "owner",
        "on": "2026-12-27",
        "contract": register.fingerprint(root, code, one),
    }
    (root / register.YESES).write_text(json.dumps({"E1": yes}), encoding="utf-8")
    data = register.gather(root)
    assert data["accepted"] == frozenset()
    why = "lacks report, report_digest, run"
    assert data["refused"] == {"E1": why}
    assert f"| no: {why} |" in register.render_page(data)


def test_the_inventory_has_every_journey_once() -> None:
    held = json.loads((register.ROOT / register.INVENTORY).read_text("utf-8"))
    assert list(held) == [
        *(f"E{n}" for n in range(1, 87)),
        *(f"J{n}" for n in range(1, 85)),
        *(f"P{n}" for n in range(1, 10)),
    ]
