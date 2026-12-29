"""Campaign pages and sending: asked again just before a message leaves."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_campaigns import sending
from dotmac_campaigns.contracts import CampaignStatus
from dotmac_campaigns.manifest import module
from dotmac_campaigns.models import Campaign
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.doctype import kind_of

TENANT = uuid.uuid4()


class _Db:
    def __init__(self, status: CampaignStatus) -> None:
        self.campaign = SimpleNamespace(tenant_id=TENANT, status=status)
        self.recipient = SimpleNamespace(channel="email", address="a@example.com")

    def get(self, model: type, key: object) -> object:
        return self.campaign if model is Campaign else self.recipient


def _key() -> str:
    return f"campaigns:{uuid.uuid4()}:{uuid.uuid4()}:0"


def _asked(status: CampaignStatus) -> str | None:
    return sending._still_valid(_Db(status), TENANT, _key())  # type: ignore[arg-type]


def test_a_cancelled_campaign_sends_nothing_and_a_paused_one_waits() -> None:
    assert _asked(CampaignStatus.CANCELLED) == "campaign_cancelled"
    with pytest.raises(DeliveryDeferred):
        _asked(CampaignStatus.PAUSED)


def test_consent_is_asked_again_just_before_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sending, "agreed_to_marketing", lambda *args: False)
    assert _asked(CampaignStatus.SENDING) == "no_marketing_consent"
    monkeypatch.setattr(sending, "agreed_to_marketing", lambda *args: True)
    monkeypatch.setattr(sending, "suppression_reason", lambda *a, **k: None)
    assert _asked(CampaignStatus.SENDING) is None


def test_a_stop_pressed_after_the_handing_over_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sending, "agreed_to_marketing", lambda *args: True)
    monkeypatch.setattr(sending, "suppression_reason", lambda *a, **k: "unsubscribed")
    assert _asked(CampaignStatus.SENDING) == "unsubscribed"


def test_every_message_kind_must_be_checked_before_it_leaves() -> None:
    assert all(item.must_check for item in sending.MESSAGES.values())


def test_each_page_step_has_its_own_right() -> None:
    found = kind_of(Campaign.__table__)
    assert found is not None
    rights = {item.right for item in found.lifecycle.actions}
    assert rights == {
        f"campaigns.campaign.{code}"
        for code in (
            "choose",
            "plan",
            "send_now",
            "pause",
            "resume",  # "Back to plan" asks it too
            "system",  # begins, finished, failed: nobody holds it
            "cancel",
            "stop_repeating",
        )
    }
    assert rights <= {item.code for item in module.permissions}
