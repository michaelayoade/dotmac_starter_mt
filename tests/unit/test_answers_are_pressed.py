"""Every action that shows its answer first is pressed with the seal of that
answer by a walk or a case, or it is named here (D-1475: a command that never
confirms fails only at that press). There is no list of actions let off. A walk
presses with the seal through the journey's ``act``, ``carry_out`` and
``_press`` only; a straight ``run_action`` reads no answer and counts nothing.

The walks are read, not run, by scripts/walk_presses.py, in a program of its
own: it composes the application with stand-ins that no other test may see.
Written new, not run.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

_READ = """
import gc, json
from scripts import walk_presses
modules = walk_presses.load()
reader = walk_presses.Reader()
from dotmac_kernel.lists import ListSpec
from tests.unit.test_answers_are_pressed import counted, shown_first
# the roads that take the seal along are told apart from the straight ones
walk_presses._PRESSES[("tests.scenarios.journey", "_press")] = "sealed"
walk_presses._PRESSES[("dotmac_kernel.record_actions", "carry_out")] = "straight"
reader._sealed, reader._straight = reader._run_action, reader._step
pressed = set()
road = [""]
judged, press = reader.samples.pressed, reader.press
def pressing(how, *rest):
    road.append(how)
    try:
        press(how, *rest)
    finally:
        road.pop()
def noted(what, **asked):
    pressed.update(counted(road[-1], what, reader.samples.resource_of_kind))
    return judged(what, **asked)
reader.press, reader.samples.pressed = pressing, noted
for module in modules:
    if module.__name__.rsplit(".", 1)[-1].startswith("test_"):
        reader.walk(module)
declared = shown_first(o for o in gc.get_objects() if isinstance(o, ListSpec))
print("READ " + json.dumps({"declared": sorted(declared), "pressed": sorted(pressed)}))
"""


def shown_first(specs: Iterable[Any]) -> set[str]:
    """``list.action`` of every action that works an answer out before it saves."""
    return {
        f"{spec.code}.{action.code}"
        for spec in specs
        for action in spec.actions
        if action.works_out is not None
    }


#: the reader's names for the journey's roads that confirm with the seal
SEALED = frozenset({"act", "step", "sealed"})


def counted(how: str, what: str, resource: Any) -> set[str]:
    """``list.action`` of a press that confirmed what it was shown. A step of a
    record is noted under its kind's code, and declared under its list's."""
    if how not in SEALED:
        return set()
    code, action = what.rsplit(".", 1)
    item = resource(code)
    return {what if item is None else f"{item.kind.declared.spec.code}.{action}"}


def test_only_a_press_with_the_seal_is_counted() -> None:
    listed = SimpleNamespace(
        kind=SimpleNamespace(
            declared=SimpleNamespace(spec=SimpleNamespace(code="module.record"))
        )
    )
    held = {"record": listed}.get
    assert counted("step", "record.send", held) == {"module.record.send"}
    assert counted("act", "module.record.send", held) == {"module.record.send"}
    assert counted("run_action", "module.record.send", held) == set()
    assert counted("straight", "record.send", held) == set()


def test_an_action_nothing_presses_is_found() -> None:
    planted = SimpleNamespace(
        code="planted.record",
        actions=(
            SimpleNamespace(code="shows", works_out=lambda *_: None),
            SimpleNamespace(code="plain", works_out=None),
        ),
    )
    assert shown_first([planted]) - set() == {"planted.record.shows"}


@pytest.mark.slow
def test_every_answer_shown_first_is_pressed_with_its_seal() -> None:
    from tests.unit.test_answers_confirmed import CASES

    done = subprocess.run(  # noqa: S603 - this program, this text
        [sys.executable, "-c", _READ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    read = json.loads(
        next(
            line for line in done.stdout.splitlines() if line.startswith("READ ")
        ).removeprefix("READ ")
    )
    assert read["declared"], "no action was found at all"
    unproven = sorted(set(read["declared"]) - set(read["pressed"]) - set(CASES))
    assert not unproven, (
        "no walk or case presses these with the seal of their answer:\n"
        + "\n".join(unproven)
    )
