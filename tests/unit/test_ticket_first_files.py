"""A file may come with a new ticket, by the same road and limits as an answer."""

from __future__ import annotations

import pytest
from dotmac_portal import REPLY_POINT, replies
from dotmac_portal.web import _opening
from dotmac_ticketing.screens import portal
from dotmac_ticketing.screens.tickets import TICKETS


def test_a_new_ticket_takes_what_an_answer_takes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = tuple(
        each.entry for each in portal.module.contributions if each.point == REPLY_POINT
    )
    monkeypatch.setattr(replies, "active_contributions", lambda point: given)
    found = _opening(TICKETS)
    assert found is replies.reply_of("ticket")
    assert ".pdf" in found.accept and ".gif" in found.accept
