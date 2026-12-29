"""An action that hands over a value once says so, and only such an action."""

from __future__ import annotations

import pytest
from dotmac_kernel.list_action import ActionForbidden, _declared_once
from dotmac_kernel.lists import ActionSpec, ListSpecError
from dotmac_kernel.record_actions import ShownOnce, give, taking
from dotmac_kernel.web_surfaces import LocalizedText

_WORD = LocalizedText("probe.once", "Make a key")


def _action(**more: object) -> ActionSpec:
    return ActionSpec("make", _WORD, "probe.manage", lambda *a: None, **more)


@pytest.mark.parametrize(
    "more",
    [
        {"bulk": True, "confirm": _WORD},
        {"works_out": lambda *a: None, "confirm": _WORD},
    ],
)
def test_not_on_many_rows_and_not_previewed(more: dict[str, object]) -> None:
    with pytest.raises(ListSpecError):
        _action(shows_once=True, **more)


def test_the_value_is_taken_only_from_a_declaring_action() -> None:
    shown = ShownOnce("Key", "made-up")
    with taking() as held, _declared_once(False), pytest.raises(ActionForbidden):
        give("make", lambda: shown)
    with taking() as held, _declared_once(True):
        give("make", lambda: shown)
    assert held == [shown]
