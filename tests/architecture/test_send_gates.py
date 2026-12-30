"""Every contract a connector carries out by provisioning has a gate in Starter
(``scripts/send_gates.py``, D-2614). Written new, not run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.send_gates import Given, lines_of

ROOT = Path(__file__).resolve().parents[2]
_CARRIED = {"made.up.change.v1": {"made_up"}}


def test_no_connector_of_the_tree_sends_without_a_gate() -> None:
    # a process of its own: it puts every package on the path and may stand in
    # a library that isn't installed
    done = subprocess.run(  # noqa: S603 - this interpreter on a file of this tree
        [sys.executable, str(ROOT / "scripts" / "send_gates.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert "FAULT" not in done.stdout
    # it read them: the one it was written for, and one of network control's
    for contract in ("mail.account.v1 (mailcow)", "router.row.change.v1 (routeros)"):
        assert f"{contract}: asked by" in done.stdout


def _asker(**more: frozenset[str]) -> Given:
    return Given("staff", frozenset({"staff"}), frozenset(_CARRIED), **more)


@pytest.mark.parametrize(
    ("manifests", "said"),
    [
        ([_asker()], "NO GATE: staff asks for it"),
        # a gate for something else
        ([_asker(gates=frozenset({"other.v1"}))], "NO GATE: staff asks for it"),
        # it goes missing where the application has no "pages"
        (
            [
                _asker(),
                Given(
                    "staff_link",
                    frozenset({"staff", "integration", "pages"}),
                    gates=frozenset(_CARRIED),
                    joins=frozenset({"staff", "integration", "pages"}),
                ),
            ],
            "NO GATE where staff is without what staff_link joins",
        ),
    ],
    ids=["none", "another contract's", "in a link that may be absent"],
)
def test_a_contract_without_its_gate_is_a_fault(
    manifests: list[Given], said: str
) -> None:
    assert lines_of(_CARRIED, manifests) == [
        (True, f"made.up.change.v1 (made_up): {said}")
    ]


@pytest.mark.parametrize(
    "manifests",
    [
        [_asker(gates=frozenset(_CARRIED))],
        [
            _asker(),
            Given(
                "staff_link",
                frozenset({"staff", "integration"}),
                gates=frozenset(_CARRIED),
                joins=frozenset({"staff", "integration"}),
            ),
        ],
        [],  # nobody asks for it: it can't be sent
    ],
    ids=["its own", "its link with the integrator", "not asked for"],
)
def test_a_contract_with_its_gate_or_that_nobody_asks_for_is_none(
    manifests: list[Given],
) -> None:
    ((fault, _),) = lines_of(_CARRIED, manifests)
    assert not fault
