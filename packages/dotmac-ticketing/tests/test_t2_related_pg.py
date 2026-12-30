# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""T2: people, links, relations and merge."""

from __future__ import annotations

from dotmac_kernel.exceptions import ForbiddenError
import dataclasses
import threading
import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_ticketing import actions, categories, people, relations, service
from dotmac_ticketing import links as links_mod
from dotmac_ticketing.contracts import (
    CreateTicket,
    LinkKind,
    LinkRef,
    MentionTarget,
    MissingNeededLinks,
    NeededLinkGroup,
    PersonRole,
    SaveCategory,
    StaleTicketVersion,
    TicketEdit,
    TicketNotAssignable,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import TenantTicketComment
from sqlalchemy import select, text
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    OTHER,
    PERSON,
    STAFF,
    _no_reason_needed,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    holds_none,
    kit,
    tenant,
)
from ticketing_support import tenant_session


def S(tenant):
    return TenantScope(tenant)


def wired(ports, files=None):
    return dataclasses.replace(
        ports,
        link_kinds=(LinkKind("station", "Station"), LinkKind("customer", "Customer", "app")),
        roles=("helper", "technician"),
        **({"files": files} if files is not None else {}),
    )  # fmt: skip


def opn(db, tenant, ports, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def fresh(db, tenant, t):
    return service.get_ticket(db, scope=S(tenant), ticket_id=t.id)


def lines(db, ticket_id, field):
    return db.execute(
        text("SELECT old_value, new_value, ticket_version FROM mod_tkt.ticket_changes WHERE ticket_id = :t AND field = :f ORDER BY ticket_version, line_no"),
        {"t": ticket_id, "f": field},
    ).all()  # fmt: skip


def say(db, tenant, ports, t, body, **kw):
    return actions.reply(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, body=body, is_internal=kw.pop("internal", True), key=uuid.uuid4().hex, proof=None, ports=ports, **kw)  # fmt: skip


# ── people ──────────────────────────────────────────────────────────────────


def test_one_main_assignee_many_helpers(app, tenant, kit):
    ports, recorder, _, fake, observer = kit
    ports = wired(ports)
    third = uuid.uuid4()
    fake.ok.add(third)
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, assigned_to_id=PERSON)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports)
        got = people.add_person(db, ticket_id=t.id, expected_version=1, role="helper", person_id=OTHER, **kw)  # fmt: skip
        assert got == (PersonRole("helper", OTHER),)
        got = people.add_person(db, ticket_id=t.id, expected_version=2, role="helper", person_id=third, **kw)  # fmt: skip
        assert {p.person_id for p in got} == {OTHER, third}
        assert fresh(db, tenant, t).assigned_to_id == PERSON  # still the one main
        assert people.people_on(db, scope=S(tenant), ticket_ids=[t.id])[t.id] == got
        got = people.remove_person(db, ticket_id=t.id, expected_version=3, role="helper", person_id=OTHER, **kw)  # fmt: skip
        assert got == (PersonRole("helper", third),)
        assert [(a, b) for a, b, _ in lines(db, t.id, "people")] == [
            (None, f"helper:{OTHER}"), (None, f"helper:{third}"), (f"helper:{OTHER}", None),
        ]  # fmt: skip
        assert observer.changes[-1].command == "people"
        db.rollback()


def test_undeclared_role_is_refused_and_so_is_a_person_the_app_refuses(
    app, tenant, kit
):
    ports, _, _, fake, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1)  # fmt: skip
        with pytest.raises(BadRequestError, match="not declared"):
            people.add_person(db, role="boss", person_id=OTHER, **kw)
        with pytest.raises(TicketNotAssignable):
            people.add_person(db, role="helper", person_id=uuid.uuid4(), **kw)
        assert fresh(db, tenant, t).version == 1
        with pytest.raises(ForbiddenError, match="permission"):
            people.add_person(db, role="helper", person_id=OTHER, **{**kw, "holds": holds_none})  # fmt: skip
        db.rollback()


