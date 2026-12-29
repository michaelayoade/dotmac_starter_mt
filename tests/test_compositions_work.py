"""Level 2, "it works": every composition's own surfaces, on PostgreSQL.

The cases come from ``composition_work.work_cases``: one per composition and
surface that has something. Each runs in a process of its own. Needs
``TEST_COMPOSITION_DATABASE_URL`` (a database migrated for every module, owned
by a role row security does not hide from) and
``TEST_COMPOSITION_APP_DATABASE_URL`` (the same one, as the app's role).

``TEST_COMPOSITION_KINDS`` (comma separated) picks composition kinds, for the
run that always happens.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from tests.composition_work import work_cases
from tests.test_compositions import _listed, _run


def _asked() -> list[dict[str, Any]]:
    kinds = set(filter(None, os.getenv("TEST_COMPOSITION_KINDS", "").split(",")))
    return [
        work
        for work in work_cases(_listed())
        if not kinds or work["case"]["kind"] in kinds
    ]


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "work" in metafunc.fixturenames:
        cases = _asked()
        metafunc.parametrize("work", cases, ids=[case["id"] for case in cases])


def test_a_composition_works(work: dict[str, Any]) -> None:
    app = os.getenv("TEST_COMPOSITION_APP_DATABASE_URL")
    if not os.getenv("TEST_COMPOSITION_DATABASE_URL") or not app:
        pytest.skip("TEST_COMPOSITION_(APP_)DATABASE_URL not set")
    listed = {k: v for k, v in _listed().items() if k != "cases"}
    said = _run(
        "tests/composition_work.py",
        feed=json.dumps({"listed": listed, "case": work}),
        database=app,
    )
    assert said["ran"], "nothing was checked"
    assert said == {**said, "failed": [], "imports": [], "wrote_outside": []}
