# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""What the wiring found missing: public names, who chose the assignee, the ticket's
facts after a change, and a public category path."""

from __future__ import annotations

import uuid

import dotmac_ticketing
import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_ticketing import actions, categories, people
from dotmac_ticketing.contracts import (
    CreateTicket,
    PersonRole,
    SaveCategory,
    TicketActor,
    TicketEdit,
)
from sqlalchemy import text
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    OTHER,
    PERSON,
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

RULE = TicketActor("rule", ref="assignment-rule")


def S(tenant):
    return TenantScope(tenant)


def opn(db, tenant, ports, actor=STAFF, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=actor, holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def wired(ports):
    import dataclasses

    return dataclasses.replace(ports, roles=("helper",))


def test_people_relations_and_categories_are_public_names():
    for name in ("people", "relations", "categories", "actions"):
        assert name in dotmac_ticketing.__all__ and hasattr(dotmac_ticketing, name), (
            name
        )
    assert callable(dotmac_ticketing.people.set_roles)
    assert callable(dotmac_ticketing.relations.merge)
    assert callable(dotmac_ticketing.categories.category_path)


def test_the_assignee_remembers_who_chose_it(app, tenant, kit):
    ports, _, _, fake, _ = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        by_person = opn(db, tenant, ports, assigned_to_id=PERSON)
        by_rule = opn(db, tenant, ports, actor=RULE, assigned_to_id=OTHER, assignment_source="rule")  # fmt: skip
        free = opn(db, tenant, ports)
        src = lambda t: db.execute(text("SELECT assignee_source FROM mod_tkt.tickets WHERE id = :i"), {"i": t.id}).scalar_one()  # fmt: skip
        assert (src(by_person), src(by_rule), src(free)) == ("person", "rule", "person")  # fmt: skip
        kw = dict(scope=S(tenant), holds=holds_all, ports=ports)
        # a rule never replaces or clears what a person chose
        with pytest.raises(ConflictError, match="chosen by a person"):
            actions.assign(db, actor=RULE, ticket_id=by_person.id, expected_version=1, assignee_id=OTHER, **kw)  # fmt: skip
        with pytest.raises(ConflictError, match="chosen by a person"):
            actions.assign(db, actor=RULE, ticket_id=by_person.id, expected_version=1, assignee_id=None, **kw)  # fmt: skip
        assert db.execute(text("SELECT assigned_to_id FROM mod_tkt.tickets WHERE id = :i"), {"i": by_person.id}).scalar_one() == PERSON  # fmt: skip
        # a rule may fill a free ticket and replace its own choice; a person may replace a rule's
        done = actions.assign(db, actor=RULE, ticket_id=free.id, expected_version=1, assignee_id=PERSON, **kw)  # fmt: skip
        assert src(free) == "rule" and done.assigned_to_id == PERSON
        actions.assign(db, actor=RULE, ticket_id=free.id, expected_version=2, assignee_id=OTHER, **kw)  # fmt: skip
        actions.assign(db, actor=STAFF, ticket_id=by_rule.id, expected_version=1, assignee_id=PERSON, **kw)  # fmt: skip
        assert src(by_rule) == "person"
        # imports and old rows count as a person's choice
        assert db.execute(text("SELECT column_default FROM information_schema.columns WHERE table_name = 'tickets' AND column_name = 'assignee_source'")).scalar_one() .startswith("'person'")  # fmt: skip
        db.rollback()


def test_a_rule_never_replaces_a_role_a_person_chose(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(scope=S(tenant), holds=holds_all, ports=ports, ticket_id=t.id)
        people.set_roles(db, actor=STAFF, expected_version=1, roles=[PersonRole("helper", PERSON)], **kw)  # fmt: skip
        with pytest.raises(ConflictError, match="chosen by a person"):
            people.set_roles(db, actor=RULE, expected_version=2, roles=[PersonRole("helper", OTHER)], **kw)  # fmt: skip
        with pytest.raises(ConflictError, match="chosen by a person"):
            people.remove_person(db, actor=RULE, expected_version=2, role="helper", person_id=PERSON, **kw)  # fmt: skip
        # adding next to it is fine, and the rule may later remove its own
        people.add_person(db, actor=RULE, expected_version=2, role="helper", person_id=OTHER, **kw)  # fmt: skip
        people.remove_person(db, actor=RULE, expected_version=3, role="helper", person_id=OTHER, **kw)  # fmt: skip
        assert people.people_on(db, scope=S(tenant), ticket_ids=[t.id])[t.id] == (PersonRole("helper", PERSON),)  # fmt: skip
        db.rollback()


def test_the_category_path_is_public_nearest_first(app, tenant):
    with tenant_session(app, tenant) as db:
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, expected_version=None)
        categories.save_category(db, category=SaveCategory(code="net", name="Network"), **kw)  # fmt: skip
        child = categories.save_category(db, category=SaveCategory(code="net-out", name="Outage", parent_code="net"), **kw)  # fmt: skip
        assert categories.category_path(db, scope=S(tenant), category_id=child) == ("net-out", "net")  # fmt: skip
        assert categories.category_path(db, scope=S(tenant), category_id=None) == ()
        db.rollback()


def test_an_observer_gets_the_facts_after_the_change(app, tenant, kit):
    ports, _, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, expected_version=None)
        categories.save_category(db, category=SaveCategory(code="net", name="Network"), **kw)  # fmt: skip
        categories.save_category(db, category=SaveCategory(code="net-out", name="Outage", parent_code="net"), **kw)  # fmt: skip
        t = opn(db, tenant, ports, category_code="net-out", requested_by_id=CUSTOMER_ID, requester_kind="customer", tags=("b", "a"))  # fmt: skip
        after = observer.changes[-1].after
        assert (after.status, after.priority, after.tags, after.category_path) == ("new", "medium", ("a", "b"), ("net-out", "net"))  # fmt: skip
        assert after.requested_by_id == CUSTOMER_ID and after.assigned_to_id is None
        actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, edit=TicketEdit(tags=("z",)), ports=ports)  # fmt: skip
        after = observer.changes[-1].after
        assert after.tags == ("z",) and after.category_path == ("net-out", "net")
        db.rollback()


CUSTOMER_ID = uuid.uuid4()