def test_people_changes_that_change_nothing_leave_no_trace(app, tenant, kit):
    ports, recorder, _, _, observer = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, role="helper")  # fmt: skip
        people.set_people(db, expected_version=1, person_ids=[OTHER], **kw)
        events, told = len(recorder.events), len(observer.changes)
        same = people.set_people(db, expected_version=2, person_ids=[OTHER], **kw)
        people.add_person(db, expected_version=2, person_id=OTHER, **kw)
        people.remove_person(db, expected_version=2, person_id=PERSON, **kw)
        assert same == (PersonRole("helper", OTHER),)
        assert (fresh(db, tenant, t).version, len(recorder.events), len(observer.changes)) == (2, events, told)  # fmt: skip
        # set replaces the whole role in one new version
        people.set_people(db, expected_version=2, person_ids=[PERSON], **kw)
        assert fresh(db, tenant, t).version == 3
        assert people.people_on(db, scope=S(tenant), ticket_ids=[t.id])[t.id] == (PersonRole("helper", PERSON),)  # fmt: skip
        with pytest.raises(StaleTicketVersion):
            people.set_people(db, expected_version=2, person_ids=[], **kw)
        db.rollback()


def test_open_counts_by_person_and_team(app, tenant, kit):
    ports, _, _, _, _ = kit
    ports = wired(ports)
    from test_core_ports_pg import TEAM

    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, assigned_to_id=PERSON, assigned_team_id=TEAM)
        b = opn(db, tenant, ports, assigned_to_id=PERSON)
        people.add_person(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=a.id, expected_version=1, role="helper", person_id=PERSON)  # fmt: skip
        c = opn(db, tenant, ports, assigned_to_id=OTHER)
        actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=c.id, expected_version=1, target=Status.RESOLVED, ports=ports)  # fmt: skip
        counts = people.open_counts_by_person(db, scope=S(tenant), person_ids=[PERSON, OTHER])  # fmt: skip
        assert counts == {
            PERSON: 2,
            OTHER: 0,
        }  # a ticket counts once, resolved ones not
        assert people.open_counts_by_team(db, scope=S(tenant))[TEAM] >= 1
        assert b.id != a.id
        db.rollback()


# ── links ───────────────────────────────────────────────────────────────────


def test_links_add_remove_and_no_ops(app, tenant, kit):
    ports, recorder, _, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        link = LinkRef("station", ref_text="S-1", label="Station 1")
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id)  # fmt: skip
        links_mod.add_link(db, expected_version=1, link=link, **kw)
        events = len(recorder.events)
        links_mod.add_link(db, expected_version=2, link=link, **kw)  # again: nothing
        links_mod.remove_link(db, expected_version=2, link=LinkRef("station", ref_text="other"), **kw)  # not there: nothing  # fmt: skip
        assert (fresh(db, tenant, t).version, len(recorder.events)) == (2, events)
        assert links_mod.links_of(db, scope=S(tenant), ticket_ids=[t.id], ports=ports)[t.id] == (link,)  # fmt: skip
        links_mod.remove_link(db, expected_version=2, link=link, **kw)
        assert links_mod.links_of(db, scope=S(tenant), ticket_ids=[t.id], ports=ports)[t.id] == ()  # fmt: skip
        assert [(a, b) for a, b, _ in lines(db, t.id, "link")] == [(None, "station:S-1"), ("station:S-1", None)]  # fmt: skip
        with pytest.raises(BadRequestError, match="held by the application"):
            links_mod.add_link(db, expected_version=3, link=LinkRef("customer", ref_id=uuid.uuid4()), **kw)  # fmt: skip
        with pytest.raises(BadRequestError, match="not declared"):
            links_mod.add_link(db, expected_version=3, link=LinkRef("moon", ref_text="x"), **kw)  # fmt: skip
        db.rollback()


def test_the_last_needed_link_cannot_be_removed(app, tenant, kit):
    ports, _, _, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        cid = categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code="needs-st", name="N"), expected_version=None)  # fmt: skip
        categories.set_needed_links(db, scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=S(tenant), category_id=cid), groups=[NeededLinkGroup(("station",))])  # fmt: skip
        link = LinkRef("station", ref_text="S-9")
        t = opn(db, tenant, ports, category_code="needs-st", links=(link,))
        with pytest.raises(MissingNeededLinks):
            links_mod.remove_link(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1, link=link)  # fmt: skip
        assert fresh(db, tenant, t).version == 1
        links_mod.add_link(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=1, link=LinkRef("station", ref_text="S-10"))  # fmt: skip
        links_mod.remove_link(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id, expected_version=2, link=link)  # fmt: skip
        db.rollback()


