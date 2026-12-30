"""Surveys' timed work: links that ran out are marked so."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.jobs import JobOutcome

from dotmac_surveys.contracts import InvitationStatus
from dotmac_surveys.models import SurveyInvitation
from dotmac_surveys.steps import step

_BATCH = 500


def run_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        rows = db.scalars(
            sa.select(SurveyInvitation)
            .where(
                SurveyInvitation.tenant_id == tenant_id,
                SurveyInvitation.status == InvitationStatus.PENDING.value,
                SurveyInvitation.expires_at <= now,
            )
            .limit(_BATCH)
            .with_for_update(skip_locked=True)
        ).all()
        with step(db, "expired", "link_ended"):
            for row in rows:
                row.status = InvitationStatus.EXPIRED.value
    return JobOutcome(counters={"expired": len(rows)})
