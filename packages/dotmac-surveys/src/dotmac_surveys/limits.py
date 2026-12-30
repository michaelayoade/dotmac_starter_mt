"""The surveys settings: how long a link lasts, and from how many answers an
anonymous survey shows results."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN = SettingDomain("surveys")


def _count(key: str, label: str, default: int, low: int, high: int) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=low,
        max_value=high,
        label=label,
        description=label,
    )


LINK_DAYS = _count("link_days", "Survey link lasts (days)", 14, 1, 365)
ANONYMOUS_MINIMUM = _count(
    "anonymous_minimum", "Anonymous results from this many answers", 5, 3, 1000
)
SEND_GAP_DAYS = _count(
    "send_gap_days",
    "Ask one person at most once in (days), 0 for every time",
    30,
    0,
    365,
)
#: Off at the start: nothing is mailed until an administrator switches it on.
RATING_MAIL: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="rating_mail",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Mail the rating link when a ticket is closed",
    description="Mail the rating link when a ticket is closed",
)
#: Its own switch, apart from the tickets'; the link goes by the channel used.
RATING_AFTER_CONVERSATION: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="rating_after_conversation",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Ask for a rating when a conversation is resolved",
    description="Once per conversation, never compulsory, and one person no more "
    "often than the pause between askings.",
)
#: Its own switch, like the one for conversations.
RATING_AFTER_VISIT: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="rating_after_visit",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Ask the customer to rate a visit when it is done",
    description="Asked by mail, once for a visit.",
)
#: Off until an administrator switches it on: nothing is asked and nothing kept.
RATING_ENABLED: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="rating_enabled",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Ask for a rating when a ticket is closed",
    description="Ask for a rating when a ticket is closed",
)
# 5 is the most the released rows hold
RATING_SCALE = _count("rating_scale", "Ratings run from 1 to", 5, 2, 5)
RATING_EXPIRES_DAYS = _count(
    "rating_expires_days", "A rating is taken for (days), 0 without end", 14, 0, 3650
)
RATING_POSITIVE_FROM = _count(
    "rating_positive_from", "A rating counts as good from", 4, 1, 5
)
RATING_COMMENT: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="rating_comment",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Take a comment with a rating",
    description="Take a comment with a rating",
)
register_specs(
    [
        RATING_POSITIVE_FROM,
        RATING_COMMENT,
        LINK_DAYS,
        ANONYMOUS_MINIMUM,
        SEND_GAP_DAYS,
        RATING_MAIL,
        RATING_AFTER_CONVERSATION,
        RATING_AFTER_VISIT,
        RATING_ENABLED,
        RATING_SCALE,
        RATING_EXPIRES_DAYS,
    ]
)

__all__ = [
    "ANONYMOUS_MINIMUM",
    "DOMAIN",
    "LINK_DAYS",
    "RATING_AFTER_CONVERSATION",
    "RATING_ENABLED",
    "RATING_EXPIRES_DAYS",
    "RATING_MAIL",
    "RATING_SCALE",
    "SEND_GAP_DAYS",
]
