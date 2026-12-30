"""A service's use by day, and whether its counter is known."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    day,
    existing,
    kept,
    kind,
    link_outside,
    moment,
    none,
    reference,
    shown_to,
    text,
    whole,
)
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_usage.models import (
    CUSTOMER_CATALOG,
    UsageAcceptedMonth,
    UsageDay,
    UsageMeter,
)

CORRECT = "usage.usage.correct"

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_PICKED = _SHOWN | Use.FILTER
_COUNTED = none("counted from session reports; a correction is a new entry")


def _customer() -> object:
    return link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite=CUSTOMER_CATALOG,
        uses=_PICKED,
    )


existing(
    UsageDay,
    kind(
        "usage_day",
        "Day of use",
        plural="Use by day",
        read="usage.usage_day.read",
        change=CORRECT,
        lifecycle=_COUNTED,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="day",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("day", "in_bytes", "out_bytes", "total_bytes"),
                account="customer_id",
                needs="services",
                area="service",
            ),
        ),
        ends=kept("Use is billed from it; a correction is a new entry."),
    ),
    day=day("Day", uses=_PICKED | Use.SORT),
    service_id=reference(
        "Service", why="the service as whoever keeps services names it", uses=_PICKED
    ),
    customer_id=_customer(),
    in_bytes=whole("Received, bytes", uses=_SHOWN),
    out_bytes=whole("Sent, bytes", uses=_SHOWN),
    correction_bytes=whole("Correction, bytes", uses=_SHOWN),
    total_bytes=whole("Used, bytes", uses=_SHOWN | Use.SORT),
    unread_stretches=whole("Stretches not read", uses=_SHOWN),
    unclear_bytes=whole("Not confirmed, bytes", uses=_SHOWN),
    unclear_why=text("Why not confirmed", 120, uses=_SHOWN),
)

existing(
    UsageMeter,
    kind(
        "usage_meter",
        "Usage counter",
        read="usage.usage_meter.read",
        change=CORRECT,
        lifecycle=_COUNTED,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="last_report_at",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("last_report_at", "not_known_since"),
                account="customer_id",
                needs="services",
                area="service",
            ),
        ),
        ends=kept("Since when use is not known."),
    ),
    customer_id=_customer(),
    last_report_at=moment("Last counted", uses=_PICKED | Use.SORT),
    not_known_since=moment("Not known since", uses=_PICKED),
)

existing(
    UsageAcceptedMonth,
    kind(
        "usage_accepted_month",
        "Month accepted as read",
        plural="Months accepted as read",
        read="usage.usage_accepted_month.read",
        change=CORRECT,
        lifecycle=_COUNTED,
        ends=kept("What was charged rests on it."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="period_start",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("period_start", "unread_days"),
                account="customer_id",
                needs="services",
            ),
        ),
    ),
    private=("service_id", "reason", "accepted_by", "accepted_at"),
    customer_id=_customer(),
    period_start=day("Month", uses=_PICKED | Use.SORT),
    unread_days=text("Days not read", 500, uses=_SHOWN),
)

__all__ = ["CORRECT"]
