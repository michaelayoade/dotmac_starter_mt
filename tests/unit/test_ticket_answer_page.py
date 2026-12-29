"""The confirmation link: its page, and who it is mailed to."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_support_flows import confirmation_page as page
from dotmac_ticketing.screens.ports import NoAddress


def test_a_ticket_with_nobody_to_mail_is_refused(monkeypatch) -> None:
    ticket_id = uuid4()
    ticket = SimpleNamespace(requester_email=None, customer_id=None)
    monkeypatch.setattr(page, "tickets_by_id", lambda *a, **k: {ticket_id: ticket})
    sent: list[object] = []
    monkeypatch.setattr(
        page,
        "create_dispatch",
        stand_in(page.create_dispatch, lambda *a, **k: sent.append(a)),
    )
    with pytest.raises(NoAddress):
        page.send_link(None, uuid4(), ticket_id, "made-up", datetime.now(UTC))
    assert sent == []


def test_the_token_goes_only_after_the_hash_and_sealed(monkeypatch) -> None:
    ticket_id = uuid4()
    ticket = SimpleNamespace(
        requester_email="person@example.com",
        customer_id=None,
        number="T-1",
        title="Made up",
    )
    monkeypatch.setattr(page, "tickets_by_id", lambda *a, **k: {ticket_id: ticket})
    monkeypatch.setattr(page, "app_address", lambda *a: "https://app.example")
    sent: dict[str, object] = {}
    monkeypatch.setattr(
        page,
        "create_dispatch",
        stand_in(page.create_dispatch, lambda *a, **k: sent.update(k)),
    )
    page.send_link(None, uuid4(), ticket_id, "made-up", datetime.now(UTC))
    assert sent["secret"] == "made-up"
    assert "made-up" not in str(sent["text"])
    assert "/ticket-answer#{secret}" in str(sent["text"])
