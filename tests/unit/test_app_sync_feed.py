"""What a publisher sends and what the reader expects are the same names."""

from __future__ import annotations

import dotmac_app_sync
import pytest
from dotmac_app_sync import EnvelopeInvalid
from dotmac_integration import app_feed


@pytest.mark.parametrize(
    "name",
    [
        "FEED_FORMAT",
        "FORMAT_HEADER",
        "KEY_HEADER",
        "MAX_CURSOR_LENGTH",
        "RESOURCE_HEADER",
        "SOURCE_HEADER",
    ],
)
def test_publisher_and_reader_use_the_same_name(name) -> None:
    assert getattr(dotmac_app_sync, name) == getattr(app_feed, name)


def test_publisher_and_reader_use_the_same_path() -> None:
    for resource in ("things", "staff-status", "a_1"):
        assert dotmac_app_sync.feed_path(resource) == app_feed.feed_path(resource)


@pytest.mark.parametrize("resource", ["../other", "", "a" * 101, "a/b"])
def test_both_refuse_other_text(resource) -> None:
    with pytest.raises(EnvelopeInvalid):
        dotmac_app_sync.feed_path(resource)
    with pytest.raises(app_feed.FeedRefused):
        app_feed.feed_path(resource)
