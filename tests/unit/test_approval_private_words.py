"""An own record's private words reach only the person asked to decide it now.

A colleague with the same role who is not asked gets nothing: the step here
names one person, and both hold the right.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_approvals import processes
from dotmac_approvals.process_contracts import RunState, StepKind, StepState
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize("asked", [True, False])
def test_only_who_is_asked_decides_now(
    monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    named, colleague = uuid4(), uuid4()
    step = SimpleNamespace(state=StepState.OPEN, kind=StepKind.APPROVAL)
    monkeypatch.setattr(processes, "_steps", lambda db, run: [step])
    monkeypatch.setattr(
        processes, "_asked_now", stand_in(processes._asked_now, lambda *args: {named})
    )
    run = SimpleNamespace(state=RunState.OPEN)

    person = named if asked else colleague
    assert processes.decides_now(None, run, None, None, person) is asked


def test_a_finished_run_is_decided_by_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    monkeypatch.setattr(
        processes, "_asked_now", stand_in(processes._asked_now, lambda *args: {person})
    )
    run = SimpleNamespace(state=RunState.COMPLETED)
    assert not processes.decides_now(None, run, None, None, person)
