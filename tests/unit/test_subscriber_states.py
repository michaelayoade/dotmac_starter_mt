"""One subscription's state for the return, from its services on the day."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_subscriptions.subscribers import _served, _state_of


def _service(state: str | None, unknown: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(state=state, unknown=unknown)


@pytest.mark.parametrize(
    ("services", "said"),
    [
        ([_service("suspended")], "suspended"),
        ([_service("ended"), _service("running")], "running"),
        ([_service("paused"), _service("suspended")], "suspended"),
        ([_service(None, "recorded_later")], "recorded_later"),
        ([_service(None, "no_line")], "unknown"),
        ([_service("ended")], "ended"),
        ([_service("ended"), _service(None, "no_line")], "unknown"),
        ([_service("ordered")], "ordered"),
        ([_service("ended"), _service("ordered")], "ended"),
    ],
)
def test_the_state_of_a_subscription(services: list, said: str) -> None:
    assert _served(services) == said


def test_a_plan_that_gives_a_service_and_has_none_is_not_running() -> None:
    assert _state_of({}, "c", "active", True) == "no_service"
    assert _state_of({}, "c", "active", False) == "running"
    # nobody keeps services: the subscription's own state stands
    assert _state_of(None, "c", "suspended", True) == "suspended"
