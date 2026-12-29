"""What another audience picks is offered by the module and asked again when
saved; a linked record's actions are drawn only where the company says."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.doctype_resource import LinkedActions, linked_actions


def test_nothing_is_drawn_without_a_link_or_where_the_company_says_no() -> None:
    row = SimpleNamespace(plan_id=None)
    item = SimpleNamespace(own_linked=(LinkedActions("plan_id", ("pause",)),))
    assert linked_actions(None, item, row) == []
    off = SimpleNamespace(
        own_linked=(LinkedActions("plan_id", ("pause",), offered=lambda ctx: False),)
    )
    assert linked_actions(None, off, SimpleNamespace(plan_id=uuid4())) == []


def test_a_picked_value_that_was_not_offered_is_refused() -> None:
    from dotmac_kernel.doctype_resource import _picked_from
    from dotmac_kernel.lists import ActionField, _check_field
    from dotmac_kernel.web_surfaces import LocalizedText

    asked = {"plan": (ActionField("plan", LocalizedText("made.plan", "Plan")), str)}
    picked, _ = _picked_from(asked, {"plan": lambda ctx: (("A", "Plan A"),)})["plan"]
    assert _check_field(None, picked, "A", None) == ("A", None)
    assert _check_field(None, picked, "B", None)[0] is None
    with pytest.raises(ValueError):
        _picked_from(asked, {"other": lambda ctx: ()})
