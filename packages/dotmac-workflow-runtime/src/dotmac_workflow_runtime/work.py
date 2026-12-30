"""This module's part of "what waits for me": automation runs that failed, for
who answers for the rule (who saved it, or
who owns its set). A run leaves when its rule is later done for the same record."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import LIMIT, MINE, MyTeam, WorkItem, WorkRows

from dotmac_workflow_runtime.automation_models import AutomationRule, AutomationRun
from dotmac_workflow_runtime.automations import READ
from dotmac_workflow_runtime.ready_steps import answered_by


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    if view != MINE or not holds(READ):
        return []
    later = sa.orm.aliased(AutomationRun)
    found = ctx.db.execute(
        sa.select(
            AutomationRun.id,
            AutomationRun.rule_id,
            AutomationRule.name,
            AutomationRun.made_at,
        )
        .join(
            AutomationRule,
            sa.and_(
                AutomationRule.tenant_id == AutomationRun.tenant_id,
                AutomationRule.id == AutomationRun.rule_id,
            ),
        )
        .where(
            AutomationRun.tenant_id == ctx.tenant_id,
            AutomationRun.status == "failed",
            answered_by(ctx.tenant_id, UUID(ctx.actor_id)),
            ~sa.exists().where(
                later.tenant_id == AutomationRun.tenant_id,
                later.rule_id == AutomationRun.rule_id,
                # another record's success mends nothing of this one
                later.record_id == AutomationRun.record_id,
                later.status == "done",
                later.made_at > AutomationRun.made_at,
            ),
        )
        .order_by(AutomationRun.made_at)
        .limit(LIMIT)
    ).all()
    return [
        WorkItem(
            source="workflow.automations",
            record_id=str(row.id),
            title=row.name,
            kind="Automation that failed",
            held=MINE,
            href=page_of(str(row.rule_id), link="/automations/{subject_id}/runs"),
            since=row.made_at,
        )
        for row in found
    ]


FAILED_RUNS: Final = WorkRows("workflow.failed_runs", _rows, right=READ)
