# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""Nothing changes, nothing is written or told (so rules and clocks never run for
nothing), and a priority or team that a person chose never follows a category."""

from __future__ import annotations

from dotmac_kernel.exceptions import ConflictError
import dataclasses
import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions, categories, reasons
from dotmac_ticketing import settings as tenant_settings
from dotmac_ticketing.contracts import (
    CreateTicket,
    NeededLinkGroup,
    Priority,
    SaveCategory,
    SaveReason,
    Status,
    TicketEdit,
)
from sqlalchemy import text
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    OTHER,
    STAFF,
    TEAM,
    _no_reason_needed,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import tenant_session


def S(tenant):
    return TenantScope(tenant)


def opn(db, tenant, ports, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def cat(db, tenant, code, version=None, **kw):
    return categories.save_category(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        category=SaveCategory(code=code, name=code, **kw), expected_version=version,
    )  # fmt: skip


def edit(db, tenant, ports, t, **kw):
    return actions.edit_ticket(
        db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, edit=TicketEdit(**kw), ports=ports,
    )  # fmt: skip


def test_a_chosen_priority_is_never_replaced_but_a_default_one_follows_the_category(
    app, tenant, kit
):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        cat(db, tenant, "urgent", default_priority=Priority.URGENT)
        cat(db, tenant, "low", default_priority=Priority.LOW)
        cat(db, tenant, "none")
        chose_medium = opn(
            db, tenant, ports, priority=Priority.MEDIUM
        )  # a person's own choice
        assert chose_medium.priority_source == "chosen"
        kept = edit(db, tenant, ports, chose_medium, category_code="urgent")
        assert kept.priority == "medium"
        plain = opn(db, tenant, ports)
        assert (plain.priority, plain.priority_source) == ("medium", "default")
        followed = edit(db, tenant, ports, plain, category_code="urgent")
        assert (followed.priority, followed.priority_source) == ("urgent", "category")
        again = edit(db, tenant, ports, followed, category_code="low")
        assert (again.priority, again.priority_source) == ("low", "category")
        back = edit(db, tenant, ports, again, category_code="none")
        assert (back.priority, back.priority_source) == ("medium", "default")
        # once a person sets it, the category no longer moves it
        set_by_person = edit(
            db,
            tenant,
            ports,
            edit(db, tenant, ports, back, category_code="low"),
            priority=Priority.HIGH,
        )
        assert set_by_person.priority_source == "chosen"
        stays = edit(db, tenant, ports, set_by_person, category_code="urgent")
        assert stays.priority == "high"
        db.rollback()


def test_a_team_from_a_category_follows_the_next_one_but_a_chosen_team_does_not(
    app, tenant, kit
):
    ports, _, _, people, _ = kit
    other_team = uuid.uuid4()
    original = people.can_team_be_assigned
    people.can_team_be_assigned = lambda db, scope, check: (
        check.team_id in (TEAM, other_team) or original(db, scope, check)
    )  # type: ignore[method-assign]
    with tenant_session(app, tenant) as db:
        cat(db, tenant, "one", default_team_id=TEAM)
        cat(db, tenant, "two", default_team_id=other_team)
        cat(db, tenant, "three")
        t = opn(db, tenant, ports, category_code="one")
        assert (t.assigned_team_id, t.team_source) == (TEAM, "category")
        t = edit(db, tenant, ports, t, category_code="two")
        assert (t.assigned_team_id, t.team_source) == (other_team, "category")
        t = edit(db, tenant, ports, t, category_code="three")  # no team in the new one
        assert (t.assigned_team_id, t.team_source) == (None, "chosen")
        # a team a person set stays
        mine = opn(db, tenant, ports, assigned_team_id=TEAM)
        assert mine.team_source == "chosen"
        assert (
            edit(db, tenant, ports, mine, category_code="two").assigned_team_id == TEAM
        )
        # an assign makes it chosen, even to the same team a category gave
        gave = opn(db, tenant, ports, category_code="one")
        assigned = actions.assign(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=gave.id, expected_version=gave.version, assignee_id=None, team_id=other_team, ports=ports)  # fmt: skip
        assert (assigned.assigned_team_id, assigned.team_source) == (
            other_team,
            "chosen",
        )
        db.rollback()


def test_nothing_changes_so_no_version_no_history_and_no_event(app, tenant, kit):
    ports, recorder, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        t = opn(
            db,
            tenant,
            ports,
            title="same",
            assigned_to_id=OTHER,
            priority=Priority.MEDIUM,
        )
        events, told, audits = (
            len(recorder.events),
            len(observer.changes),
            len(recorder.audits),
        )

        def quiet_after(label, ticket):
            assert (
                ticket.version,
                len(recorder.events),
                len(observer.changes),
                len(recorder.audits),
            ) == (t.version, events, told, audits), label

        quiet_after(
            "edit", edit(db, tenant, ports, t, title="same", priority=Priority.MEDIUM)
        )
        quiet_after("assign", actions.assign(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=t.version, assignee_id=OTHER, ports=ports))  # fmt: skip
        quiet_after("move", actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=t.version, target=Status.NEW, ports=ports))  # fmt: skip
        db.rollback()


def test_saving_the_same_category_links_reason_or_settings_changes_nothing(
    app, tenant, kit
):
    heard = []

    class Hook:
        def saved(self, db, scope, event):
            heard.append(event)

    ports = dataclasses.replace(kit[0], categories=Hook())
    with tenant_session(app, tenant) as db:
        cid = categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, category=SaveCategory(code="c", name="C"))  # fmt: skip
        again = categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, category=SaveCategory(code="c", name="C"), expected_version=1)  # fmt: skip
        assert again == cid and len(heard) == 1  # no second event
        assert (
            next(
                c
                for c in categories.category_tree(db, scope=S(tenant))
                if c.code == "c"
            ).version
            == 1
        )
        categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, category=SaveCategory(code="c", name="C", response_hours=4), expected_version=1)  # fmt: skip
        assert (
            len(heard) == 2 and heard[-1].version == 1
        )  # hours are told, no new version
        with pytest.raises(ConflictError, match="changed"):
            categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, category=SaveCategory(code="c", name="C"), expected_version=9)  # fmt: skip
        groups = [NeededLinkGroup(("a", "b")), NeededLinkGroup(("c",))]
        categories.set_needed_links(db, scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=S(tenant), category_id=cid), groups=groups, ports=ports)  # fmt: skip
        v = next(
            c for c in categories.category_tree(db, scope=S(tenant)) if c.code == "c"
        ).version
        categories.set_needed_links(db, scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=S(tenant), category_id=cid), groups=[NeededLinkGroup(("c",)), NeededLinkGroup(("b", "a"))], ports=ports)  # fmt: skip
        assert (
            next(
                c
                for c in categories.category_tree(db, scope=S(tenant))
                if c.code == "c"
            ).version
            == v
        )
        reasons.save_reason(db, scope=S(tenant), actor=STAFF, holds=holds_all, reason=SaveReason("r1", "R", (Status.ON_HOLD,)))  # fmt: skip
        reasons.save_reason(db, scope=S(tenant), actor=STAFF, holds=holds_all, expected_version=1, reason=SaveReason("r1", "R", (Status.ON_HOLD,)))  # fmt: skip
        assert (
            db.execute(
                text("SELECT version FROM mod_tkt.ticket_reasons WHERE code = 'r1'")
            ).scalar_one()
            == 1
        )
        first = tenant_settings.ensure_defaults(db, scope=S(tenant))
        same = tenant_settings.save_settings(db, scope=S(tenant), actor=STAFF, holds=holds_all, settings=first, expected_version=1)  # fmt: skip
        assert same.version == 1
        db.rollback()