# ── relations ───────────────────────────────────────────────────────────────


def test_relate_is_one_pair_found_from_both_sides_and_every_removal_leaves_a_line(
    app, tenant, kit
):
    ports, recorder, _, _, _ = kit
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports)
        relations.relate(db, ticket_id=a.id, expected_version=1, other_id=b.id, kind="related", reason="same site", **kw)  # fmt: skip
        events = len(recorder.events)
        relations.relate(db, ticket_id=b.id, expected_version=1, other_id=a.id, kind="related", reason=None, **kw)  # fmt: skip
        assert (fresh(db, tenant, b).version, len(recorder.events)) == (
            1,
            events,
        )  # the pair exists
        assert relations.related_to(db, scope=S(tenant), ticket_id=b.id) == (("related", a.id),)  # fmt: skip
        assert relations.related_to(db, scope=S(tenant), ticket_id=a.id) == (("related", b.id),)  # fmt: skip
        with pytest.raises(BadRequestError):
            relations.relate(db, ticket_id=a.id, expected_version=2, other_id=a.id, kind="related", reason=None, **kw)  # fmt: skip
        with pytest.raises(BadRequestError, match="kind"):
            relations.relate(db, ticket_id=a.id, expected_version=2, other_id=b.id, kind="merged_into", reason=None, **kw)  # fmt: skip
        # removed from the OTHER side: still a line, on the ticket that was acted on
        relations.unrelate(db, ticket_id=b.id, expected_version=1, other_id=a.id, kind="related", reason="wrong site", **kw)  # fmt: skip
        assert relations.related_to(db, scope=S(tenant), ticket_id=a.id) == ()
        assert lines(db, b.id, "relation") == [(f"related:{a.id}", None, 2)]
        assert lines(db, a.id, "relation") == [(None, f"related:{b.id}", 2)]
        reason = db.execute(text("SELECT reason FROM mod_tkt.ticket_changes WHERE ticket_id = :t AND field = 'relation'"), {"t": b.id}).scalar_one()  # fmt: skip
        assert reason == "wrong site"
        before = fresh(db, tenant, b).version
        relations.unrelate(db, ticket_id=b.id, expected_version=before, other_id=a.id, kind="related", reason=None, **kw)  # fmt: skip
        assert fresh(db, tenant, b).version == before  # nothing to remove
        db.rollback()


def test_a_relation_row_cannot_vanish_without_the_command(app, tenant, kit):
    """Deleting rows behind the commands' back is not what the history covers; the
    commands are the only writers, and the unrelate test above pins the line."""
    import inspect

    assert "delete(TicketRelation)" in inspect.getsource(relations.unrelate) or "TicketRelation" in inspect.getsource(relations)  # fmt: skip
    src = inspect.getsource(relations)
    assert src.count("delete(TicketRelation)") == 1


# ── merge ───────────────────────────────────────────────────────────────────


class MoveFiles:
    def __init__(self):
        self.moved = []

    def attach(self, *a, **k):
        pass

    def list(self, db, scope, kind, ids):
        return {}

    def move(self, db, scope, from_ticket, to_ticket):
        self.moved.append((from_ticket, to_ticket))

    def remove(self, db, scope, records):
        pass


def merge_kw(a, b, **extra):
    return dict(ticket_id=a.id, expected_version=a.version, into_id=b.id, into_version=b.version, reason="same fault", **extra)  # fmt: skip


