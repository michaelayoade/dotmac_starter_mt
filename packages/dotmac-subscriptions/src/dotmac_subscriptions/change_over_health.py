"""What the readiness check of an application that stops charging can't see,
said on the health page whatever the check answers: a check that says "well"
reads as "nothing is open"."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from dotmac_kernel.app_health import UNKNOWN, HealthContext, HealthLine, HealthSection
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_subscriptions.money import charged_here

#: Use worked out or bought and not asked for. An entry's target is
#: ``open(db, tenant_id) ->
#: [(words, count, record kind, one record's id, holds)]``; ``holds``: whether
#: somebody can still finish it, so the last handover waits for it.
UNASKED_USE_POINT: Final = "subscriptions.unasked_use"

NOT_LOOKED_AT = (
    "Not looked at when an application stops charging: extra use not yet asked "
    "(Months of use), and charges of ended services that wait or were taken back "
    "(the services' charges). Look at both, in the version that charges, before "
    "you change over."
)


#: Said instead where this version charges and counts them.
LOOKED_AT = (
    "Counted below. Not counted: the month still running, and months the run "
    "never looked at."
)


def _read(context: HealthContext) -> Sequence[HealthLine]:
    counted = getattr(context, "tenant_id", None) is not None and charged_here()
    said = [HealthLine(LOOKED_AT if counted else NOT_LOOKED_AT, state=UNKNOWN)]
    if counted:
        from dotmac_subscriptions.stop_open import open_before_stop

        # the version that charges counts them, each with one record to open
        said += [
            HealthLine(x.said, x.example, UNKNOWN, of_record=x.record)
            for x in open_before_stop(context.db, context.tenant_id)
        ]
    return said


CHANGE_OVER = HealthSection(
    code="subscriptions.change_over",
    title=LocalizedText("subscriptions.health.change_over", "Before charging stops"),
    read=_read,
)

__all__ = ["CHANGE_OVER", "NOT_LOOKED_AT", "UNASKED_USE_POINT"]
