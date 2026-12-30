"""Replies: retry, editing with history, mentions, files and their visibility.

Fakes for the application's ports; nothing reads the kernel's identity tables.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError, NotFoundError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_ticketing import actions, conversation, service
from dotmac_ticketing.contracts import (
    NO_GUARD,
    CreateTicket,
    FileRef,
    MentionTarget,
    RequesterProof,
    StaleTicketVersion,
    TicketActor,
)
from dotmac_ticketing.models import TenantTicketComment, TicketMention
from dotmac_ticketing.ports import (
    AuditEntry,
    TicketEvent,
    TicketingPorts,
    clear_ticketing_ports,
    install_ticketing_ports,
)
from dotmac_ticketing.vocabulary import CORE_REASONS, register_reasons
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from ticketing_support import (
    add_tenant,
    alembic_config,
    scratch_database,
    tenant_session,
)

from alembic import command
from tests.record_app_key import record_app_key

HERE = Path(__file__).resolve().parent
CASES = {
    c["name"]: c
    for c in json.loads((HERE / "data/conversation_cases.json").read_text())["cases"]
}
LOCK = Path(
    os.getenv(
        "T3_LOCK_DIR", "/private/tmp/claude-501/s/006397042439/scratchpad/j1.lock"
    )
)

AUTHOR = uuid.uuid4()
STAFF = TicketActor.staff(AUTHOR)
PEOPLE = {n: uuid.uuid4() for n in ("A", "B", "C")}
TEAM = uuid.uuid4()
GONE = uuid.uuid4()
REQUESTER = TicketActor("customer", party_id=uuid.uuid4())


def holds_all(_: str) -> bool:
    return True


def holds_none(_: str) -> bool:
    return False


class People:
    def assignable(self, db, scope, query):
        return []

    def can_be_assigned(self, db, scope, check):
        return True

    def can_team_be_assigned(self, db, scope, check):
        return True

    def teams(self, db, scope, query):
        return []

    def team_members(self, db, scope, query):
        return []

    def names(self, db, scope, request):
        known = set(PEOPLE.values()) | {AUTHOR} if request.kind == "staff" else {TEAM}
        return {i: "n" for i in request.ids if i in known}


class Recorder:
    def __init__(self) -> None:
        self.audits: list[AuditEntry] = []
        self.events: list[TicketEvent] = []

    def audit(self, db, scope, entry):
        self.audits.append(entry)

    def emit(self, db, scope, event):
        self.events.append(event)


class Files:
    def __init__(self) -> None:
        self.store: dict[tuple[str, uuid.UUID], list[FileRef]] = {}
        self.attaches = 0
        self.seen: list[tuple[str, uuid.UUID, str]] = []

    def attach(
        self, db, scope, kind, record_id, file_refs, visibility, actor, ticket_id
    ):
        self.attaches += 1
        self.seen.append((kind, record_id, visibility))
        self.store.setdefault((kind, record_id), []).extend(file_refs)

    def list(self, db, scope, kind, ids):
        return {i: tuple(self.store[(kind, i)]) for i in ids if (kind, i) in self.store}

    def move(self, db, scope, from_ticket, to_ticket):
        pass

    def remove(self, db, scope, records):
        pass


@pytest.fixture(autouse=True)
def _reasons() -> Iterator[None]:
    register_reasons(CORE_REASONS)
    install_permissions(PermissionCatalogue([]))
    yield
    clear_ticketing_ports()


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    # The roles belong to the whole server, so migrations run under the lock.
    # The lock is taken HERE and nowhere else (a wrapper that also holds it
    # would wait on itself) and only around the migration, not the module run.
    for _ in range(600):
        try:
            LOCK.mkdir()
            (LOCK / "pid").write_text(str(os.getpid()))
            break
        except FileExistsError:
            if _stale(LOCK):
                _drop(LOCK, only_mine=False)  # its owner is gone
                continue
            time.sleep(1)
    else:
        pytest.fail("another agent holds the migration lock")
    try:
        with scratch_database("t3_test") as (_, admin_url, app_url):
            command.upgrade(alembic_config(admin_url), "heads")
            _drop(LOCK)
            recorder = create_engine(admin_url)
            record_app_key(recorder)
            recorder.dispose()
            yield admin_url, app_url
    finally:
        _drop(LOCK)


def _stale(lock: Path) -> bool:
    """A lock whose owner process is gone (or that names no owner for a while)."""
    try:
        pid = int((lock / "pid").read_text())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _drop(lock: Path, *, only_mine: bool = True) -> None:
    """Remove the lock directory. By default only a lock this process made (its
    pid is inside): a lock somebody else holds is never removed from here."""
    if only_mine:
        try:
            if int((lock / "pid").read_text()) != os.getpid():
                return
        except (OSError, ValueError):
            return
    for child in lock.glob("*"):
        child.unlink(missing_ok=True)
    try:
        lock.rmdir()
    except OSError:
        pass


@pytest.fixture(scope="module")
def admin(database) -> Iterator[Engine]:
    engine = create_engine(database[0])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app(database) -> Iterator[Engine]:
    engine = create_engine(database[1], pool_size=4)
    yield engine
    engine.dispose()


@pytest.fixture
def tenant(admin: Engine) -> uuid.UUID:
    return add_tenant(admin, "conv")


@pytest.fixture
def kit():
    recorder, files = Recorder(), Files()
    counter = iter(range(1, 10_000))
    ports = TicketingPorts(
        people=People(),
        recorder=recorder,
        guard=NO_GUARD,
        next_number=lambda *_: f"C-{next(counter)}-{uuid.uuid4().hex[:5]}",
        files=files,
    )
    install_ticketing_ports(ports)
    return ports, recorder, files


def _ticket(db, scope, ports, **fields):
    return actions.open_ticket(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}),
        key=uuid.uuid4().hex,
        ports=ports,
    ).ticket


def _reply(
    db,
    scope,
    ports,
    ticket,
    body="hello",
    *,
    internal=False,
    key=None,
    actor=STAFF,
    mentions=(),
    files=(),
    proof=None,
):
    return actions.reply(
        db,
        scope=scope,
        actor=actor,
        holds=holds_all,
        ticket_id=ticket.id,
        body=body,
        is_internal=internal,
        key=key or uuid.uuid4().hex,
        proof=proof,
        mentions=mentions,
        file_refs=files,
        ports=ports,
    )


def _edit(
    db,
    scope,
    ports,
    ticket,
    comment_id,
    body,
    mentions=(),
    key=None,
    holds=holds_all,
    actor=STAFF,
):
    db.refresh(ticket)
    return conversation.edit_comment(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket.id,
        expected_version=ticket.version,
        comment_id=comment_id,
        body=body,
        mentions=mentions,
        key=key or uuid.uuid4().hex,
        ports=ports,
    )


def _p(name):
    return MentionTarget(person_id=PEOPLE[name])


def _told(recorder, since=0):
    out: list[str] = []
    for e in recorder.events[since:]:
        if e.event_type == conversation.EVENT_MENTIONED:
            out += list(e.payload["mentions"])
    return sorted(out)


def _live(db, scope, comment_id):
    return sorted(
        str(m.person_id or m.team_id)
        for m in db.scalars(
            select(TicketMention).where(
                TicketMention.comment_id == comment_id,
                TicketMention.removed_at.is_(None),
            )
        )
    )


# ── retry ───────────────────────────────────────────────────────────────────


def test_repeated_comment_returns_the_first(app, tenant, kit):
    ports, recorder, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        first = _reply(db, scope, ports, t, "one", key="k-1", mentions=[_p("A")])
        events = len(recorder.events)
        again = _reply(db, scope, ports, t, "one", key="k-1", mentions=[_p("A")])
        assert again.replayed and again.comment.id == first.comment.id
        assert len(recorder.events) == events  # nothing told twice
        assert (
            len(
                service.list_comments(
                    db, scope=scope, ticket_id=t.id, include_internal=True
                )
            )
            == 1
        )
        assert _live(db, scope, first.comment.id) == [str(PEOPLE["A"])]
        db.rollback()


def test_same_key_other_text_is_refused(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "one", key="k-2")
        with pytest.raises(IdempotencyConflict):
            _reply(db, scope, ports, t, "two", key="k-2")
        _edit(db, scope, ports, t, c.comment.id, "edited", key="e-1")
        with pytest.raises(IdempotencyConflict):
            _edit(db, scope, ports, t, c.comment.id, "edited again", key="e-1")
        db.rollback()


def test_edit_retry_writes_one_history_line_and_one_event(app, tenant, kit):
    ports, recorder, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "one")
        _edit(db, scope, ports, t, c.comment.id, "two", [_p("A")], key="e-2")
        n = len(recorder.events)
        same = _edit(db, scope, ports, t, c.comment.id, "two", [_p("A")], key="e-2")
        assert same == c.comment.id and len(recorder.events) == n
        assert (
            len(conversation.comment_history(db, scope=scope, comment_id=c.comment.id))
            == 1
        )
        db.rollback()


def test_a_comment_without_visibility_is_internal(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        db.execute(
            text(
                "INSERT INTO mod_tkt.ticket_comments "
                "(id, tenant_id, ticket_id, body, author_kind) "
                "VALUES (:i, :t, :k, 'x', 'staff')"
            ),
            {"i": uuid.uuid4(), "t": tenant, "k": t.id},
        )
        row = db.scalar(
            select(TenantTicketComment).where(TenantTicketComment.ticket_id == t.id)
        )
        assert row.is_internal is True
        db.rollback()


def test_the_first_response_signal_comes_with_the_reply(app, tenant, kit):
    ports, *_ = kit
    seen = []

    class Obs:
        def changed(self, db, scope, change):
            seen.append(change)

    ports = TicketingPorts(
        people=ports.people,
        recorder=ports.recorder,
        guard=NO_GUARD,
        next_number=ports.next_number,
        files=ports.files,
        observers=(Obs(),),
    )
    install_ticketing_ports(ports)
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        _reply(db, scope, ports, t, "hi", internal=False, mentions=[_p("A")])
        replies = [c.reply for c in seen if c.reply is not None]
        assert len(replies) == 1 and replies[0].is_internal is False
        db.rollback()


# ── mentions ────────────────────────────────────────────────────────────────


def test_edit_tells_only_new_mentions(app, tenant, kit):
    ports, recorder, _ = kit
    scope = TenantScope(tenant)
    case = CASES["edit_notifies_only_new_mentions"]
    ids = {str(PEOPLE[n]): n for n in PEOPLE}
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "start")
        for step in case["steps"]:
            before = len(recorder.events)
            _edit(
                db,
                scope,
                ports,
                t,
                c.comment.id,
                step["edit"],
                [_p(n) for n in step["mentions"]],
            )
            told = [ids[x.split(":", 1)[1]] for x in _told(recorder, before)]
            assert sorted(told) == step["expect_told"], step["edit"]
        assert (
            sorted(ids[x] for x in _live(db, scope, c.comment.id))
            == case["expect_live_at_end"]
        )
        db.rollback()


def test_a_team_can_be_mentioned_and_a_second_set_is_exact(app, tenant, kit):
    ports, _recorder, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(
            db, scope, ports, t, "x", mentions=[MentionTarget(team_id=TEAM), _p("A")]
        )
        assert _live(db, scope, c.comment.id) == sorted([str(TEAM), str(PEOPLE["A"])])
        conversation.set_mentions(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=db.refresh(t) or t.version,
            comment_id=c.comment.id,
            targets=[_p("A")],
            ports=ports,
        )
        assert _live(db, scope, c.comment.id) == [str(PEOPLE["A"])]
        db.rollback()


def test_unavailable_mention_target_is_refused_and_nothing_is_stored(app, tenant, kit):
    ports, recorder, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "x")
        before = len(recorder.events)
        with pytest.raises(BadRequestError):
            _edit(
                db,
                scope,
                ports,
                t,
                c.comment.id,
                "y",
                [_p("A"), MentionTarget(person_id=GONE)],
            )
        db.rollback()
    with tenant_session(app, tenant) as db:
        assert db.scalar(select(TicketMention.id).limit(1)) is None
    assert len(recorder.events) == before


def test_customer_comment_takes_no_mentions(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        proof = RequesterProof(t.id, REQUESTER)
        with pytest.raises(BadRequestError):
            _reply(
                db,
                scope,
                ports,
                t,
                "please look",
                actor=REQUESTER,
                proof=proof,
                mentions=[_p("A")],
            )
        db.rollback()


def test_a_requester_cannot_edit_remove_or_attach(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "x")
        with pytest.raises(ForbiddenError):
            _edit(db, scope, ports, t, c.comment.id, "y", actor=REQUESTER)
        with pytest.raises(ForbiddenError):
            conversation.delete_comment(
                db,
                scope=scope,
                actor=REQUESTER,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=t.version,
                comment_id=c.comment.id,
                ports=ports,
            )
        with pytest.raises(ForbiddenError):
            _edit(db, scope, ports, t, c.comment.id, "y", holds=holds_none)
        db.rollback()


def test_a_stale_ticket_version_is_refused(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "x")
        with pytest.raises(StaleTicketVersion):
            conversation.edit_comment(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=t.version + 5,
                comment_id=c.comment.id,
                body="y",
                mentions=[],
                key="stale-1",
                ports=ports,
            )
        db.rollback()


# ── history, removal ────────────────────────────────────────────────────────


def test_old_text_is_in_history(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "first words")
        _edit(db, scope, ports, t, c.comment.id, "second words")
        _edit(db, scope, ports, t, c.comment.id, "third words")
        history = conversation.comment_history(db, scope=scope, comment_id=c.comment.id)
        assert [(h.old_text, h.new_text) for h in history] == [
            ("first words", "second words"),
            ("second words", "third words"),
        ]
        row = db.get(TenantTicketComment, c.comment.id)
        assert (
            row.body == "third words" and row.edited_at and row.edited_by_id == AUTHOR
        )
        db.rollback()


def test_removing_keeps_the_text_ends_mentions_and_is_safe_to_repeat(app, tenant, kit):
    ports, recorder, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "to go", mentions=[_p("B")])
        for _ in range(2):
            db.refresh(t)
            conversation.delete_comment(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=t.version,
                comment_id=c.comment.id,
                ports=ports,
            )
        assert _live(db, scope, c.comment.id) == []
        h = conversation.comment_history(db, scope=scope, comment_id=c.comment.id)
        assert [(x.old_text, x.new_text, x.origin) for x in h] == [
            ("to go", None, "delete_comment")
        ]
        assert sum(a.action == conversation.AUDIT_DELETE for a in recorder.audits) == 1
        with pytest.raises(NotFoundError):  # an edit of a removed comment finds nothing
            _edit(db, scope, ports, t, c.comment.id, "back")
        db.rollback()


def test_a_merged_ticket_takes_no_change(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "x")
        t.status = "merged"
        db.flush()
        with pytest.raises(BadRequestError):
            _edit(db, scope, ports, t, c.comment.id, "y")
        db.rollback()


# ── files ───────────────────────────────────────────────────────────────────


def _ref():
    return FileRef(uuid.uuid4())


def test_a_file_follows_its_comments_visibility(app, tenant, kit):
    ports, _, _files = kit
    scope = TenantScope(tenant)
    case = CASES["customer_files_exclude_internal"]
    refs = {}
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports, description="d")
        for spec in case["comments"]:
            ref = _ref()
            refs[spec["file"]] = ref.file_id
            _reply(db, scope, ports, t, "c", internal=spec["is_internal"], files=[ref])
        own = _ref()
        refs[case["ticket_file"]] = own.file_id
        db.refresh(t)
        conversation.attach_files(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=None,
            refs=[own],
            key="att-t",
            ports=ports,
        )
        t.description_internal = case["description_internal"]
        db.flush()

        def seen(viewer):
            got = conversation.files_of(
                db, scope=scope, ticket_id=t.id, viewer=viewer, ports=ports
            )
            return {r.file_id for rs in got.values() for r in rs}

        assert seen("requester") == {refs[n] for n in case["expect_requester_sees"]}
        assert seen("staff") == {refs[n] for n in case["expect_staff_sees"]}
        assert not conversation.file_visible_to_requester(
            db, scope=scope, ticket_id=t.id, file_id=refs["note.png"], ports=ports
        )
        # A public description shows its own file to the requester.
        t.description_internal = False
        db.flush()
        assert refs["desc.png"] in seen("requester")
        db.rollback()


def test_a_removed_comment_shows_no_file_to_anyone(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        ref = _ref()
        c = _reply(db, scope, ports, t, "x", files=[ref])
        db.refresh(t)
        conversation.delete_comment(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=c.comment.id,
            ports=ports,
        )
        for viewer in ("staff", "requester"):
            assert (
                conversation.files_of(
                    db, scope=scope, ticket_id=t.id, viewer=viewer, ports=ports
                )
                == {}
            )
        db.rollback()


def test_attach_retry_attaches_once_and_other_files_are_refused(app, tenant, kit):
    ports, _, files = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "x")
        ref = _ref()

        def attach(refs, key="att-1"):
            db.refresh(t)
            conversation.attach_files(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=t.version,
                comment_id=c.comment.id,
                refs=refs,
                key=key,
                ports=ports,
            )

        attach([ref])
        n = files.attaches
        attach([ref])
        assert files.attaches == n
        with pytest.raises(IdempotencyConflict):
            attach([_ref()])
        with pytest.raises(BadRequestError):
            attach([], key="att-2")
        db.rollback()


def test_attaching_without_a_files_port_says_so(app, tenant, kit):
    ports, *_ = kit
    bare = TicketingPorts(
        people=ports.people,
        recorder=ports.recorder,
        guard=NO_GUARD,
        next_number=ports.next_number,
    )
    install_ticketing_ports(bare)
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, bare)
        with pytest.raises(BadRequestError):
            conversation.attach_files(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=t.version,
                comment_id=None,
                refs=[_ref()],
                key="np-1",
                ports=bare,
            )
        db.rollback()


# ── tenancy ─────────────────────────────────────────────────────────────────


def test_another_tenant_sees_no_mentions(app, admin, tenant, kit):
    ports, *_ = kit
    other = add_tenant(admin, "conv-other")
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        _reply(db, scope, ports, t, "x", mentions=[_p("A")])
        db.commit()
    with tenant_session(app, other) as db:
        assert db.scalar(select(TicketMention.id).limit(1)) is None


# ── versions and two writers ────────────────────────────────────────────────


def test_edit_remove_and_a_real_mention_change_raise_the_ticket_version(
    app, tenant, kit
):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "one")
        db.refresh(t)
        v = t.version
        _edit(db, scope, ports, t, c.comment.id, "two")
        assert t.version == v + 1
        _edit(db, scope, ports, t, c.comment.id, "two")  # nothing changed
        assert t.version == v + 1
        _edit(db, scope, ports, t, c.comment.id, "two", [_p("A")])  # mentions only
        assert t.version == v + 2
        history = conversation.comment_history(db, scope=scope, comment_id=c.comment.id)
        assert len(history) == 1
        conversation.delete_comment(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=c.comment.id,
            ports=ports,
        )
        db.refresh(t)
        assert t.version == v + 3
        db.rollback()


def test_a_retry_after_success_is_answered_not_refused_as_stale(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "one")
        db.refresh(t)
        old = t.version

        def go():
            return conversation.edit_comment(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=old,
                comment_id=c.comment.id,
                body="two",
                mentions=[],
                key="same-key",
                ports=ports,
            )

        first = go()
        assert go() == first  # the ticket is at old + 1 now; the replay still answers
        with pytest.raises(StaleTicketVersion):
            conversation.edit_comment(
                db,
                scope=scope,
                actor=STAFF,
                holds=holds_all,
                ticket_id=t.id,
                expected_version=old,
                comment_id=c.comment.id,
                body="three",
                mentions=[],
                key="other-key",
                ports=ports,
            )
        db.rollback()


def test_two_writers_editing_from_the_same_version_one_wins(app, tenant, kit):
    import threading

    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        c = _reply(db, scope, ports, t, "start")
        db.commit()
        ticket_id, comment_id = t.id, c.comment.id
    with tenant_session(app, tenant) as db:
        version = service.get_ticket(db, scope=scope, ticket_id=ticket_id).version
    holding, outcome = threading.Event(), {}

    def second():
        holding.wait(10)
        with tenant_session(app, tenant) as db2:
            try:
                conversation.edit_comment(
                    db2,
                    scope=scope,
                    actor=STAFF,
                    holds=holds_all,
                    ticket_id=ticket_id,
                    expected_version=version,
                    comment_id=comment_id,
                    body="from B",
                    mentions=[],
                    key="b-key",
                    ports=ports,
                )
                db2.commit()
                outcome["b"] = "saved"
            except StaleTicketVersion:
                outcome["b"] = "stale"

    worker = threading.Thread(target=second)
    worker.start()
    with tenant_session(app, tenant) as db1:
        conversation.edit_comment(
            db1,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=ticket_id,
            expected_version=version,
            comment_id=comment_id,
            body="from A",
            mentions=[],
            key="a-key",
            ports=ports,
        )
        holding.set()  # B starts while A still holds the row
        import time

        time.sleep(1.0)
        db1.commit()
    worker.join(30)
    assert outcome == {"b": "stale"}
    with tenant_session(app, tenant) as db:
        row = db.get(TenantTicketComment, comment_id)
        assert row.body == "from A"
        assert [
            h.new_text
            for h in conversation.comment_history(
                db, scope=scope, comment_id=comment_id
            )
        ] == ["from A"]
        assert service.get_ticket(db, scope=scope, ticket_id=ticket_id).version == (
            version + 1
        )


def test_files_are_attached_with_the_visibility_of_what_they_hang_on(app, tenant, kit):
    ports, _, files = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports)
        public = _reply(db, scope, ports, t, "p", files=[_ref()])
        note = _reply(db, scope, ports, t, "n", internal=True, files=[_ref()])
        db.refresh(t)
        t.description_internal = False
        db.flush()
        conversation.attach_files(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=None,
            refs=[_ref()],
            key="v-1",
            ports=ports,
        )
        seen = {(k, r): v for k, r, v in files.seen}
        assert seen[("ticket_comment", public.comment.id)] == "requester"
        assert seen[("ticket_comment", note.comment.id)] == "internal"
        assert seen[("ticket", t.id)] == "requester"
        db.rollback()
