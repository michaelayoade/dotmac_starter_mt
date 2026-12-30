"""The words at the customer and selling points (12.6, B3): no point worded
here ever leaves an entry out."""

from __future__ import annotations

from importlib import import_module

import pytest

MODULES = (
    "dotmac_campaigns.manifest",
    "dotmac_customers.manifest",
    "dotmac_inbox_operations.screens.manifest",
    "dotmac_party.manifest",
    "dotmac_reseller_management.manifest",
    "dotmac_sales.manifest",
    "dotmac_service_changes.manifest",
    "dotmac_services.manifest",
    "dotmac_ticketing.screens.manifest",
)

# others word these
NOT_WORDED = {
    "campaigns.approvals",
    "campaigns.audience_sources",
    "campaigns.adverts",
    "campaigns.tasks",
    "inbox.made_from_conversation",
}


# going on is right and the answer is honest ("unknown")
LEFT_OUT = {"sales.coverage"}


@pytest.mark.parametrize("name", MODULES)
def test_what_is_worded_refuses(name: str) -> None:
    points = import_module(name).module.extension_points
    for point in points:
        if point.name in NOT_WORDED:
            continue
        for ask in point.asks or ():
            said = "leave_out" if point.name in LEFT_OUT else "refuse"
            assert ask.fails == said, point.name


@pytest.mark.parametrize(
    "name, call",
    [("customers.portal_accounts", "target"), ("customers.leaving_reasons", "reasons")],
)
def test_the_calls_of_the_pair_and_of_the_object_are_named(name: str, call) -> None:
    points = import_module("dotmac_customers.manifest").module.extension_points
    point = next(p for p in points if p.name == name)
    assert [ask.attr for ask in point.asks] == [call]


def test_the_kept_call_still_has_its_right() -> None:
    """A callable object that is wrapped whole loses its attributes."""
    from dotmac_subscriptions.contract_end import LEAVING_REASONS

    assert LEAVING_REASONS.right and LEAVING_REASONS.reasons
