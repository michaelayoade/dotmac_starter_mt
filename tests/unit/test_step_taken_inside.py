"""D-1789: a job's step another command takes says so, and truthfully (written,
not run)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.doctype import KindError, action
from dotmac_people.records import LeaveEncashment

from scripts.lifecycle_register import (
    _pressed,
    inside_problem,
    unexplained_job_steps,
)

_SAID = (
    (Asset, "assets", "withdraw", "dotmac_assets.books:withdraw_bought_asset"),
    (
        LeaveEncashment,
        "people",
        "mark_paid",
        "dotmac_people.payroll_fact_calls:encash_paid",
    ),
    (
        LeaveEncashment,
        "people",
        "take_back_paid",
        "dotmac_people.payroll_fact_calls:encash_returned",
    ),
)


@pytest.mark.parametrize(("model", "owner", "code", "name"), _SAID)
def test_the_three_say_where_they_are_taken(model, owner, code, name) -> None:
    step = next(a for a in model.__kind__.lifecycle.actions if a.code == code)
    assert step.job_only and step.inside == (name,)
    assert inside_problem(name, model, owner, code) == ""


@pytest.mark.parametrize(
    ("name", "code", "words"),
    [
        ("dotmac_people.books:x", "withdraw", "own package"),
        ("dotmac_assets.books:nothing", "withdraw", "nothing is named"),
        ("dotmac_assets.books:withdraw_bought_asset", "move", "does not take"),
    ],
)
def test_a_false_word_is_refused(name, code, words) -> None:
    assert words in inside_problem(name, Asset, "assets", code)


def test_only_a_jobs_step_says_it() -> None:
    with pytest.raises(KindError):
        action(
            "end",
            "End",
            right="x.y.change",
            from_states=("open",),
            inside=("dotmac_assets.books:withdraw_bought_asset",),
        )


def test_a_word_read_from_the_files_own_table_counts() -> None:
    name = "dotmac_assets.books:_move_book"
    for code in ("derecognize", "reopen"):
        assert inside_problem(name, AssetBook, "assets", code) == ""
    assert "does not take" in inside_problem(name, AssetBook, "assets", "dispose")


def test_the_kept_presses_steps_are_read_where_the_job_presses_them() -> None:
    pressed = _pressed()
    for word in ("send_back", "send_back_to_planner", "take_back_earning"):
        assert ("dotmac_work_orders", f"finish_{word}") in pressed


def test_a_jobs_step_nobody_takes_is_found() -> None:
    step = SimpleNamespace(code="nobody_presses", job_only=True, follows="", inside=())
    kind = SimpleNamespace(lifecycle=SimpleNamespace(actions=(step,)))
    found = unexplained_job_steps([("assets.asset", kind, Asset)])
    assert found == ["assets.asset.nobody_presses"]
