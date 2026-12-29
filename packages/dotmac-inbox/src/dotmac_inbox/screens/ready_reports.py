"""Conversation volume, ready to read."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape

VOLUME: Final = ReportDefinition(
    "inbox.volume",
    "Conversations by channel and state",
    ReportShape(
        "inbox.conversation",
        group_by=("channel", "status"),
        by_date="first_message_at",
    ),
)
