"""Template Studio's own setting declarations (ADR-0006 § 5h, maker-checker).

`require_separate_publisher` is OFF by default: a tenant that wants authoring
and publishing split across two people turns it on. When on, publishing a
revision for the first time is refused for the party who authored it (see
`service.publish_version`).

The domain is declared on this module's manifest (`setting_domains`), so the
settings write path accepts it, and the spec is registered at import time like
every other spec.
"""

from __future__ import annotations

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_template_studio.typed import ValueFormats

TEMPLATE_STUDIO_DOMAIN = SettingDomain("template_studio")

REQUIRE_SEPARATE_PUBLISHER: SettingSpec[bool] = SettingSpec(
    domain=TEMPLATE_STUDIO_DOMAIN,
    key="require_separate_publisher",
    value_type=SettingValueType.boolean,
    default=False,
    label="Require a different person to publish a template",
    description=(
        "When on, the person who authored a template version cannot be the one "
        "who first publishes it. Drafts with no recorded author cannot be "
        "published while this is on. Only the original author is compared: "
        "editing someone else's draft does not change who counts as its "
        "author. Rolling back to a version that was already published is not "
        "affected. Off by default."
    ),
)

_FORMATS = ValueFormats()


GROUP_THOUSANDS: SettingSpec[bool] = SettingSpec(
    domain=TEMPLATE_STUDIO_DOMAIN,
    key="group_thousands",
    value_type=SettingValueType.boolean,
    default=_FORMATS.group_thousands,
    label="Group thousands",
    description="Write large numbers with thousands separators.",
)

#: A message about something that happened longer ago (an event that waited
#: while its module was off) is listed as too old and not sent.
LATE_EVENT_DAYS: SettingSpec[int] = SettingSpec(
    domain=TEMPLATE_STUDIO_DOMAIN,
    key="late_event_days",
    value_type=SettingValueType.integer,
    default=3,
    label="Days after which a late message is not sent",
    description="It is listed as too old instead.",
    min_value=1,
    max_value=365,
)

#: Read in place of a link by a colleague with no right to open the page.
NO_RIGHT_NOTE: SettingSpec[str] = SettingSpec(
    domain=TEMPLATE_STUDIO_DOMAIN,
    key="no_right_note",
    value_type=SettingValueType.string,
    default="You have no right to open it yet: ask your administrator.",
    label="What a message says instead of a link the reader may not open",
    description="Say here who to ask.",
)

register_specs(
    [
        NO_RIGHT_NOTE,
        LATE_EVENT_DAYS,
        REQUIRE_SEPARATE_PUBLISHER,
        GROUP_THOUSANDS,
    ]
)

__all__ = [
    "GROUP_THOUSANDS",
    "LATE_EVENT_DAYS",
    "NO_RIGHT_NOTE",
    "REQUIRE_SEPARATE_PUBLISHER",
    "TEMPLATE_STUDIO_DOMAIN",
]
