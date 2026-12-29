"""Ready-made reports over lists other modules offer.

Each is offered only where its list is composed; nothing of those modules is
imported. A date field named here cuts the period once its list can filter it;
until then the report counts what stands now.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape

_SUBSCRIPTION: Final = "subscriptions.subscription"
_CONVERSATION: Final = "inbox.conversation"
_TICKET: Final = "ticketing.ticket"


def _ready(
    code: str, label: str, dataset: str, by_date: str, *group_by: str
) -> ReportDefinition:
    return ReportDefinition(
        f"reporting.{code}",
        label,
        ReportShape(dataset, group_by=group_by, by_date=by_date),
    )


READY_REPORTS: Final = (
    _ready(
        "subscriptions_started",
        "Subscriptions started",
        _SUBSCRIPTION,
        "started_on",
        "connection_kind",
    ),
    _ready(
        "subscriptions_ended",
        "Subscriptions ended",
        _SUBSCRIPTION,
        "ended_on",
        "connection_kind",
    ),
    _ready(
        "conversations_by_channel",
        "Conversations by channel",
        _CONVERSATION,
        "first_message_at",
        "channel",
        "status",
    ),
    _ready(
        "conversations_by_holder",
        "Conversations by holder",
        _CONVERSATION,
        "first_message_at",
        "holder",
        "status",
    ),
    _ready(
        "tickets_by_assignee",
        "Tickets by assignee",
        _TICKET,
        "created_at",
        "assignee",
        "status",
    ),
)
