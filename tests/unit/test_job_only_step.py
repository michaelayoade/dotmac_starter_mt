"""A step only a job takes is nobody's button (not run)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import commands
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype import KindError, action
from dotmac_kernel.exceptions import ForbiddenError


def test_it_is_taken_by_no_rule_and_asks_nothing() -> None:
    step = action(
        "paid", "Paid", right="x.order.paid", from_states=("waiting",), job_only=True
    )
    assert step.job_only and not step.by_rule
    with pytest.raises(KindError):
        action(
            "paid",
            "Paid",
            right="x.order.paid",
            from_states=("waiting",),
            job_only=True,
            by_rule=True,
        )


@pytest.mark.parametrize(
    ("job", "actor_type", "refused"),
    [(None, "user", True), ("j", "user", True), ("j", "system", False)],
)
def test_nobody_behind_it_and_a_job_running(
    monkeypatch: pytest.MonkeyPatch, job: str | None, actor_type: str, refused: bool
) -> None:
    monkeypatch.setattr(commands, "running_job", lambda: job)
    command = SimpleNamespace(
        job_only=True,
        person_only=False,
        on_report=False,
        needs_reason=False,
        bookings=lambda: (),
    )
    key = Key("job", "k")
    if refused:
        with pytest.raises(ForbiddenError):
            commands._by_hand(command, actor_type, key, None)
    else:
        commands._by_hand(command, actor_type, key, None)
