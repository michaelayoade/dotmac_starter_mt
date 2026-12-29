"""The causes of the steps of a goal that follows its value and of an appraisal
whose own part was not sent in time."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged, rights_of_kind
from dotmac_performance import goals, rounds
from dotmac_performance.appraisals import Appraisal
from dotmac_performance.goals import Goal, Noted
from dotmac_performance.rounds import AppraisalRound

from tests.causes_kit import Recipe


def _made(ctx: ListContext, kind: str) -> UUID:
    item = samples.resource_of_kind(kind)
    assert item is not None
    may = rights_of_kind(item) | ctx.permissions
    return UUID(samples.make_record(replace(ctx, permissions=may), item))


def _measured(value: int) -> Callable[[World], str]:
    """A new value of a running goal: the goal's status follows it."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            row = ctx.db.get(Goal, _made(ctx, "goal"))
            assert row is not None
            with arranged(Goal):
                row.status = "active"
                row.target, row.lowest, row.best = Decimal(100), None, None
                row.lower_is_better = False
                row.green_at, row.amber_at = Decimal(90), Decimal(50)
                ctx.db.flush()
            goals.add_value(
                ctx.db,
                row,
                value=Decimal(value),
                on=date.today(),
                how=Noted.BY_HAND,
                by_id=None,
            )
            ctx.db.flush()
            return str(row.id)

    return make


def _round_review(world: World) -> str:
    """The reviews have started and the day for the own part is past."""
    with world.context(world.organisation, frozenset()) as ctx:
        round_ = ctx.db.get(AppraisalRound, _made(ctx, "appraisal_round"))
        assert round_ is not None
        with arranged(AppraisalRound):
            round_.status = "review"
            round_.self_due = date.today() - timedelta(days=1)
            ctx.db.flush()
        row = Appraisal(
            tenant_id=ctx.tenant_id,
            employee_id=_made(ctx, "employee"),
            employee_name="Kit",
            round_id=round_.id,
            round_name=f"Kit {uuid.uuid4().hex[:6]}",
            template_id=_made(ctx, "appraisal_template"),
            highest=5,
            status="self_assessment",
        )
        with arranged(Appraisal):
            ctx.db.add(row)
            ctx.db.flush()
        rounds.remind(ctx.db, ctx.tenant_id, date.today())
        ctx.db.flush()
        return str(row.id)


RECIPES: tuple[Recipe, ...] = (
    ("goal", "achieve", "measured", _measured(100)),
    ("goal", "keep_on_track", "measured", _measured(70)),
    ("goal", "flag_at_risk", "measured", _measured(10)),
    ("appraisal", "skip_self", "round_review", _round_review),
)
