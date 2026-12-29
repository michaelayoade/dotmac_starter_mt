"""What no rule may run is refused where it is declared and where it is wired."""

from __future__ import annotations

import pytest
from dotmac_kernel.doctype import KindError, action


@pytest.mark.parametrize(
    ("code", "right"),
    [
        ("approve", "zz.records.change"),
        ("send", "zz.records.approve"),
        ("reverse", "zz.records.change"),
        ("record_payment", "zz.records.change"),
        ("set_bank_account", "zz.records.change"),
        ("grant", "zz.records.change"),
        ("change", "zz.roles.manage"),
        ("post", "zz.records.change"),
    ],
)
def test_a_money_approval_or_rights_action_is_closed_to_rules(
    code: str, right: str
) -> None:
    with pytest.raises(KindError):
        action(code, "No", right=right, from_states=["draft"], by_rule=True)


def test_an_ordinary_action_may_be_opened_to_rules() -> None:
    opened = action(
        "assign", "Assign", right="zz.records.change", from_states=["new"], by_rule=True
    )
    assert opened.by_rule
