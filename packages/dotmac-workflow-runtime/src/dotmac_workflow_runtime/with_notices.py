"""Telling whoever manages rules that the program stopped one (the ``notices``
extra). Importing this module composes it: use ``module_with_notices`` in the
app, in place of ``manifest.module``."""

from __future__ import annotations

import logging
from dataclasses import replace
from hashlib import sha256
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party, PartyRoleGrant
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    raise_notice,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workflow_runtime.automation_models import (
    AutomationRule,
    AutomationSetActor,
)
from dotmac_workflow_runtime.automations import (
    MANAGE,
    holds,
    on_stopped,
    on_unowned,
)
from dotmac_workflow_runtime.manifest import module
from dotmac_workflow_runtime.ready_steps import declared_sets

logger = logging.getLogger(__name__)

RULE_STOPPED: Final = NoticeType(
    code="workflow_runtime.rule_stopped",
    label="An automation stopped",
    variables=("name", "reason"),
    audiences=("managers",),
    outside=(),
    channels=("screen", "email"),
    sample={"name": "Made up rule", "reason": "Its maker lost a right."},
)


SET_UNOWNED: Final = NoticeType(
    code="workflow_runtime.set_unowned",
    label="A ready-made set has no owner",
    variables=("name",),
    audiences=("managers",),
    outside=(),
    channels=("screen", "email"),
    sample={"name": "Made up set"},
)


def _managers(db: Session, tenant_id: UUID) -> list[UUID]:
    granted = db.scalars(
        select(PartyRoleGrant.party_id)
        .join(Party, Party.id == PartyRoleGrant.party_id)
        .where(Party.tenant_id == tenant_id)
        .distinct()
    ).all()
    return [p for p in granted if holds(db, tenant_id, p, MANAGE)]


def tell_unowned(db: Session, actor: AutomationSetActor, week: str) -> None:
    """At once and once a week until somebody takes the set over."""
    managers = _managers(db, actor.tenant_id)
    if not managers:
        return
    found = declared_sets().get(actor.set_code)
    try:
        with db.begin_nested():
            raise_notice(
                db,
                actor.tenant_id,
                SET_UNOWNED,
                key=f"set:{actor.id}:{actor.owner_id}:{week}",
                values={"name": actor.set_code if found is None else found.label},
                audiences={"managers": managers},
            )
    except Exception:  # it goes on running; the page says who switched it on
        logger.exception("automation: nobody could be told a set has no owner")


def tell(db: Session, rule: AutomationRule) -> None:
    """Once per version and reason."""
    managers = _managers(db, rule.tenant_id)
    if not managers:
        return
    reason = sha256(rule.paused_reason.encode()).hexdigest()[:12]
    try:
        with db.begin_nested():
            raise_notice(
                db,
                rule.tenant_id,
                RULE_STOPPED,
                key=f"rule:{rule.id}:{rule.version}:{reason}",
                values={"name": rule.name, "reason": rule.paused_reason},
                audiences={"managers": managers},
            )
    except Exception:  # the rule stays stopped and the list says why
        logger.exception("automation: nobody could be told a rule stopped")


on_stopped(tell)
on_unowned(tell_unowned)

module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, RULE_STOPPED),
        Contribution(NOTICE_POINT, SET_UNOWNED),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    SET_UNOWNED.code,
                    "The set {name} has no owner",
                    "Who switched on the set {name} has left. It goes on running; "
                    "take it over.",
                    channel,
                ),
            )
            for channel in SET_UNOWNED.channels
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    RULE_STOPPED.code,
                    "The automation {name} stopped",
                    "The automation {name} stopped: {reason}",
                    channel,
                ),
            )
            for channel in RULE_STOPPED.channels
        ),
    ),
)

__all__ = [
    "RULE_STOPPED",
    "SET_UNOWNED",
    "module_with_notices",
    "tell",
    "tell_unowned",
]
