"""A service message asks no marketing consent, has its own right and kinds."""

from __future__ import annotations

from dotmac_campaigns.audience import RIGHT_SERVICE
from dotmac_campaigns.manifest import module
from dotmac_campaigns.sending import MESSAGES, SERVICE_MESSAGES


def test_service_messages_are_not_marketing() -> None:
    assert {one.category for one in SERVICE_MESSAGES.values()} == {"service"}
    assert not {one.code for one in SERVICE_MESSAGES.values()} & {
        one.code for one in MESSAGES.values()
    }


def test_sending_them_is_an_administrator_right_until_granted() -> None:
    right = next(one for one in module.permissions if one.code == RIGHT_SERVICE)
    assert tuple(right.default_roles) == ("admin",)
