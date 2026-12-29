"""What follows from retiring an activity, or bringing it back: who is part way
through its course is counted again, so nobody waits for a certificate with
nothing left to do. And the one answer to which activities a learner is still
shown: a retired one only where they had handed something in."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from sqlalchemy import ColumnElement, exists, or_, select

from dotmac_learning.attempt_models import ActivityAttempt
from dotmac_learning.completion import recompute_completion
from dotmac_learning.models import Activity, CourseCompletion, Submission
from dotmac_learning.progress_contracts import CompletionCommand


def shown_to(tenant_id: UUID, person_id: UUID) -> ColumnElement[bool]:
    """For a query that selects ``Activity`` for one learner: not retired, or
    one they started, which stays theirs. The same answer completion counts by."""
    started = [
        exists().where(
            model.tenant_id == tenant_id,
            model.activity_id == Activity.id,
            model.person_id == person_id,
        )
        for model in (Submission, ActivityAttempt)
    ]
    return or_(Activity.retired_on.is_(None), *started)


def recount_course(ctx: ListContext, activity: Any) -> None:
    part_way = ctx.db.scalars(
        select(CourseCompletion.person_id)
        .where(
            CourseCompletion.tenant_id == ctx.tenant_id,
            CourseCompletion.course_id == activity.course_id,
            CourseCompletion.status == "in_progress",
        )
        .order_by(CourseCompletion.person_id)
    ).all()
    for person_id in part_way:
        recompute_completion(
            ctx.db,
            CompletionCommand(
                tenant_id=ctx.tenant_id,
                person_id=person_id,
                course_id=activity.course_id,
                now=ctx.now,
            ),
        )
