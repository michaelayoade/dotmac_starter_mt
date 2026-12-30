"""New definitions are complete; old ones never get less complete."""

from __future__ import annotations

from scripts.completeness_check import PARTS, refusals


def _held(**records: list[str]) -> dict[str, dict[str, list[str]]]:
    return {part: records if part == "records" else {} for part in PARTS}


def test_an_open_old_record_stays_allowed() -> None:
    assert refusals(_held(a=["remove"]), _held(a=["remove"])) == []


def test_a_new_record_must_be_complete() -> None:
    assert refusals(_held(), _held(b=[])) == []
    assert any(
        "new record b" in line for line in refusals(_held(), _held(b=["remove"]))
    )


def test_an_answer_is_not_lost_even_where_another_is_given() -> None:
    found = refusals(_held(a=["remove"]), _held(a=["restore"]))
    assert found == ["a lost its answer to restore"]


def test_the_number_of_not_said_never_rises() -> None:
    found = refusals(_held(a=["remove"]), _held(a=["remove", "restore"]))
    assert any("rose from 1 to 2" in line for line in found)
