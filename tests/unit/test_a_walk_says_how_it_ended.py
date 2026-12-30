"""Run 52644486358: a walk of Books failed and the case showed stderr alone, where
the application writes nothing once it is built. Written new, not run."""

from __future__ import annotations

import subprocess

import pytest

from tests.scenarios.said_steps import STEP
from tests.scenarios.small_application import how_it_ended


@pytest.mark.parametrize(
    ("code", "ended"), [(1, "begun: exit 1"), (-11, "begun: stopped by SIGSEGV")]
)
def test_the_end_of_a_walk_is_all_said(code: int, ended: str) -> None:
    said = how_it_ended(
        "begun",
        subprocess.CompletedProcess(
            ["walk"], code, f"{STEP}GET /admin/\nthe page's fault\n", "the traceback\n"
        ),
    )
    assert said.splitlines()[:3] == [ended, "-- its last steps", f"{STEP}GET /admin/"]
    assert "the page's fault" in said and "the traceback" in said
