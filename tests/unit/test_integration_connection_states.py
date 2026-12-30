"""A connection's state changes only as :mod:`dotmac_integration.lifecycle`
allows, whoever asks."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_integration import lifecycle


@pytest.mark.parametrize(
    ("state", "command"),
    [
        ("quarantined", lifecycle.disable),
        ("retired", lifecycle.disable),
        ("retired", lifecycle.quarantine),
        ("retired", lifecycle.retire),
    ],
)
def test_what_may_not_happen_is_refused(state, command) -> None:
    connection = SimpleNamespace(state=state)
    with pytest.raises(lifecycle.LifecycleError):
        command(None, connection, reason="made up")
    assert connection.state == state
