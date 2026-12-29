# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""Findings of the independent review of 5c7c7eb85, each as a test."""

from __future__ import annotations

import dataclasses
import inspect
import threading
import time
import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_ticketing import actions, bulk, categories, people, relations, service
from dotmac_ticketing import links as links_mod
from dotmac_ticketing.contracts import (
    BulkChange,
    CreateTicket,
    LinkKind,
    LinkRef,
    MoveRefused,
    MoveVerdict,
    NeededLinkGroup,
    PersonRole,
    SaveCategory,
    TicketActor,
    TicketEdit,
)
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_ticketing.models import TenantTicketComment
from sqlalchemy import select, text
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

RULE = TicketActor("rule", ref="r1")
SYSTEM = TicketActor("system", ref="timer")
A, B = uuid.uuid4(), uuid.uuid4()


def S(tenant):
    return TenantScope(tenant)


def opn(db, tenant, ports, actor=STAFF, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=actor, holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def fresh(db, tenant, t):
    return service.get_ticket(db, scope=S(tenant), ticket_id=t.id)


def wired(ports, files=None):
    return dataclasses.replace(
        ports,
        link_kinds=(LinkKind("station", "Station"),),
        roles=("helper",),
        **({"files": files} if files is not None else {}),
    )  # fmt: skip


class Files:
    def __init__(self):
        self.moves = []

    def attach(self, *a, **k):
        pass

    def list(self, db, scope, kind, ids):
        return {}

    def move(self, db, scope, from_ticket, to_ticket):
        self.moves.append((from_ticket, to_ticket))

    def remove(self, db, scope, records):
        pass


def say(db, tenant, ports, t, body, internal=False):
    return actions.reply(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, body=body, is_internal=internal, key=uuid.uuid4().hex, proof=None, ports=ports)  # fmt: skip


def do_merge(db, tenant, ports, a, b, **extra):
    return relations.merge(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=a.id, expected_version=fresh(db, tenant, a).version, into_id=b.id, into_version=fresh(db, tenant, b).version, reason=None, **extra)  # fmt: skip


# 1 ──────────────────────────────────────────────────────────────────────────
def test_a_merge_does_not_show_one_customers_words_to_another(app, tenant, kit):
    files = Files()
    ports = wired(kit[0], files)
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=A, requester_kind="customer")
        b = opn(db, tenant, ports, requested_by_id=B, requester_kind="customer")
        c = opn(db, tenant, ports, requested_by_id=A, requester_kind="customer")
        say(db, tenant, ports, a, "A's public words")
        with pytest.raises(BadRequestError, match="different requesters"):
            do_merge(db, tenant, ports, a, b)
        assert fresh(db, tenant, a).status != "merged" and not files.moves
        do_merge(db, tenant, ports, a, b, accept_different_requesters=True)
        moved = db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == b.id)).all()  # fmt: skip
        assert [x.is_internal for x in moved if x.body == "A's public words"] == [True]
        assert files.moves == [(a.id, b.id)]
        told = db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == a.id)).all()  # fmt: skip
        public = [x.body for x in told if not x.is_internal]
        assert public and all(str(b.id) not in x and b.number not in x for x in public)
        # the same requester needs no acceptance and moves nothing to internal
        d = opn(db, tenant, ports, requested_by_id=A, requester_kind="customer")
        say(db, tenant, ports, c, "same requester words")
        do_merge(db, tenant, ports, c, d)
        kept = db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == d.id, TenantTicketComment.body == "same requester words")).all()  # fmt: skip
        assert [x.is_internal for x in kept] == [False]
        db.rollback()


# 2 ──────────────────────────────────────────────────────────────────────────
def test_bulk_needs_the_apps_unit_and_does_not_overwrite_a_colleague(app, tenant, kit):
    assert inspect.signature(bulk.apply_bulk).parameters["each"].default is inspect.Parameter.empty  # fmt: skip
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        t = opn(db, tenant, ports)
        change = BulkChange(priority=Priority.URGENT)
        key = bulk.preview_bulk(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=[t.id], change=change).preview_key  # fmt: skip

        def each(work):  # a colleague saves in between
            actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, edit=TicketEdit(title="colleague"), ports=ports)  # fmt: skip
            work()

        result = bulk.apply_bulk(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=[t.id], change=change, preview_key=key, each=each, ports=ports)  # fmt: skip
        assert [(r.done, r.refused) for r in result.rows] == [(False, "stale_ticket_version")]  # fmt: skip
        now = fresh(db, tenant, t)
        assert (now.title, now.priority) == ("colleague", "medium")
        db.rollback()


