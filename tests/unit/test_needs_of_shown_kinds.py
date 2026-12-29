"""What a person of a company must have been given (``shown_to(needs=)``).
Written, not run."""

from __future__ import annotations

import pytest
from dotmac_kernel.datasets import ShownTo
from dotmac_kernel.doctype import KindError, shown_to
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER


def _shown(audience: str = CUSTOMER, **said: object):
    given = {"fields": ("name",), "account": "customer_id", **said}
    return shown_to(audience, **given)  # type: ignore[arg-type]


def test_a_word_not_named_needs_the_persons_own_account() -> None:
    said = _shown(needs="services", actions=("renew",), acting={"renew": "requests"})
    assert said.need_for("renew") == "requests"
    assert said.need_for("change") is None


@pytest.mark.parametrize(
    "said",
    [
        {"needs": "everything"},
        {"needs": "money", "audience": RESELLER},
        {"needs": "money", "account": ""},
        {"acting": {"create": "requests"}, "creates": ("name",)},
        {"needs": "money", "acting": {"renew": "requests"}},
        {"own_only": "theirs alone", "needs": "money"},
        {"own_only": "theirs alone", "audience": RESELLER},
        {"own_only": "theirs alone", "account": ""},
    ],
)
def test_a_wrong_declaration_stops_the_start(said: dict) -> None:
    with pytest.raises(KindError):
        _shown(**said)


def test_own_accounts_only_opens_nothing_more() -> None:
    """The word is for the start's list; the view stays the owner's own."""
    said, silent = _shown(own_only="theirs alone"), _shown()
    assert said.needs == silent.needs == ""
    assert said.need_for("create") == silent.need_for("create")


def test_data_refuses_a_need_of_anybody_but_customers() -> None:
    with pytest.raises(ValueError, match="need"):
        ShownTo(RESELLER, "x.read", need="money")