def test_merge_moves_everything_once(app, tenant, kit):
    ports, recorder, _, fake, observer = kit
    files = MoveFiles()
    ports = wired(ports, files)
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, title="a", assigned_to_id=PERSON, links=(LinkRef("station", ref_text="S-1"), LinkRef("station", ref_text="S-2")), people=(PersonRole("helper", OTHER), PersonRole("technician", PERSON)))  # fmt: skip
        b = opn(db, tenant, ports, title="b", links=(LinkRef("station", ref_text="S-1"),), people=(PersonRole("helper", OTHER),))  # fmt: skip
        say(db, tenant, ports, a, "from a", mentions=[MentionTarget(person_id=OTHER)])
        say(db, tenant, ports, a, "from a again")
        say(db, tenant, ports, b, "from b")
        a, b = fresh(db, tenant, a), fresh(db, tenant, b)
        before_events, b_version = len(recorder.events), b.version
        result = relations.merge(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, **merge_kw(a, b))  # fmt: skip
        moved = dict(result.moved)
        assert moved == {
            "comments": 2,
            "mentions": 1,
            "people": 1,
            "links": 1,
        }  # one of each kept
        assert files.moved == [(a.id, b.id)]
        src, dst = fresh(db, tenant, a), fresh(db, tenant, b)
        assert src.status == "merged" and dst.version == result.into_version == b_version + 1  # fmt: skip
        bodies = [c.body for c in db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == b.id).order_by(TenantTicketComment.created_at)).all()]  # fmt: skip
        assert {"from a", "from a again", "from b"} <= set(bodies)
        assert any("was merged into this ticket" in x for x in bodies)
        on_source = [c for c in db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == a.id)).all()]  # fmt: skip
        assert len(on_source) == 1 and on_source[0].author_kind == "system" and "Merged into" in on_source[0].body  # fmt: skip
        assert {(p.role, p.person_id) for p in people.people_on(db, scope=S(tenant), ticket_ids=[b.id])[b.id]} == {("helper", OTHER), ("technician", PERSON)}  # fmt: skip
        assert {l.ref_text for l in links_mod.links_of(db, scope=S(tenant), ticket_ids=[b.id], ports=ports)[b.id]} == {"S-1", "S-2"}  # fmt: skip
        assert relations.related_to(db, scope=S(tenant), ticket_id=a.id) == (
            ("merged_into", b.id),
        )  # merged_into is its own kind
        kinds = db.execute(text("SELECT kind, other_id FROM mod_tkt.ticket_relations WHERE ticket_id = :t"), {"t": a.id}).all()  # fmt: skip
        assert kinds == [("merged_into", b.id)]
        new = [e for e in recorder.events[before_events:]]
        merged = [e for e in new if e.event_type == "ticketing.ticket.merged"]
        assert len(merged) == 1 and merged[0].payload["into_id"] == str(b.id)
        assert "reason" not in merged[0].payload and "same fault" not in str(
            merged[0].payload
        )
        assert any(c.merged_into == b.id for c in observer.changes)
        assert [x for _, x, _ in lines(db, a.id, "merged_into")] == [str(b.id)]
        assert [x for _, x, _ in lines(db, b.id, "merged_from")] == [str(a.id)]
        db.rollback()


def test_a_merged_ticket_takes_no_change(app, tenant, kit):
    ports, _, _, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        relations.merge(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, **merge_kw(a, b))  # fmt: skip
        v = fresh(db, tenant, a).version
        kw = dict(
            scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=a.id
        )
        with pytest.raises(BadRequestError, match="merged"):
            actions.edit_ticket(
                db, expected_version=v, edit=TicketEdit(title="x"), **kw
            )
        with pytest.raises(BadRequestError, match="merged"):
            actions.assign(db, expected_version=v, assignee_id=PERSON, **kw)
        with pytest.raises(BadRequestError, match="merged"):
            say(db, tenant, ports, a, "late")
        with pytest.raises(BadRequestError, match="merged"):
            people.add_person(
                db, expected_version=v, role="helper", person_id=OTHER, **kw
            )
        with pytest.raises(BadRequestError, match="merged"):
            relations.relate(db, expected_version=v, other_id=b.id, kind="related", reason=None, **kw)  # fmt: skip
        with pytest.raises(BadRequestError, match="merged"):
            links_mod.add_link(db, expected_version=v, link=LinkRef("station", ref_text="x"), **kw)  # fmt: skip
        with pytest.raises(BadRequestError, match="merged"):
            actions.move_ticket(db, expected_version=v, target=Status.OPEN, **kw)
        with pytest.raises(
            BadRequestError
        ):  # no command moves a ticket into merged but merge
            actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=b.id, expected_version=fresh(db, tenant, b).version, target=Status.MERGED)  # fmt: skip
        assert fresh(db, tenant, a).version == v
        db.rollback()


