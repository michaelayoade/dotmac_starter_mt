"""The list of escalations, and what waits for whoever manages the policies: an
escalation that found nobody to tell."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_kind, waiting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import among
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_operational_escalations import record_kinds as _record_kinds
from dotmac_operational_escalations.contracts import (
    EscalationStatus,
    SettleEscalation,
)
from dotmac_operational_escalations.models import EscalationInstance
from dotmac_operational_escalations.service import acknowledge_escalation

assert _record_kinds  # the kind is declared before its resource

_MANAGE: Final = "operational_escalations.policies.manage"
_NOT_OPEN: Final = T(
    "operational_escalations.refused.taken", "It is over or already taken."
)


def _nobody(scope: Any, value: str) -> Any:
    return sa.select(EscalationInstance.id).where(
        EscalationInstance.tenant_id == scope.tenant_id,
        EscalationInstance.status == EscalationStatus.OPEN,
        sa.or_(
            EscalationInstance.nobody.is_(True),
            EscalationInstance.fault.is_not(None),
        ),
    )


def _take(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(EscalationInstance, record_id)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != EscalationStatus.OPEN
    ):
        raise ActionRefused(_NOT_OPEN)
    acknowledge_escalation(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=SettleEscalation(row.id, str(ctx.actor_id), at=ctx.now),
    )


ESCALATION: Final = resource(
    EscalationInstance,
    saved_filters=(among("nobody", _nobody),),
    filter_words=(
        FilterSpec(
            "nobody",
            T("operational_escalations.filter.nobody", "Nobody to tell"),
            common=False,
        ),
    ),
    changes=False,
    actions=(
        record_kind.action(
            "take",
            T("operational_escalations.action.take", "I have it"),
            "operational_escalations.escalation.change",
            _take,
            confirm=T(
                "operational_escalations.action.take.effect",
                "It is recorded that you have it.",
            ),
            refusals=(_NOT_OPEN,),
        ),
    ),
)


def waits(ctx: ListContext) -> waiting.WaitingKind | None:
    if not ctx.can(_MANAGE):
        return None
    count = ctx.db.scalar(
        sa.select(sa.func.count()).select_from(
            _nobody(TenantScope(ctx.tenant_id), "yes").subquery()
        )
    )
    if not count:
        return None
    return waiting.WaitingKind(
        code="operational_escalations.nobody",
        label="Escalations that reach nobody",
        list_code=ESCALATION.kind.declared.spec.code,
        filters={"nobody": "yes"},
        count=min(count, waiting.LIMIT),
        more=count > waiting.LIMIT,
        oldest=None,
    )


waiting.install_waiting_source("operational_escalations.nobody", waits)

__all__ = ["ESCALATION", "waits"]
