"""Modules put together and apart, the sets computed from what they declare
(``dotmac_kernel.testing.compositions``). One process for each. Level 1, "it
loads": no database.

No set is skipped. One the kit says does not apply (a module that always stays
on is never off or absent) is no case; an application that isn't composed yet
(``composition_declared.APPLICATIONS``) stands in that list and is reported NOT
RUN by the gates; any other set that can't be made fails. What is left out is
said when the cases are collected.

``COMPOSITIONS_PART=2-of-20`` takes one part of the sets, for a run in several jobs
(`scripts/test_levels.py`); without it all of them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from dotmac_kernel.testing.compositions import APPLICATION, STAYS_ON

from tests.composition_case import set_key
from tests.composition_declared import APPLICATIONS

ROOT = Path(__file__).resolve().parents[1]
_NOWHERE = "postgresql+psycopg://x:x@127.0.0.1:1/x"


def _run(
    script: str, *args: str, feed: str | None = None, database: str = _NOWHERE
) -> Any:
    env = {
        **os.environ,
        "DATABASE_URL": database,
        "PLATFORM_DATABASE_URL": database,
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "PYTHONPATH": os.pathsep.join(
            [
                str(ROOT / "tests"),
                str(ROOT),
                *(str(p) for p in sorted(ROOT.glob("packages/*/src"))),
            ]
        ),
    }
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / script), *args],
        cwd=ROOT,
        env=env,
        input=feed,
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@cache
def _listed() -> dict[str, Any]:
    return _run("tests/composition_case.py", "list")


def left_out(
    cases: list[dict[str, Any]], not_made: dict[str, str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """(the sets that are cases, what to say of the others)."""
    waiting = {f"{APPLICATION}:{name}" for name in not_made}
    held, no_case, later = [], {}, []
    for case in cases:
        if case["reason"].startswith(STAYS_ON):
            no_case.setdefault(case["reason"], []).append(case["name"])
        elif case["name"] in waiting:
            later.append(f"NOT RUN {case['name']}: not made yet: {case['reason']}")
        else:
            held.append(case)
    said = [
        f"NO CASE, does not apply ({reason}): {len(names)}: {', '.join(names)}"
        for reason, names in sorted(no_case.items())
    ]
    return held, said + later


def _distinct(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One case per set; several names of one set are run once."""
    seen: dict[str, dict[str, Any]] = {}
    for case in cases:
        seen.setdefault(set_key(case), case)
    return list(seen.values())


def one_part(cases: list[dict[str, Any]], said: str) -> list[dict[str, Any]]:
    """Every n-th set, so that each part has its share of the large ones."""
    if not said:
        return cases
    at, _, of = said.partition("-of-")
    if not (at.isdecimal() and of.isdecimal() and 1 <= int(at) <= int(of)):
        raise ValueError(f"COMPOSITIONS_PART is like 2-of-16, not {said!r}")
    return cases[int(at) - 1 :: int(of)]


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "case" in metafunc.fixturenames:
        held, said = left_out(_listed()["cases"], APPLICATIONS)
        if report := metafunc.config.pluginmanager.get_plugin("terminalreporter"):
            for line in said:
                report.write_line(line)
        # by name: the jobs of one run must cut the same list
        cases = _distinct(sorted(held, key=lambda case: str(case["name"])))
        cases = one_part(cases, os.environ.get("COMPOSITIONS_PART", ""))
        metafunc.parametrize("case", cases, ids=[case["name"] for case in cases])


def test_a_composition_loads_and_needs_nothing_it_does_not_hold(case) -> None:
    assert not case["reason"], f"{case['name']} cannot be made: {case['reason']}"
    listed = {k: v for k, v in _listed().items() if k != "cases"}
    said = _run(
        "tests/composition_case.py",
        "load",
        feed=json.dumps({"listed": listed, "case": case}),
    )
    assert said["error"] is None
    assert said["offered"] == {"still_offered": [], "lost": []}
    assert [i for i in said["imports"] if not i["through"]] == []


def test_the_parts_hold_every_set_once() -> None:
    cases = [{"name": str(number)} for number in range(35)]
    parts = [one_part(cases, f"{at}-of-16") for at in range(1, 17)]
    assert all(parts)
    assert sorted(c["name"] for part in parts for c in part) == sorted(
        c["name"] for c in cases
    )
    assert one_part(cases, "") == cases
    for wrong in ("0-of-16", "17-of-16", "2", "a-of-b"):
        with pytest.raises(ValueError, match="COMPOSITIONS_PART"):
            one_part(cases, wrong)


def test_a_set_that_cannot_be_made_is_a_failure() -> None:
    def made(name: str, reason: str) -> dict[str, Any]:
        return {"name": name, "reason": reason}

    broken = made("pair:a+b", "no module a")
    unlisted = made("application:other", "comes later: nobody listed it")
    held, said = left_out(
        [
            broken,
            unlisted,
            made("off:people", f"{STAYS_ON}people"),
            made("application:erp", "comes later: ERP's"),
        ],
        {"erp": "comes later: ERP's"},
    )
    assert held == [broken, unlisted]
    assert [line.split()[0] for line in said] == ["NO", "NOT"], said
    for case in held:
        with pytest.raises(AssertionError, match="cannot be made"):
            test_a_composition_loads_and_needs_nothing_it_does_not_hold(case)
