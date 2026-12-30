"""D-1367: the test kit offers a day only where a record's page asks one, and
the walk reader says a call straight into a module, which no page offers.
Written, not run.

The reader runs in a program of its own: it composes the application with
stand-ins that no other test may see.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import dotmac_assets.actions  # noqa: F401 - wires the disposal's steps
import pytest
from dotmac_assets.models import AssetDisposal
from dotmac_kernel.record_actions import wired_commands
from dotmac_kernel.testing import samples

ROOT = Path(__file__).resolve().parents[2]

_STRAIGHT = """
import ast, json
from types import SimpleNamespace
from scripts import walk_presses
walk_presses.compose_app()
from dotmac_billing.portal_payments import add_money
reader = walk_presses.Reader()
reader.value(
    ast.parse("add_money(clerk)", mode="eval").body,
    {"add_money": add_money, "clerk": walk_presses.Actor("clerk")},
    SimpleNamespace(__file__="planted.py"),
    0,
)
said = [[at, what] for held in reader.calls.values() for _, at, what, _ in held]
print("READ " + json.dumps(said))
"""


def test_a_day_is_offered_only_where_the_step_reverses() -> None:
    books = {
        command.name.rpartition(".")[2]
        for command in wired_commands()
        if command.record is AssetDisposal
        and command.booking
        and not command.booking.reverses
    }
    assert books == {"book"}, "no step here books without reversing"
    offered, _ = samples.record_action_boxes(AssetDisposal, "book")
    assert "day" not in offered
    with pytest.raises(samples.NotOffered, match="does not offer day"):
        samples.pressed("book", offered=offered, given={"day": "2026-01-02"})
    assert "day" in samples.record_action_boxes(AssetDisposal, "reverse")[0]


def test_a_call_straight_into_a_module_is_said() -> None:
    done = subprocess.run(  # noqa: S603 - this program, this text
        [sys.executable, "-c", _STRAIGHT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    read = next(x for x in done.stdout.splitlines() if x.startswith("READ "))
    assert json.loads(read.removeprefix("READ ")) == [
        ["planted.py:1", "dotmac_billing.portal_payments.add_money"]
    ]