# 3 ──────────────────────────────────────────────────────────────────────────
def race(app, tenant, first, second, hold=0.8):
    out = []
    started = threading.Event()

    def one():
        with tenant_session(app, tenant) as db:
            first(db)
            started.set()
            time.sleep(hold)
            db.commit()

    def two():
        started.wait(10)
        with tenant_session(app, tenant) as db:
            try:
                second(db)
                db.commit()
                out.append("done")
            except Exception as exc:
                db.rollback()
                out.append(type(exc).__name__)

    ts = [threading.Thread(target=one), threading.Thread(target=two)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    return out


def test_a_reply_during_a_merge_is_refused_not_stranded(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        db.commit()
    out = race(
        app, tenant,
        lambda db: do_merge(db, tenant, ports, fresh(db, tenant, a), fresh(db, tenant, b)),
        lambda db: say(db, tenant, ports, a, "late"),
    )  # fmt: skip
    assert out == ["BadRequestError"], out
    with tenant_session(app, tenant) as db:
        n = db.execute(text("SELECT count(*) FROM mod_tkt.ticket_comments WHERE ticket_id = :t AND body = 'late'"), {"t": a.id}).scalar_one()  # fmt: skip
        assert n == 0
        db.rollback()


# 4 ──────────────────────────────────────────────────────────────────────────
def test_two_saves_of_needed_links_at_once_one_wins(app, tenant):
    with tenant_session(app, tenant) as db:
        cid = categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code="race", name="R"), expected_version=None)  # fmt: skip
        v = categories.category_version(db, scope=S(tenant), category_id=cid)
        db.commit()
    kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=v)  # fmt: skip
    out = race(
        app, tenant,
        lambda db: categories.set_needed_links(db, groups=[NeededLinkGroup(("a",))], **kw),
        lambda db: categories.set_needed_links(db, groups=[NeededLinkGroup(("b",))], **kw),
    )  # fmt: skip
    assert out == ["ConflictError"], out


# 5 ──────────────────────────────────────────────────────────────────────────
def test_choosing_the_value_already_shown_is_a_choice(app, tenant, kit):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code="urgent", name="U", default_priority=Priority.URGENT), expected_version=None)  # fmt: skip
        t = opn(db, tenant, ports)  # priority "medium" came from the default
        kw = dict(
            scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id
        )
        t = actions.edit_ticket(db, expected_version=1, edit=TicketEdit(priority=Priority.MEDIUM), **kw)  # fmt: skip
        assert t.priority_source == "chosen"
        t = actions.edit_ticket(db, expected_version=t.version, edit=TicketEdit(category_code="urgent"), **kw)  # fmt: skip
        assert t.priority == "medium"
        db.rollback()


# 6 ──────────────────────────────────────────────────────────────────────────
def test_a_person_confirming_a_rules_assignee_makes_it_theirs(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, actor=RULE, assigned_to_id=OTHER, assignment_source="rule")  # fmt: skip
        assert t.assignee_source == "rule"
        kw = dict(scope=S(tenant), holds=holds_all, ports=ports, ticket_id=t.id)
        t = actions.assign(db, actor=STAFF, expected_version=1, assignee_id=OTHER, **kw)
        assert (t.assignee_source, t.version) == ("person", 2)
        with pytest.raises(ConflictError, match="chosen by a person"):
            actions.assign(db, actor=RULE, expected_version=2, assignee_id=PERSON, **kw)
        db.rollback()


def test_in_a_merge_a_person_wins_over_a_rule(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        people.add_person(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=a.id, expected_version=1, role="helper", person_id=OTHER)  # fmt: skip
        people.add_person(db, scope=S(tenant), actor=RULE, holds=holds_all, ports=ports, ticket_id=b.id, expected_version=1, role="helper", person_id=OTHER)  # fmt: skip
        do_merge(db, tenant, ports, a, b)
        (row,) = people.people_on(db, scope=S(tenant), ticket_ids=[b.id])[b.id]
        assert (row.person_id, row.source) == (OTHER, "person")
        db.rollback()


# 7 ──────────────────────────────────────────────────────────────────────────
def test_a_related_pair_exists_once_even_when_both_sides_relate_at_once(
    app, tenant, kit
):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        db.commit()
    kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, kind="related", reason=None)  # fmt: skip
    race(
        app, tenant,
        lambda db: relations.relate(db, ticket_id=a.id, other_id=b.id, expected_version=1, **kw),
        lambda db: relations.relate(db, ticket_id=b.id, other_id=a.id, expected_version=1, **kw),
        hold=0.5,
    )  # fmt: skip
    with tenant_session(app, tenant) as db:
        n = db.execute(text("SELECT count(*) FROM mod_tkt.ticket_relations WHERE kind = 'related' AND ticket_id IN (:a, :b)"), {"a": a.id, "b": b.id}).scalar_one()  # fmt: skip
        assert n == 1
        db.rollback()


