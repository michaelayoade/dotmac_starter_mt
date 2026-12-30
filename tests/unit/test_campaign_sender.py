"""A planned campaign goes only while its sender may still send it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_campaigns.sender import may_still_send


def test_a_campaign_with_no_sender_waits() -> None:
    campaign = SimpleNamespace(id=uuid4(), sent_by_party_id=None)
    assert not may_still_send(
        None,  # type: ignore[arg-type]
        uuid4(),
        campaign,  # type: ignore[arg-type]
        datetime.now(UTC),
    )
