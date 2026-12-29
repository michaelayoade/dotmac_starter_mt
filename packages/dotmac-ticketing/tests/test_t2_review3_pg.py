# ruff: noqa: E501, F811, C408
"""Findings of the re-check of c6ea199b1, each as a test."""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError, NotFoundError
from dotmac_ticketing import actions, bulk, conversation, people
from dotmac_ticketing.contracts import (
    BulkChange,
    CreateTicket,
    FileRef,
    MergeRefused,
    PersonRole,
    TicketActor,
)
from dotmac_ticketing.lifecycle import Priority, Status, TransitionError
from sqlalchemy import select
from test_core_ports_pg import (  # noqa: F401
    OTHER,
    PERSON,
    STAFF,
    TEAM,
    _no_reason_needed,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from test_t2_review2_pg import (
    Files,
    S,
    do_merge,
    fresh,
    opn,
    race,
    say,
    wired,
)
from ticketing_support import tenant_session

RULE = TicketActor("rule", ref="r1")
SYSTEM = TicketActor("system", ref="timer")


def _comment_id(db, tenant, t):
    from dotmac_ticketing.models import TenantTicketComment

    return db.scalars(select(TenantTicketComment.id).where(TenantTicketComment.ticket_id == t.id)).first()  # fmt: skip


@pytest.mark.parametrize("which", ["edit", "delete"])
def test_a_comment_change_during_a_merge_waits_and_is_refused_as_merged(
    app, tenant, kit, which
):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        say(db, tenant, ports, a, "words")
        cid = _comment_id(db, tenant, a)
        va = fresh(db, tenant, a).version
        db.commit()
    kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=a.id, comment_id=cid)  # fmt: skip

    def late(db):
        if which == "edit":
            conversation.edit_comment(db, expected_version=va, body="new", mentions=(), key=uuid.uuid4().hex, **kw)  # fmt: skip
        else:
            conversation.delete_comment(db, expected_version=va, **kw)

    out = race(
        app, tenant,
        lambda db: do_merge(db, tenant, ports, fresh(db, tenant, a), fresh(db, tenant, b)),
        late,
    )  # fmt: skip
    assert out == ["BadRequestError"], out


def test_attaching_a_file_during_a_merge_leaves_none_behind(app, tenant, kit):
    files = Files()
    files.attached = []
    ports = wired(kit[0], files)
    with tenant_session(app, tenant) as db:
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        db.commit()
    from dotmac_ticketing.contracts import FileRef

    out = race(
        app, tenant,
        lambda db: do_merge(db, tenant, ports, fresh(db, tenant, a), fresh(db, tenant, b)),
        lambda db: conversation.attach_files(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=a.id, expected_version=1, comment_id=None, refs=(FileRef(uuid.uuid4()),), key=uuid.uuid4().hex, ports=ports),  # fmt: skip
    )  # fmt: skip
    assert out == ["BadRequestError"], out


def test_bulk_works_in_id_order_and_answers_in_the_order_asked(app, tenant, kit):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        ts = [opn(db, tenant, ports) for _ in range(4)]
        asked = [t.id for t in reversed(sorted(ts, key=lambda t: str(t.id)))]
        change = BulkChange(priority=Priority.URGENT)
        key = bulk.preview_bulk(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=asked, change=change).preview_key  # fmt: skip
        seen = []
        real = bulk._apply_one
        bulk._apply_one = lambda *a, **k: (seen.append(k["ticket_id"]), real(*a, **k))[
            1
        ]  # type: ignore[assignment]

        def each(work):
            work()

        try:
            result = bulk.apply_bulk(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=asked, change=change, preview_key=key, each=each, ports=ports)  # fmt: skip
        finally:
            bulk._apply_one = real  # type: ignore[assignment]
        assert [r.ticket_id for r in result.rows] == asked
        assert all(r.done for r in result.rows)
        assert seen == sorted(seen, key=str)
        db.rollback()


