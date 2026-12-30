"""A ticket answer takes a gif, as Sub's does."""

from __future__ import annotations

from dotmac_ticketing.screens.files import TICKET_REPLY_FILES


def test_a_gif_is_taken_and_may_be_chosen() -> None:
    assert ".gif" in TICKET_REPLY_FILES.use.extensions
    assert ".gif" in TICKET_REPLY_FILES.use.permitted
