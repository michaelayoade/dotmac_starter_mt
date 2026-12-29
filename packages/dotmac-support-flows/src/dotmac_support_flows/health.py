"""The line on the health page: what the ticket wiring gave up trying."""

from __future__ import annotations

from collections.abc import Sequence

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, select

from dotmac_support_flows.models import FlowFault
from dotmac_support_flows.setup_state import ASKED, INSTALLED


def _given_up(context: HealthContext) -> Sequence[HealthLine]:
    count, since = context.db.execute(
        select(func.count(), func.min(FlowFault.next_try_at)).where(
            FlowFault.tenant_id == context.tenant_id, FlowFault.given_up.is_(True)
        )
    ).one()
    state = NOT_WORKING if count else WORKING
    lines = [HealthLine("given_up", str(count), state, since=since)]
    if not ASKED:  # an application with its own ticket flow
        return lines
    ready = bool(INSTALLED)
    return [
        *lines,
        # said, not silent: without a flow no deadline or follow-up runs
        HealthLine(
            "setup",
            "ready" if ready else "no flow",
            WORKING if ready else NOT_WORKING,
        ),
    ]


SECTION = HealthSection(
    "support_flows.retries",
    T("support_flows.health.retries", "Ticket follow-ups given up"),
    _given_up,
    alarm="workday",
)

__all__ = ["SECTION"]