def test_a_person_picking_the_team_a_rule_set_makes_it_chosen(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports)
        kw = dict(scope=S(tenant), holds=holds_all, ports=ports, ticket_id=t.id, assignee_id=None)  # fmt: skip
        t = actions.assign(db, actor=RULE, expected_version=1, team_id=TEAM, **kw)
        assert t.team_source == "rule"
        t = actions.assign(db, actor=STAFF, expected_version=t.version, team_id=TEAM, **kw)  # fmt: skip
        assert (t.team_source, t.version) == ("chosen", 3)
        db.rollback()


@pytest.mark.parametrize("who", [RULE, SYSTEM])
def test_what_a_rule_or_system_gives_at_opening_is_the_rules(app, tenant, kit, who):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        t = actions.open_ticket(db, scope=S(tenant), actor=who, holds=holds_all, command=CreateTicket(title="t", assigned_team_id=TEAM, people=(PersonRole("helper", OTHER),), **({"assigned_to_id": OTHER, "assignment_source": "rule"} if who is RULE else {})), key=uuid.uuid4().hex, ports=ports).ticket  # fmt: skip
        assert t.team_source == "rule"
        (row,) = people.people_on(db, scope=S(tenant), ticket_ids=[t.id])[t.id]
        assert row.source == "rule"
        db.rollback()


def test_merge_checks_the_source_may_become_merged_before_moving(app, tenant, kit):
    from dotmac_ticketing.models import TenantTicketComment

    files = Files()
    ports = wired(kit[0], files)
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=a.id, expected_version=1, target=Status.CANCELLED, reason=None, ports=ports)  # fmt: skip
        say(db, tenant, ports, a, "stays here")
        with pytest.raises(TransitionError, match="(?i)cancel|merge|transition|allowed"):
            do_merge(db, tenant, ports, a, b)
        assert not files.moves
        where = db.scalars(select(TenantTicketComment.ticket_id).where(TenantTicketComment.body == "stays here")).all()  # fmt: skip
        assert where == [a.id]  # the comment did not move
        db.rollback()


def test_same_customer_id_is_the_same_requester_whatever_the_address(app, tenant, kit):
    ports = wired(kit[0])
    one = uuid.uuid4()
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=one, requester_kind="customer")
        b = opn(db, tenant, ports, requested_by_id=one, requester_kind="customer", requester_email="a@example.org")  # fmt: skip
        do_merge(db, tenant, ports, a, b)  # no acceptance needed
        c = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer")  # fmt: skip
        d = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer")  # fmt: skip
        with pytest.raises(BadRequestError, match="different requesters"):
            do_merge(db, tenant, ports, c, d)
        db.rollback()


def test_two_empty_addresses_are_the_same_requester_only_when_neither_has_an_id(
    app, tenant, kit
):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer")  # fmt: skip
        b = opn(db, tenant, ports)
        with pytest.raises(BadRequestError, match="different requesters"):
            do_merge(db, tenant, ports, a, b)
        c, d = opn(db, tenant, ports), opn(db, tenant, ports)
        do_merge(db, tenant, ports, c, d)  # nobody on either: same
        db.rollback()


def test_the_timer_run_skips_a_ticket_another_save_holds_and_the_next_run_takes_it(
    app, tenant, kit
):
    import threading
    import time

    from dotmac_ticketing import confirmation
    from test_confirmation_pg import LATE, _ask, _resolved, _setup, _ticket

    ports = kit[0]
    scope = S(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope, auto_confirm=True)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        db.commit()
    held, release, first = threading.Event(), threading.Event(), []

    def holder():
        with tenant_session(app, tenant) as db:
            from dotmac_ticketing import service

            service.get_ticket(db, scope=scope, ticket_id=t.id, lock=True)
            held.set()
            release.wait(20)
            db.commit()

    th = threading.Thread(target=holder)
    th.start()
    held.wait(10)
    started = time.time()
    with tenant_session(app, tenant) as db:
        first.append(confirmation.settle_due(db, scope=scope, now=LATE, ports=ports))
        db.commit()
    waited = time.time() - started
    release.set()
    th.join(20)
    assert (first[0].settled, first[0].failed, first[0].skipped) == (0, 0, 1)
    assert waited < 5
    with tenant_session(app, tenant) as db:
        assert _ticket(db, scope, t.id).status == "resolved"  # left asked
        assert confirmation.settle_due(db, scope=scope, now=LATE, ports=ports).settled == 1  # fmt: skip
        assert _ticket(db, scope, t.id).status == "closed"
        db.rollback()


