"""The capability every list read from another app uses is declared once, and it
holds what the connector hands on. Written new, not run.
"""

from __future__ import annotations

from inspect import signature
from typing import Any

import pytest
from dotmac_connector_app_feed import CAPABILITY
from dotmac_connector_app_feed.client import parse_config
from dotmac_connector_app_feed.plugin import _event
from dotmac_integration.app_feed import FeedItem
from dotmac_integration.capability_registry import CapabilityPayloadRejected

from app.example.capabilities import contracts

_CHANGE: dict[str, Any] = {
    "source_application": "made_up_app",
    "resource": "daily_totals",
    "id": "one",
    "version": 1,
    "updated_at": "2026-01-02T03:04:05+00:00",
    "deleted": False,
    "record": {"number": 1},
}
_REMOVED: dict[str, Any] = {
    **{k: v for k, v in _CHANGE.items() if k != "record"},
    "deleted": True,
    "deleted_at": None,
}


def _declared() -> Any:
    [found] = [c for c in contracts() if c.capability_id == CAPABILITY]
    return found


def test_the_composed_list_holds_the_reading_of_another_apps_list_once() -> None:
    assert _declared().owner.module == "integration"


def test_a_record_and_a_removal_fit_it() -> None:
    _declared().require_observation(_CHANGE)
    _declared().require_observation(_REMOVED)


def test_a_change_with_the_publishers_restore_mark_fits_it() -> None:
    _declared().require_observation({**_CHANGE, "restore": "mark-1"})
    _declared().require_observation({**_REMOVED, "restore": "mark-1"})


@pytest.mark.parametrize(
    "item",
    [
        FeedItem("one", 1, _CHANGE["updated_at"], False, {"number": 1}),
        FeedItem("one", 2, _CHANGE["updated_at"], True),
    ],
)
def test_what_the_connector_hands_on_fits_it(item: FeedItem) -> None:
    settings = parse_config(
        {"address": "192.0.2.10", "port": 443, "source_application": "made_up_app"}
    )
    # where the connector takes the publisher's restore mark, hand it one
    marked = ("mark-1",) if "restore" in signature(_event).parameters else ()
    event = _event(settings, "daily_totals", item, *marked)
    _declared().require_observation(event.payload)


@pytest.mark.parametrize(
    "said",
    [
        {**_CHANGE, "more": "x"},
        {k: v for k, v in _CHANGE.items() if k != "record"},
        {**_CHANGE, "deleted_at": None},
        {**_REMOVED, "record": {}},
        {**_CHANGE, "version": -1},
        {**_CHANGE, "restore": ""},
        {**_CHANGE, "source_application": ""},
    ],
)
def test_anything_else_is_refused(said: dict[str, Any]) -> None:
    with pytest.raises(CapabilityPayloadRejected):
        _declared().require_observation(said)
