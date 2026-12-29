"""D-1787: the company's complaint classes are made and changed on their own
list (written, not run)."""

from __future__ import annotations

from dotmac_kernel.testing.samples import resource_of_kind
from dotmac_ticketing.screens import tickets


def test_new_and_change_stand_on_the_list() -> None:
    made = tickets.COMPLAINT_CLASSES.kind.declared.spec
    codes = {action.code for action in made.actions}
    assert {"create", "change"} <= codes
    assert resource_of_kind("ticket_complaint_class") is tickets.COMPLAINT_CLASSES


def test_the_right_to_make_one_is_the_one_that_administers() -> None:
    spec = tickets.COMPLAINT_CLASSES.kind.declared.spec
    assert spec.action("create").permission == ("ticketing.administer",)
    assert spec.action("change").permission == "ticketing.administer"


def test_the_code_stays_what_it_was_made_with() -> None:
    spec = tickets.COMPLAINT_CLASSES.kind.declared.spec
    assert "code" in {f.name for f in spec.action("create").fields}
    assert "code" not in {f.name for f in spec.action("change").fields}
