"""A person arranges who gets visits, on the rules page: what they pressed
stands in the history under their name, and a rule that could never work is
not saved. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_workforce import assignment_rules
from dotmac_workforce.models import AssignmentRule
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind
from tests.scenarios.people import Cast

ARRANGES = frozenset(
    {"workforce.assignment_rule.read", "workforce.assignment_rule.change"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _new(cast: Cast, **given: str) -> str:
    """New, as the page's form sends it; the person is the first one offered."""
    with cast.staff("arranger", ARRANGES) as ctx:
        if given.get("how") == "direct":
            box = next(f for f in assignment_rules.CREATE_ASK if f.name == "person")
            given["person"] = box.options(ctx)[0][0]  # type: ignore[operator, index]
        return save(
            ctx,
            kind("assignment_rule"),
            None,
            {"name": "Made-up rule", "work": "work_orders.visit", **given},
            {},
            None,
            key=uuid4().hex,
        )


def test_who_arranged_a_rule_stands_in_the_history(cast: Cast) -> None:
    cast.hired("installer", "team_lead")
    held = Held()
    held.ids["rule"] = _new(cast, how="direct")
    for action, values in (
        ("switch", {"on": "on"}),
        ("stop", {}),
        ("use_again", {}),
        ("switch", {"on": "off"}),
    ):
        with cast.staff("arranger", ARRANGES) as ctx:
            act(
                ctx,
                held,
                f"{held.run}:{uuid4().hex}",
                "rule",
                "assignment_rule",
                action,
                values=values,
            )
    with cast.staff("arranger", ARRANGES) as ctx:
        lines = ctx.db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.entity_id == held.ids["rule"],
                AuditEvent.action.startswith("workforce.assignment_rule."),
            )
        ).all()
        assert sorted(line.action.rsplit(".", 1)[1] for line in lines) == [
            "made",
            "rules_off",
            "rules_on",
            "stopped",
            "used_again",
        ]
        assert {line.actor_id for line in lines} == {ctx.actor_id}


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"how": "team_only"}, "has no team, so this would never do anything."),
        (
            {"how": "direct", "most_open": "3"},
            "Most open is not used for a rule for one person. Leave it empty.",
        ),
    ],
    ids=["a visit has no team", "no limit for one person"],
)
def test_a_rule_that_could_never_work_is_not_saved(
    cast: Cast, given: dict[str, str], said: str
) -> None:
    cast.hired("installer", "team_lead")
    with refused_saying(said):
        _new(cast, **given)
    with cast.staff("arranger", ARRANGES) as ctx:
        assert not ctx.db.scalars(
            select(AssignmentRule.id).where(AssignmentRule.tenant_id == ctx.tenant_id)
        ).all()