class Store:
    """An application's file store: attach (re)points a file, move retargets."""

    def __init__(self):
        self.f = {}

    def attach(self, db, scope, kind, record, refs, visibility, actor, ticket_id):
        # The port's contract: a file id already stored is re-pointed only within
        # the same tenant and the same ticket; anything else is refused.
        for r in refs:
            held = self.f.get(r.file_id)
            if held is not None and (
                held[2] != ticket_id or held[3] != scope.tenant_id
            ):
                raise ForbiddenError("that file is not on this ticket")
        for r in refs:
            self.f[r.file_id] = [kind, record, ticket_id, scope.tenant_id]

    def remove(self, db, scope, records):
        gone = set(records)
        self.f = {f: v for f, v in self.f.items() if (v[0], v[1]) not in gone}

    def list(self, db, scope, kind, ids):
        out = {}
        for fid, (k, rec, _t, _n) in self.f.items():
            if k == kind and rec in ids:
                out[rec] = out.get(rec, ()) + (FileRef(fid),)
        return out

    def move(self, db, scope, from_ticket, to_ticket):
        for v in self.f.values():
            if v[2] == from_ticket:
                v[2] = to_ticket
                v[1] = to_ticket if v[1] == from_ticket else v[1]


def _seen(db, tenant, t, viewer, ports):
    got = conversation.files_of(db, scope=S(tenant), ticket_id=t.id, viewer=viewer, ports=ports)  # fmt: skip
    return {r.file_id for refs in got.values() for r in refs}


def _with_files(db, tenant, ports, t):
    """A file on the ticket, one on an internal comment and one on a public one."""
    internal = say(db, tenant, ports, t, "note", internal=True)
    public = say(db, tenant, ports, t, "public")
    ids = {"ticket": uuid.uuid4(), "internal": uuid.uuid4(), "public": uuid.uuid4()}
    for name, comment in (("ticket", None), ("internal", internal.comment.id), ("public", public.comment.id)):  # fmt: skip
        conversation.attach_files(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=fresh(db, tenant, t).version, comment_id=comment, refs=(FileRef(ids[name]),), key=uuid.uuid4().hex, ports=ports)  # fmt: skip
    return ids


@pytest.mark.parametrize(
    "src_hidden,tgt_hidden,same,ticket_file_seen,public_file_seen",
    [
        (True, False, True, False, True),  # internal source, public target
        (False, False, False, False, False),  # accepted merge, different requesters
        (False, False, True, True, True),  # everything public, same requester
        (False, True, True, False, True),  # public source into internal target
    ],
)
def test_files_never_become_more_visible_after_a_merge(app, tenant, kit, src_hidden, tgt_hidden, same, ticket_file_seen, public_file_seen):  # fmt: skip
    store = Store()
    ports = wired(kit[0], store)
    one, two = uuid.uuid4(), uuid.uuid4()
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=one, requester_kind="customer", description="d", description_internal=src_hidden)  # fmt: skip
        b = opn(db, tenant, ports, requested_by_id=one if same else two, requester_kind="customer", description="d", description_internal=tgt_hidden)  # fmt: skip
        ids = _with_files(db, tenant, ports, a)
        do_merge(db, tenant, ports, a, b, accept_different_requesters=True)
        seen = _seen(db, tenant, b, "requester", ports)
        assert (ids["ticket"] in seen) is ticket_file_seen
        assert (ids["public"] in seen) is public_file_seen
        assert ids["internal"] not in seen
        assert set(ids.values()) <= _seen(db, tenant, b, "staff", ports)
        db.rollback()