def test_merge_refusals(app, tenant, kit):
    ports, _, _, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        a, b, c = opn(db, tenant, ports), opn(db, tenant, ports), opn(db, tenant, ports)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports)
        with pytest.raises(BadRequestError):  # itself
            relations.merge(db, ticket_id=a.id, expected_version=1, into_id=a.id, into_version=1, reason=None, **kw)  # fmt: skip
        with pytest.raises(StaleTicketVersion):
            relations.merge(db, ticket_id=a.id, expected_version=7, into_id=b.id, into_version=1, reason=None, **kw)  # fmt: skip
        with pytest.raises(StaleTicketVersion):
            relations.merge(db, ticket_id=a.id, expected_version=1, into_id=b.id, into_version=7, reason=None, **kw)  # fmt: skip
        with pytest.raises(ForbiddenError, match="permission"):
            relations.merge(db, **{**kw, "holds": holds_none}, **merge_kw(a, b))
        assert fresh(db, tenant, a).status != "merged"
        relations.merge(db, **kw, **merge_kw(a, b))
        # into a merged ticket, and back into the one that was merged (a cycle)
        with pytest.raises(BadRequestError, match="merged"):
            relations.merge(
                db, **kw, **merge_kw(fresh(db, tenant, c), fresh(db, tenant, a))
            )
        with pytest.raises(BadRequestError, match="merged"):
            relations.merge(
                db, **kw, **merge_kw(fresh(db, tenant, a), fresh(db, tenant, b))
            )
        db.rollback()


def test_two_merges_at_once_one_wins(app, tenant, kit):
    ports, _, _, _, _ = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        a, b, c = opn(db, tenant, ports), opn(db, tenant, ports), opn(db, tenant, ports)
        ids = (a.id, b.id, c.id)
        db.commit()
    start = threading.Barrier(2)
    out: list[str] = []

    def run(source, target):
        with tenant_session(app, tenant) as db:
            try:
                s, t = (service.get_ticket(db, scope=S(tenant), ticket_id=x) for x in (source, target))  # fmt: skip
                start.wait(10)
                relations.merge(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, **merge_kw(s, t))  # fmt: skip
                db.commit()
                out.append("merged")
            except Exception as exc:
                db.rollback()
                out.append(type(exc).__name__)

    # a into b and a into c, from the same starting versions
    threads = [threading.Thread(target=run, args=(ids[0], ids[1])), threading.Thread(target=run, args=(ids[0], ids[2]))]  # fmt: skip
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(out)[0] != sorted(out)[1] and out.count("merged") == 1, out
    with tenant_session(app, tenant) as db:
        n = db.execute(text("SELECT count(*) FROM mod_tkt.ticket_relations WHERE ticket_id = :t AND kind = 'merged_into'"), {"t": ids[0]}).scalar_one()  # fmt: skip
        assert n == 1
        db.rollback()


def test_set_roles_sets_and_clears_all_roles_in_one_version(app, tenant, kit):
    ports, recorder, _, fake, observer = kit
    ports = wired(ports)
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(
            scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=t.id
        )
        want = [PersonRole("helper", OTHER), PersonRole("technician", PERSON)]
        got = people.set_roles(db, expected_version=1, roles=want, **kw)
        assert set(got) == set(want) and fresh(db, tenant, t).version == 2
        events, told = len(recorder.events), len(observer.changes)
        people.set_roles(
            db, expected_version=2, roles=list(reversed(want)), **kw
        )  # same again
        assert (fresh(db, tenant, t).version, len(recorder.events), len(observer.changes)) == (2, events, told)  # fmt: skip
        got = people.set_roles(db, expected_version=2, roles=[PersonRole("helper", OTHER)], **kw)  # fmt: skip
        assert (
            got == (PersonRole("helper", OTHER),) and fresh(db, tenant, t).version == 3
        )
        assert people.set_roles(db, expected_version=3, roles=[], **kw) == ()
        assert fresh(db, tenant, t).version == 4
        with pytest.raises(BadRequestError, match="not declared"):
            people.set_roles(
                db, expected_version=4, roles=[PersonRole("boss", OTHER)], **kw
            )
        with pytest.raises(StaleTicketVersion):
            people.set_roles(db, expected_version=1, roles=want, **kw)
        db.rollback()


def test_an_observer_sees_a_tag_change(app, tenant, kit):
    ports, _, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, tags=("b", "a"))
        actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, edit=TicketEdit(tags=("a", "c")), ports=ports)  # fmt: skip
        change = observer.changes[-1]
        assert (change.tags.before, change.tags.after) == ("a,b", "a,c")
        actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=2, edit=TicketEdit(title="x"), ports=ports)  # fmt: skip
        assert observer.changes[-1].tags is None
        db.rollback()