# 8 ──────────────────────────────────────────────────────────────────────────
def test_add_link_has_the_same_length_checks_as_open(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1)  # fmt: skip
        with pytest.raises(BadRequestError, match="at most 180"):
            links_mod.add_link(db, link=LinkRef("station", ref_text="x" * 181), **kw)
        with pytest.raises(BadRequestError, match="at most 200"):
            links_mod.add_link(db, link=LinkRef("station", ref_text="x", label="y" * 201), **kw)  # fmt: skip
        db.rollback()


# the extra rules ────────────────────────────────────────────────────────────
def test_a_system_actor_needs_to_say_so_to_replace_a_persons_choice(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, assigned_to_id=PERSON)
        kw = dict(scope=S(tenant), holds=holds_all, ports=ports, ticket_id=t.id)
        with pytest.raises(ConflictError, match="chosen by a person"):
            actions.assign(
                db, actor=SYSTEM, expected_version=1, assignee_id=OTHER, **kw
            )
        done = actions.assign(db, actor=SYSTEM, expected_version=1, assignee_id=OTHER, replace_chosen=True, **kw)  # fmt: skip
        assert done.assigned_to_id == OTHER
        free = opn(db, tenant, ports)  # a ticket nobody holds may be filled
        filled = actions.assign(db, actor=RULE, ticket_id=free.id, scope=S(tenant), holds=holds_all, ports=ports, expected_version=1, assignee_id=PERSON)  # fmt: skip
        assert filled.assigned_to_id == PERSON
        db.rollback()


def test_a_rule_fills_an_empty_team_but_never_replaces_a_chosen_one(app, tenant, kit):
    ports = wired(kit[0])
    other_team = uuid.uuid4()
    kit[3].can_team_be_assigned = lambda db, scope, check: (
        check.team_id in (TEAM, other_team)
    )  # type: ignore[method-assign]
    with tenant_session(app, tenant) as db:
        empty, chosen = (
            opn(db, tenant, ports),
            opn(db, tenant, ports, assigned_team_id=TEAM),
        )
        kw = dict(
            scope=S(tenant), holds=holds_all, ports=ports, actor=RULE, assignee_id=None
        )
        filled = actions.assign(
            db, ticket_id=empty.id, expected_version=1, team_id=TEAM, **kw
        )
        assert filled.assigned_team_id == TEAM
        with pytest.raises(ConflictError, match="chosen by a person"):
            actions.assign(db, ticket_id=chosen.id, expected_version=1, team_id=other_team, **kw)  # fmt: skip
        # an automation that sets a priority on purpose may still do so
        actions.edit_ticket(db, scope=S(tenant), actor=RULE, holds=holds_all, ticket_id=chosen.id, expected_version=1, edit=TicketEdit(priority=Priority.URGENT), ports=ports)  # fmt: skip
        assert fresh(db, tenant, chosen).priority == "urgent"
        db.rollback()


def test_merge_asks_the_apps_guard(app, tenant, kit):
    ports, _, guard, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        guard.verdict = MoveVerdict(False, "work order still open")
        with pytest.raises(MoveRefused):
            do_merge(db, tenant, ports, a, b)
        assert fresh(db, tenant, a).status != "merged"
        guard.verdict = MoveVerdict(True)
        do_merge(db, tenant, ports, a, b)
        assert guard.asked[-1].target is Status.MERGED
        db.rollback()


def test_people_on_says_who_chose_each_role_for_staff(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, people=(PersonRole("helper", PERSON),))
        people.add_person(db, scope=S(tenant), actor=RULE, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1, role="helper", person_id=OTHER)  # fmt: skip
        rows = people.people_on(db, scope=S(tenant), ticket_ids=[t.id])[t.id]
        assert {(r.person_id, r.source) for r in rows} == {(PERSON, "person"), (OTHER, "rule")}  # fmt: skip
        db.rollback()


def test_a_persons_choice_is_refused_with_its_own_public_class(app, tenant, kit):
    import dotmac_ticketing as pkg
    from dotmac_ticketing.contracts import ChosenByPerson

    assert pkg.ChosenByPerson is ChosenByPerson and issubclass(ChosenByPerson, ConflictError)  # fmt: skip
    assert pkg.TicketNotAssignable.__name__ == "TicketNotAssignable"
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, assigned_to_id=PERSON)
        with pytest.raises(ChosenByPerson):
            actions.assign(db, scope=S(tenant), actor=RULE, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1, assignee_id=OTHER)  # fmt: skip
        db.rollback()
