"""A list page draws the list's own create action for who may use it, and for
nobody else (D-2316). Built from the list's declaration, no page of its own."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.lists import ActionSpec, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_staff_workspace.list_ops import _list_action
from dotmac_staff_workspace.list_routes import _create_actions


def _nothing(*_given: object) -> None:
    return None


def _action(code: str, right: str, **more: object) -> ActionSpec:
    return ActionSpec(code, T(f"probe.a.{code}", code), right, _nothing, **more)


_ACTIONS = (
    _action("create", "probe.create", on="list"),
    _action("bring_in", "probe.bring_in", on="list"),
    _action("switched_off", "probe.create", on="list", when=lambda ctx: False),
    _action("close", "probe.create"),  # one record's, never a head button
)


def _buttons(*held: str) -> list[dict[str, str]]:
    state = SimpleNamespace()
    opened = SimpleNamespace(
        spec=SimpleNamespace(code="probe.list", actions=_ACTIONS),
        holds=lambda right: right in held,
        label=lambda text: text.default,
        links=SimpleNamespace(form=lambda code: f"/probe/form/{code}"),
        ctx=ListContext.__new__(ListContext),
        request=SimpleNamespace(app=SimpleNamespace(state=state)),
    )
    return _create_actions(opened)  # type: ignore[arg-type]


def test_who_holds_the_right_is_offered_the_lists_own_create() -> None:
    assert _buttons("probe.create") == [
        {"label": "create", "href": "/probe/form/create", "variant": "primary"}
    ]
    both = _buttons("probe.create", "probe.bring_in")
    assert [b["variant"] for b in both] == ["primary", "secondary"]


def test_without_the_right_nothing_is_drawn() -> None:
    assert _buttons() == []
    assert _buttons("probe.read") == []


def test_the_form_and_the_press_ask_what_the_button_asks() -> None:
    """D-2316: ``when`` off is no form either."""
    opened = SimpleNamespace(
        spec=SimpleNamespace(actions=_ACTIONS),
        holds=lambda right: True,
        ctx=None,
    )
    assert _list_action(opened, "create") is _ACTIONS[0]  # type: ignore[arg-type]
    assert _list_action(opened, "switched_off") is None  # type: ignore[arg-type]
