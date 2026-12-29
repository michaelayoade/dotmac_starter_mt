"""A ground runs a command without its right, only where both sides say so.
Written, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import commands, contributions
from dotmac_kernel.errors import ForbiddenError


@pytest.mark.parametrize(
    ("listed", "declared", "actor_type"),
    [
        ((), True, "user"),  # the command takes no ground
        (("approvals.clearance",), False, "user"),  # nobody can check it
        (("approvals.clearance",), True, "system"),  # no named job
    ],
)
def test_a_ground_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    listed: tuple[str, ...],
    declared: bool,
    actor_type: str,
) -> None:
    check = (lambda *_, **__: None) if declared else None
    monkeypatch.setattr(contributions, "command_ground", lambda _: check)
    with pytest.raises(ForbiddenError):
        commands._on_ground(
            SimpleNamespace(actor_id="someone"),  # type: ignore[arg-type]
            SimpleNamespace(grounds=listed),  # type: ignore[arg-type]
            commands.Ground("approvals.clearance", uuid4()),
            actor_type,
        )
