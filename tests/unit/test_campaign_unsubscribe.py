"""The link that stops campaign mail."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_campaigns import service, unsubscribe


def test_a_made_up_code_names_nobody() -> None:
    db = SimpleNamespace(get=lambda *_a: pytest.fail("nothing is read"))
    for code in ("", "abc", f"{uuid4()}.made-up"):
        assert unsubscribe.recipient_of(db, uuid4(), code) is None


def test_no_mail_leaves_without_a_way_to_stop_it(monkeypatch) -> None:
    monkeypatch.setattr(unsubscribe, "app_address", lambda *_a: "")
    with pytest.raises(service.CampaignError):
        unsubscribe.link(None, uuid4(), uuid4())
