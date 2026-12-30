"""`charged_elsewhere` with its announcements, for an application that also
composes the notices module. No warning before a prepaid stop: nothing is paid
here."""

from __future__ import annotations

from dataclasses import replace

from dotmac_subscriptions.charged_elsewhere import module_charged_elsewhere
from dotmac_subscriptions.notices_declared import NOTICE_CONTRIBUTIONS, TELL_JOBS

module_charged_elsewhere_with_notices = replace(
    module_charged_elsewhere,
    contributions=(*module_charged_elsewhere.contributions, *NOTICE_CONTRIBUTIONS),
    jobs=(*module_charged_elsewhere.jobs, *TELL_JOBS),
)

__all__ = ["module_charged_elsewhere_with_notices"]
