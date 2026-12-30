"""A post before it is ready: with the setting on (off at the start) it waits for the
organisation's approval process, run by the approvals module. One person is
enough unless the process is changed to ask more. What was approved is kept
there; a change afterwards asks again."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    NothingInstalled,
    partner,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_content.settings import POST_APPROVAL

__all__ = [
    "APPROVAL_POINT",
    "ASKED",
    "ASK_REFUSALS",
    "CANT",
    "NEEDED",
    "NOT_HELD",
    "NOT_HERE",
    "NOT_ON",
    "OTHERS",
    "approval_on",
    "ask",
    "clear",
]

#: Given by the link ``content_approvals``, composed only when both modules are
#: there: an object with ``ask(ctx, record_id, values)`` and
#: ``clear(db, row, actor)``.
APPROVAL_POINT: Final = "content.approvals"

NOT_ON: Final = T("content.approval.off", "Approval is switched off")
NOT_HERE: Final = T(
    "content.approval.not_here",
    "Approval is needed and the approvals module is not here",
)
CANT: Final = T("content.approval.cant", "Approval is on and can't be asked here")
ASKED: Final = T("content.approval.asked", "Approval is already asked or given")
NEEDED: Final = T(
    "content.approval.needed", "This waits for approval: ask for it first"
)
NOT_HELD: Final = T(
    "content.approval.not_held",
    "No approval stands for this as it is now: ask again",
)
OTHERS: Final = T(
    "content.approval.others",
    "Somebody else asked for approval: they withdraw it first",
)
ASK_REFUSALS: Final = (NOT_ON, NOT_HERE, CANT, ASKED, NEEDED, NOT_HELD, OTHERS)


def approval_on(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, POST_APPROVAL, tenant_id=tenant_id))


def _road() -> Any:
    try:
        return partner(APPROVAL_POINT)
    except (ContributionError, NothingInstalled, ModuleSwitchedOff):
        return None


def ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Put it forward as it is now."""
    if not approval_on(ctx.db, ctx.tenant_id):
        raise ActionRefused(NOT_ON)
    if (road := _road()) is None:
        raise ActionRefused(NOT_HERE)
    road.ask(ctx, record_id, values)


def clear(db: Session, row: Any, actor: UUID | None) -> T | None:
    """The words of the refusal, or none: approval is off or was just used.
    With the setting on and no approvals here, nothing goes out."""
    if not approval_on(db, row.tenant_id):
        return None
    if (road := _road()) is None:
        return NOT_HERE
    return road.clear(db, row, actor)
