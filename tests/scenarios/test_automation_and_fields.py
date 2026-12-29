"""An administrator gives tickets a field of the company's own. A customer
service lead writes a rule that tags new tickets: tried first, published, run by
the job on a new ticket, changed in a second version, switched off and on, put
away and brought back, and a failed run is tried again. The administrator stops
all rules with one switch.

Both are hired with a role of the pack (admin, supervisor). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import own_values, save_own_fields
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records.own_fields import add_field
from dotmac_workflow_runtime import automation_again, automations
from dotmac_workflow_runtime.automation_models import AutomationRun
from sqlalchemy import select

from tests.scenarios.journey import Held, Missing, gap, kind, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _ticket(cast: Cast, held: Held, name: str) -> str:
    with cast.acting("lead", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "ticket",
            given={"title": f"Made-up fault {name}", "customer": ""},
        )
    return held.ids[name]


def _tags(cast: Cast, ticket: str) -> list[str]:
    with cast.acting("lead", "supervisor") as ctx:
        row = ctx.db.get(kind("ticket").model, UUID(ticket), populate_existing=True)
        return list(row.tags or [])


def _job(cast: Cast) -> None:
    cast.run_job("workflow_runtime", "automation_run_due")


def _runs(cast: Cast, rule_id: UUID) -> dict[UUID, tuple[str, str]]:
    """What the rule's runs page lists: each run, its status and its outcome."""
    with cast.acting("lead", "supervisor") as ctx:
        found = ctx.db.scalars(
            select(AutomationRun).where(
                AutomationRun.tenant_id == ctx.tenant_id,
                AutomationRun.rule_id == rule_id,
            )
        )
        return {run.id: (run.status, run.outcome) for run in found}


def _rule(word: str) -> automations.RuleInput:
    return automations.RuleInput(
        name="Tag new tickets",
        record_kind="ticket",
        event="made",
        effect="tags",
        values={"tag_words": word},
    )


def _stop_all(cast: Cast, on: bool) -> None:
    """The administrator's one switch, on its settings page."""
    with cast.acting("owner", "admin") as ctx:
        assert ctx.can(automations.STOP)
        upsert_by_key(
            ctx.db,
            automations.ALL_STOPPED.domain,
            automations.ALL_STOPPED.key,
            "true" if on else "false",
            tenant_id=ctx.tenant_id,
        )


@pytest.mark.journey("E83", part=True)
def test_a_rule_through_its_life_and_an_own_field(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    cast.hired("owner", "admin")
    cast.hired("lead", "supervisor")

    # the company's own field
    with cast.acting("owner", "admin") as ctx:
        assert ctx.can("records.fields.configure")
        field = add_field(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            record_type="ticket",
            label="Made-up reference",
            kind="text",
            outside=frozenset(),
            used_names=frozenset(),
            panels=frozenset({"details", "comments", "files", "history"}),
        ).name
    first = _ticket(cast, held, "first")
    with cast.acting("lead", "supervisor") as ctx:
        item = kind("ticket")
        _, version = own_values(ctx, item, UUID(first))
        assert save_own_fields(ctx, item, UUID(first), {field: "REF-1"}, version)
    with cast.acting("lead", "supervisor") as ctx:
        values, _ = own_values(ctx, kind("ticket"), UUID(first))
        assert values[field] == "REF-1"

    # written, tried (nothing is written), published
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        rule = automations.save_rule(ctx.db, ctx.tenant_id, me, _rule("walk"))
        rule_id = rule.id
        tried = automations.trial(ctx.db, ctx.tenant_id, me, _rule("walk"))
        assert tried.total >= 1
        back = automations.look_back(ctx.db, ctx.tenant_id, me, _rule("walk"), 1)
        assert back.seen >= 1
        automations.publish(ctx.db, ctx.tenant_id, me, rule_id, rule.version)
    assert "walk" not in _tags(cast, first)

    # it runs on a new ticket, and the run is listed
    second = _ticket(cast, held, "second")
    _job(cast)
    assert "walk" in _tags(cast, second)
    assert [status for status, _ in _runs(cast, rule_id).values()] == ["done"]

    # a second version: the first stays listed
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        automations.save_rule(
            ctx.db,
            ctx.tenant_id,
            me,
            _rule("again"),
            rule_id=rule_id,
            seen_version=1,
        )
        automations.publish(ctx.db, ctx.tenant_id, me, rule_id, 2)
        kept = automations.versions_of(ctx.db, ctx.tenant_id, rule_id)
        assert [one.version for one in kept] == [2, 1]

    # this rule off, then on
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        automations.switch(ctx.db, ctx.tenant_id, me, rule_id, on=False)
    third = _ticket(cast, held, "third")
    _job(cast)
    assert "again" not in _tags(cast, third)
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        automations.switch(ctx.db, ctx.tenant_id, me, rule_id, on=True)

    # all rules stopped, then not
    _stop_all(cast, True)
    fourth = _ticket(cast, held, "fourth")
    _job(cast)
    assert "again" not in _tags(cast, fourth)
    _stop_all(cast, False)

    # a run fails (the failure is made up) and is tried again from the runs page
    real = automations.effects()

    def refuses(*a: object, **k: object) -> str:
        raise DomainError("Made-up fault of the step.")

    before = set(_runs(cast, rule_id))
    fifth = _ticket(cast, held, "fifth")
    with monkeypatch.context() as broken:
        broken.setattr(
            automations,
            "effects",
            lambda: {**real, "tags": replace(real["tags"], run=refuses)},
        )
        _job(cast)
    failed = [
        run_id
        for run_id, (status, _) in _runs(cast, rule_id).items()
        if run_id not in before and status == "failed"
    ]
    assert len(failed) == 1
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        would = automation_again.preview(ctx.db, ctx.tenant_id, me, rule_id, failed[0])
        assert not would.why, would.why
        automation_again.try_again(ctx.db, ctx.tenant_id, me, rule_id, failed[0])
    _job(cast)
    assert "again" in _tags(cast, fifth)

    # put away, and brought back switched off
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        assert automations.archive(ctx.db, ctx.tenant_id, me, rule_id).archived_at
    with cast.acting("lead", "supervisor") as ctx:
        me = UUID(ctx.actor_id)
        returned = automations.bring_back(ctx.db, ctx.tenant_id, me, rule_id)
        assert returned.archived_at is None and not returned.enabled
    raise Missing(
        "automation and custom fields, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "automations",
                    "rules are switched one at a time or all at once, never for one "
                    "kind of record",
                ),
                gap("lists", "no page lists the bulk jobs that ran"),
            )
        )
    )