def test_files_stay_hidden_down_a_chain_of_merges(app, tenant, kit):
    store = Store()
    ports = wired(kit[0], store)
    with tenant_session(app, tenant) as db:
        a, b, c = (opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer") for _ in range(3))  # fmt: skip
        ids = _with_files(db, tenant, ports, a)
        other = _with_files(db, tenant, ports, b)
        do_merge(db, tenant, ports, a, b, accept_different_requesters=True)
        do_merge(db, tenant, ports, b, c, accept_different_requesters=True)
        assert _seen(db, tenant, c, "requester", ports) == set()
        assert (set(ids.values()) | set(other.values())) <= _seen(db, tenant, c, "staff", ports)  # fmt: skip
        db.rollback()


def test_a_stored_file_id_is_not_taken_over_from_another_ticket(app, tenant, kit):
    store = Store()
    ports = wired(kit[0], store)
    with tenant_session(app, tenant) as db:
        x, y = opn(db, tenant, ports), opn(db, tenant, ports)
        ids = _with_files(db, tenant, ports, x)
        before = {k: list(v) for k, v in store.f.items()}
        public = say(db, tenant, ports, y, "public")
        with pytest.raises(ForbiddenError):  # staff: X's internal-note file onto Y
            conversation.attach_files(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=y.id, expected_version=fresh(db, tenant, y).version, comment_id=public.comment.id, refs=(FileRef(ids["internal"]),), key=uuid.uuid4().hex, ports=ports)  # fmt: skip
        with pytest.raises(
            ForbiddenError
        ):  # a reply on another ticket naming an old id
            actions.reply(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=y.id, body="x", is_internal=False, key=uuid.uuid4().hex, proof=None, file_refs=(FileRef(ids["public"]),), ports=ports)  # fmt: skip
        assert store.f == before
        db.rollback()


@pytest.mark.parametrize("what", ["edit", "delete"])
def test_staff_cannot_change_the_merge_note_that_keeps_files_hidden(
    app, tenant, kit, what
):
    from dotmac_ticketing.models import TenantTicketComment

    store = Store()
    ports = wired(kit[0], store)
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer", description_internal=True)  # fmt: skip
        b = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer")  # fmt: skip
        ids = _with_files(db, tenant, ports, a)
        do_merge(db, tenant, ports, a, b, accept_different_requesters=True)
        note = db.scalars(select(TenantTicketComment).where(TenantTicketComment.ticket_id == b.id, TenantTicketComment.author_code == "merge")).one()  # fmt: skip
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=b.id, comment_id=note.id)  # fmt: skip
        v = fresh(db, tenant, b).version
        with pytest.raises(BadRequestError, match="merge note"):
            if what == "edit":
                conversation.edit_comment(db, expected_version=v, body="x", mentions=(), key=uuid.uuid4().hex, **kw)  # fmt: skip
            else:
                conversation.delete_comment(db, expected_version=v, **kw)
        assert set(ids.values()) <= _seen(db, tenant, b, "staff", ports)
        db.rollback()


def test_a_ticket_missing_under_the_timer_is_not_counted_as_skipped(app, tenant, kit):
    from dotmac_ticketing import confirmation
    from dotmac_ticketing.confirmation import _settle_one

    with tenant_session(app, tenant) as db:
        with pytest.raises(NotFoundError) as gone:
            _settle_one(db, scope=S(tenant), ticket_id=uuid.uuid4(), now=__import__("datetime").datetime.now(__import__("datetime").UTC), ports=kit[0], auto_confirm=True, skip_locked=True)  # fmt: skip
        assert not isinstance(gone.value, confirmation._InUse)
        db.rollback()


def test_merging_a_resolved_ticket_says_to_reopen_it(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a, b = opn(db, tenant, ports), opn(db, tenant, ports)
        actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=a.id, expected_version=1, target=Status.RESOLVED, reason=None, ports=ports)  # fmt: skip
        with pytest.raises(MergeRefused, match="reopen it first"):
            do_merge(db, tenant, ports, a, b)
        db.rollback()
