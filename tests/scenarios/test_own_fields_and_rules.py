"""An administrator adds the company's own field to tickets, then writes and
publishes a rule that tags each new ticket.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records.own_fields import add_field, fields_of
from dotmac_workflow_runtime.automations import RuleInput, publish, save_rule

from tests.scenarios.journey import Missing, gap
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J73")
def test_an_own_field_and_a_rule(cast: Cast) -> None:
    rights = frozenset(
        {
            "records.fields.configure",
            "workflow_runtime.automations.manage",
            "ticketing.read",
            "ticketing.work",
        }
    )
    with cast.staff("administrator", rights) as ctx:
        add_field(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            record_type="ticket",
            label="Made-up reference",
            kind="text",
            outside=frozenset(),
            used_names=frozenset(),
            panels=frozenset({"details", "comments", "files", "history"}),
        )
        rule = save_rule(
            ctx.db,
            ctx.tenant_id,
            ctx.actor.id,
            RuleInput(
                name="Tag new tickets",
                record_kind="ticket",
                event="made",
                effect="tags",
                values={"tag_words": "walk"},
            ),
        )
        publish(ctx.db, ctx.tenant_id, ctx.actor.id, rule.id, rule.version)
    with cast.staff("administrator", rights) as ctx:
        assert [f.label for f in fields_of(ctx.db, ctx.tenant_id, "ticket")] == [
            "Made-up reference"
        ]
    raise Missing(
        "shaping records and rules, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "records",
                    "filling the own field, own lists, table columns and regions are "
                    "not walked",
                ),
            )
        )
    )
