"""The line on the health page: rules that stopped themselves, and why."""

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
from sqlalchemy import select

from dotmac_workflow_runtime.automation_models import AutomationRule


def _paused(context: HealthContext) -> Sequence[HealthLine]:
    rows = context.db.execute(
        select(AutomationRule.name, AutomationRule.paused_reason)
        .where(
            AutomationRule.tenant_id == context.tenant_id,
            AutomationRule.enabled.is_(True),
            AutomationRule.paused_reason != "",
        )
        .order_by(AutomationRule.name)
        .limit(20)
    ).all()
    if not rows:
        return [HealthLine("none", "0", WORKING)]
    return [HealthLine(row.name, row.paused_reason, NOT_WORKING) for row in rows]


SECTION = HealthSection(
    "workflow_runtime.paused_rules",
    T("workflow.health.paused_rules", "Automations that stopped themselves"),
    _paused,
    page="staff:list",
    alarm="workday",
)

__all__ = ["SECTION"]
