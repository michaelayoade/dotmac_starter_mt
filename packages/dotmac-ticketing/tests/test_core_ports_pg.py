"""The ports, the actor rules, the observers' hook and the history's protection.

The application here is a set of plain fakes, so nothing reads the kernel's
identity tables, audit table or outbox. Everything runs inside one caller-owned
transaction that the test commits or rolls back itself.
"""

# ruff: noqa: E501  (lines kept whole by `# fmt: skip`)
from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_ticketing import actions, service
from dotmac_ticketing.contracts import (
    NO_GUARD,
    AssignablePerson,
    AssignCheck,
    CreateTicket,
    MoveRefused,
    MoveVerdict,
    RequesterProof,
    StaleTicketVersion,
    TicketActor,
    TicketChange,
    TicketEdit,
    TicketNotAssignable,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.ports import (
    AssignableTeam,
    AuditEntry,
    TicketEvent,
    TicketingPorts,
    clear_ticketing_ports,
    install_ticketing_ports,
)
from dotmac_ticketing.vocabulary import CORE_REASONS, register_reasons
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from ticketing_support import (
    add_tenant,
    alembic_config,
    scratch_database,
    tenant_session,
)

from alembic import command

PERSON = uuid.uuid4()
OTHER = uuid.uuid4()
TEAM = uuid.uuid4()
STAFF = TicketActor.staff(PERSON)
RULE = TicketActor("rule", ref="north-first")
CUSTOMER = TicketActor("customer", party_id=uuid.uuid4())
EMAIL_ONLY = TicketActor("customer", email="someone@example.test")


class FakePeople:
    def __init__(self) -> None:
        self.ok = {PERSON, OTHER}
        self.checks: list[AssignCheck] = []
        self.team_checks: list[AssignCheck] = []
        self.name_requests: list = []

    def assignable(self, db, scope, query):
        return [AssignablePerson(p, f"P-{p.hex[:4]}", None) for p in sorted(self.ok)]

    def can_be_assigned(self, db, scope, check):
        self.checks.append(check)
        return check.person_id in self.ok

    def can_team_be_assigned(self, db, scope, check):
        self.team_checks.append(check)
        return check.team_id == TEAM

    def teams(self, db, scope, query):
        return [AssignableTeam(TEAM, "Team")]

    def team_members(self, db, scope, query):
        return []

    def names(self, db, scope, request):
        self.name_requests.append(request)
        return {p: f"{request.kind[:1].upper()}-{p.hex[:4]}" for p in request.ids}


class Recorder:
    def __init__(self) -> None:
        self.audits: list[AuditEntry] = []
        self.events: list[TicketEvent] = []
        self.fail_on_emit = False

    def audit(self, db, scope, entry):
        self.audits.append(entry)

    def emit(self, db, scope, event):
        if self.fail_on_emit:
            raise RuntimeError("the application's bus is down")
        self.events.append(event)


class Guard:
    def __init__(self) -> None:
        self.verdict = MoveVerdict(True)
        self.asked: list = []

    def may_move(self, db, scope, request):
        self.asked.append(request)
        return self.verdict


class Observer:
    def __init__(self) -> None:
        self.changes: list[TicketChange] = []

    def changed(self, db, scope, change):
        self.changes.append(change)


def scoped(db, tenant: uuid.UUID) -> None:
    """A new transaction needs the tenant again (the setting is per transaction)."""
    db.execute(
        text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tenant)}
    )


def holds_all(_: str) -> bool:
    return True


def holds_none(_: str) -> bool:
    return False


@pytest.fixture(autouse=True)
def _reasons() -> Iterator[None]:
    register_reasons(CORE_REASONS)
    install_permissions(PermissionCatalogue([]))
    yield


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with scratch_database("tkports") as (_, admin_url, app_url):
        command.upgrade(alembic_config(admin_url), "heads")
        yield admin_url, app_url


@pytest.fixture(scope="module")
def admin(database) -> Iterator[Engine]:
    engine = create_engine(database[0])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app(database) -> Iterator[Engine]:
    engine = create_engine(database[1], pool_size=8)
    yield engine
    engine.dispose()


@pytest.fixture
def tenant(admin: Engine) -> uuid.UUID:
    return add_tenant(admin, "ports")


@pytest.fixture
def kit() -> tuple[TicketingPorts, Recorder, Guard, FakePeople, Observer]:
    people, recorder, guard, observer = FakePeople(), Recorder(), Guard(), Observer()
    counter = iter(range(1, 10_000))
    ports = TicketingPorts(
        people=people,
        recorder=recorder,
        guard=guard,
        observers=(observer,),
        next_number=lambda db, scope, key: f"P-{uuid.uuid4().hex[:6]}-{next(counter)}",
    )
    return ports, recorder, guard, people, observer


def _count(admin: Engine, tenant: uuid.UUID, table: str) -> int:
    with admin.connect() as c:
        return int(
            c.execute(
                text(f"SELECT count(*) FROM mod_tkt.{table} WHERE tenant_id = :t"),  # noqa: S608
                {"t": tenant},
            ).scalar_one()
        )


def _no_reason_needed(db, scope) -> None:
    """These tests move a ticket to pending with no reason, so they ask for the
    tenant setting that says none is needed."""
    from dotmac_ticketing import settings as tenant_settings
    from dotmac_ticketing.contracts import TicketSettings

    tenant_settings.save_settings(
        db, scope=scope, actor=STAFF, holds=holds_all,
        settings=TicketSettings(waiting_reason_required=False, cancel_reason_required=False),
        expected_version=1,
    )  # fmt: skip


def _open(db, scope, ports, actor=STAFF, holds=holds_all, **fields):
    return actions.open_ticket(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        command=CreateTicket(**{"title": "t", **fields}),
        key=uuid.uuid4().hex,
        ports=ports,
    ).ticket


# ── the ports ───────────────────────────────────────────────────────────────


def test_ports_are_typed_and_a_bad_or_missing_one_is_refused() -> None:
    kwargs = {
        "people": FakePeople(),
        "recorder": Recorder(),
        "next_number": lambda *_: "x",
    }
    with pytest.raises(TypeError):  # no guard stated: there is no default
        TicketingPorts(**kwargs)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        TicketingPorts(**kwargs, guard=object())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TicketingPorts(**{**kwargs, "people": object()}, guard=NO_GUARD)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TicketingPorts(**kwargs, guard=NO_GUARD, observers=(object(),))  # type: ignore[arg-type]
    assert TicketingPorts(**kwargs, guard=NO_GUARD).guard is NO_GUARD
    with pytest.raises(TypeError):
        MoveVerdict()  # type: ignore[call-arg]  # no default "allowed"
    import dotmac_ticketing

    assert not hasattr(dotmac_ticketing, "TimerPort")
    assert "service" not in dotmac_ticketing.__all__
    assert not [
        n
        for n in dir(dotmac_ticketing.service)
        if n
        in {
            "create_ticket",
            "update_ticket",
            "transition_ticket",
            "assign_ticket",
            "take_ticket",
            "add_comment",
        }
    ]


def test_a_command_saves_nothing_until_the_caller_commits(app, admin, tenant, kit):
    ports, recorder, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        ticket = _open(db, scope, ports, title="Link down", assigned_to_id=OTHER)
        assert ticket.version == 1
        assert _count(admin, tenant, "tickets") == 0
        db.commit()
    assert _count(admin, tenant, "tickets") == 1
    assert [a.action for a in recorder.audits] == ["ticketing.ticket.create"]
    assert recorder.audits[0].actor == STAFF
    assert [e.event_type for e in recorder.events] == ["ticketing.ticket.created"]
    assert "Link down" not in repr(recorder.audits) + repr(recorder.events)


def test_a_failing_recorder_leaves_nothing_half_saved(app, admin, tenant, kit):
    ports, recorder, *_ = kit
    recorder.fail_on_emit = True
    scope = TenantScope(tenant)
    key = uuid.uuid4().hex
    with tenant_session(app, tenant) as db:
        with pytest.raises(RuntimeError):
            actions.open_ticket(
                db, scope=scope, actor=STAFF, holds=holds_all,
                command=CreateTicket(title="x"), key=key, ports=ports,
            )  # fmt: skip
        db.rollback()
    assert _count(admin, tenant, "tickets") == 0
    assert _count(admin, tenant, "ticket_changes") == 0
    with admin.connect() as c:
        left = c.execute(
            text(
                "SELECT count(*) FROM public.idempotency_records WHERE tenant_id = :t AND key = :k"
            ),
            {"t": tenant, "k": key},
        ).scalar_one()
    assert left == 0
    recorder.fail_on_emit = False
    with tenant_session(app, tenant) as db:
        actions.open_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all,
            command=CreateTicket(title="x"), key=key, ports=ports,
        )  # fmt: skip
        db.commit()
    assert _count(admin, tenant, "tickets") == 1


def test_on_created_runs_in_the_same_save_and_only_once(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    seen: list[uuid.UUID] = []
    key = uuid.uuid4().hex
    for _ in range(2):
        with tenant_session(app, tenant) as db:
            actions.open_ticket(
                db, scope=scope, actor=STAFF, holds=holds_all,
                command=CreateTicket(title="same"), key=key,
                on_created=lambda t: seen.append(t.id), ports=ports,
            )  # fmt: skip
            db.commit()
    assert len(seen) == 1
    assert _count(admin, tenant, "tickets") == 1


def test_the_guard_gets_one_request_with_the_reason_and_can_refuse(
    app, admin, tenant, kit
):
    ports, recorder, guard, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports)
        db.commit()
        scoped(db, tenant)
        guard.verdict = MoveVerdict(False, "field_work_open")
        with pytest.raises(MoveRefused) as refused:
            actions.move_ticket(
                db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=1, target=Status.OPEN, ports=ports,
            )  # fmt: skip
        assert "field_work_open" in str(refused.value)
        db.rollback()
        scoped(db, tenant)
        guard.verdict = MoveVerdict(True)
        moved = actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.OPEN, ports=ports,
        )  # fmt: skip
        db.commit()
    assert moved.status == "open" and moved.version == 2
    assert [(r.current, r.target, r.reason, r.actor) for r in guard.asked] == [
        (Status.NEW, Status.OPEN, None, STAFF)
    ] * 2
    assert recorder.audits[-1].action == "ticketing.ticket.transition"


def test_people_and_teams_come_from_the_port(app, admin, tenant, kit):
    ports, _, _, people, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        with pytest.raises(TicketNotAssignable):
            _open(db, scope, ports, assigned_to_id=uuid.uuid4())
        db.rollback()
        scoped(db, tenant)
        with pytest.raises(TicketNotAssignable):  # a team the port does not know
            _open(db, scope, ports, assigned_team_id=uuid.uuid4())
        db.rollback()
        scoped(db, tenant)
        t = _open(db, scope, ports, assigned_to_id=PERSON, assigned_team_id=TEAM)
        db.commit()
        scoped(db, tenant)
        assert (t.assigned_to_id, t.assigned_team_id) == (PERSON, TEAM)
        check = people.checks[-1]
        assert (check.person_id, check.team_id, check.actor, check.source) == (
            PERSON, TEAM, STAFF, "person",
        )  # fmt: skip
        with pytest.raises(StaleTicketVersion):
            actions.assign(
                db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=9, assignee_id=OTHER, ports=ports,
            )  # fmt: skip
        db.rollback()


# ── actors and rights ───────────────────────────────────────────────────────


def test_a_rule_assigns_as_a_rule_and_nobody_else_may_say_so(app, admin, tenant, kit):
    ports, recorder, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, actor=RULE, holds=holds_none)
        t = _open(
            db, scope, ports, actor=RULE, holds=holds_none,
            assigned_to_id=PERSON, assignment_source="rule",
        )  # fmt: skip
        assert t.assigned_to_id == PERSON and t.opened_by_id is None
        with pytest.raises(BadRequestError, match="rule"):  # a person cannot claim a rule
            actions.assign(
                db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=1, assignee_id=OTHER, source="rule", ports=ports,
            )  # fmt: skip
        moved = actions.assign(
            db, scope=scope, actor=RULE, holds=holds_none, ticket_id=t.id,
            expected_version=1, assignee_id=OTHER, team_id=TEAM, ports=ports,
        )  # fmt: skip
        assert (moved.assigned_to_id, moved.assigned_team_id) == (OTHER, TEAM)
        db.rollback()
    assert recorder.audits[0].actor.kind == "rule"


def test_who_may_do_what(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        # staff without the work permission can do nothing, notes included
        with pytest.raises(ForbiddenError):
            _open(db, scope, ports, holds=holds_none)
        t = _open(db, scope, ports)
        for call in (
            lambda: actions.edit_ticket(
                db, scope=scope, actor=STAFF, holds=holds_none, ticket_id=t.id,
                expected_version=1, edit=TicketEdit(title="n"), ports=ports,
            ),
            lambda: actions.reply(
                db, proof=None, scope=scope, actor=STAFF, holds=holds_none, ticket_id=t.id,
                body="note", is_internal=True, key=uuid.uuid4().hex, ports=ports,
            ),
            lambda: actions.reply(
                db, proof=None, scope=scope, actor=STAFF, holds=holds_none, ticket_id=t.id,
                body="reply", is_internal=False, key=uuid.uuid4().hex, ports=ports,
            ),
        ):  # fmt: skip
            with pytest.raises(ForbiddenError):
                call()
        # a customer opens and replies in public; nothing else
        mine = _open(db, scope, ports, actor=CUSTOMER, holds=holds_none)
        assert mine.opened_by_id == CUSTOMER.party_id
        theirs = _open(
            db, scope, ports, actor=EMAIL_ONLY, holds=holds_none,
            requester_kind="email", requester_email="someone@example.test",
        )  # fmt: skip
        assert theirs.opened_by_id is None and theirs.requester_kind == "email"
        actions.reply(
            db, proof=RequesterProof(t.id, EMAIL_ONLY), scope=scope, actor=EMAIL_ONLY,
            holds=holds_none, ticket_id=t.id,
            body="hello", is_internal=False, key=uuid.uuid4().hex, ports=ports,
        )  # fmt: skip
        for call in (
            lambda: actions.reply(
                db, proof=None, scope=scope, actor=CUSTOMER, holds=holds_all, ticket_id=t.id,
                body="x", is_internal=True, key=uuid.uuid4().hex, ports=ports,
            ),
            lambda: actions.move_ticket(
                db, scope=scope, actor=CUSTOMER, holds=holds_all, ticket_id=t.id,
                expected_version=1, target=Status.OPEN, ports=ports,
            ),
            lambda: actions.assign(
                db, scope=scope, actor=CUSTOMER, holds=holds_all, ticket_id=t.id,
                expected_version=1, assignee_id=PERSON, ports=ports,
            ),
            lambda: _open(db, scope, ports, actor=CUSTOMER, assigned_to_id=PERSON),
        ):  # fmt: skip
            with pytest.raises(ForbiddenError):
                call()
        # the application's own actors need no person's permission
        actions.reply(
            db, proof=None, scope=scope, actor=TicketActor("system", ref="timer"), holds=holds_none,
            ticket_id=t.id, body="auto", is_internal=True, key=uuid.uuid4().hex, ports=ports,
        )  # fmt: skip
        db.rollback()
    with pytest.raises(ValueError):
        TicketActor("staff")
    with pytest.raises(ValueError):
        TicketActor("customer")
    with pytest.raises(ValueError):
        TicketActor("import", party_id=uuid.uuid4())


# ── the hook, the reason, the one time ──────────────────────────────────────


def test_every_real_change_is_told_once_with_before_and_after(app, admin, tenant, kit):
    ports, _, _, _, observer = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, scope)
        t = _open(db, scope, ports)
        created = observer.changes[-1]
        assert created.command == "create" and created.version == 1
        assert created.status and created.status.after == "new"
        actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.PENDING, ports=ports,
        )  # fmt: skip
        actions.assign(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=2, assignee_id=OTHER, team_id=TEAM, ports=ports,
        )  # fmt: skip
        actions.edit_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=3, edit=TicketEdit(title="same words"), ports=ports,
        )  # fmt: skip
        n = len(observer.changes)
        actions.edit_ticket(  # nothing changes: nobody is told
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=4, edit=TicketEdit(title="same words"), ports=ports,
        )  # fmt: skip
        assert len(observer.changes) == n
        db.rollback()
    moved, assigned = observer.changes[1], observer.changes[2]
    assert (moved.status.before, moved.status.after, moved.version) == (
        "new",
        "pending",
        2,
    )
    assert moved.person is None and moved.team is None
    assert assigned.person.after == str(OTHER) and assigned.team.after == str(TEAM)
    assert (
        moved.actor == STAFF
        and moved.category is None
        and moved.created is False
        and moved.quiet is False
    )


def test_a_new_reason_on_the_same_status_is_saved_and_told(app, admin, tenant, kit):
    ports, _, _, _, observer = kit
    scope = TenantScope(tenant)
    spec = [r for r in CORE_REASONS if Status.PENDING in r.statuses]
    assert spec, "the core declares a reason for pending"
    code = spec[0].code
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, scope)
        t = _open(db, scope, ports)
        t = actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.PENDING, ports=ports,
        )  # fmt: skip
        again = actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=2, target=Status.PENDING, reason=code, ports=ports,
        )  # fmt: skip
        assert again.version == 3 and again.status_reason == code
        same = actions.move_ticket(  # the same reason again: really nothing to do
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=3, target=Status.PENDING, reason=code, ports=ports,
        )  # fmt: skip
        assert same.version == 3
        db.commit()
    told = observer.changes[-1]
    assert told.status is None and told.reason.after == code and told.version == 3


def test_one_command_reads_the_clock_once(app, admin, tenant, kit):
    ports, _, _, _, observer = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, assigned_to_id=PERSON)
        db.commit()
        scoped(db, tenant)
        t = actions.move_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.RESOLVED, ports=ports,
        )  # fmt: skip
        db.commit()
        resolved_at = t.resolved_at
        tid = t.id
    with admin.connect() as c:
        rows = c.execute(
            text(
                "SELECT effective_at, recorded_at, ticket_version FROM mod_tkt.ticket_changes "
                "WHERE ticket_id = :i ORDER BY effective_at, ticket_version"
            ),
            {"i": tid},
        ).all()
    created = [r for r in rows if r.ticket_version == 1]
    moved = [r for r in rows if r.ticket_version == 2]
    assert len({r.effective_at for r in created}) == 1 and len(created) > 1
    assert (
        {r.effective_at for r in moved}
        == {r.recorded_at for r in moved}
        == {resolved_at}
    )
    assert observer.changes[-1].at == resolved_at


def test_the_history_is_append_only_even_for_the_owner(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports)
        db.commit()
        tid = t.id
    for sql in (
        "UPDATE mod_tkt.ticket_changes SET new_value = 'x' WHERE ticket_id = :i",
        "DELETE FROM mod_tkt.ticket_changes WHERE ticket_id = :i",
        "TRUNCATE mod_tkt.ticket_changes",
    ):
        with admin.connect() as c, pytest.raises(DBAPIError, match="append-only"):
            c.execute(text(sql), {"i": tid})
    # The tenant's own removal still works: it cascades through the history.
    doomed = add_tenant(admin, "doomed")
    with tenant_session(app, doomed) as db:
        _open(db, TenantScope(doomed), ports)
        db.commit()
    with admin.begin() as c:
        c.execute(text("DELETE FROM public.tenants WHERE id = :t"), {"t": doomed})
    assert _count(admin, doomed, "ticket_changes") == 0


def test_two_creates_at_the_same_moment_with_one_key_make_one_ticket(
    app, admin, tenant, kit
):
    ports, *_ = kit
    scope = TenantScope(tenant)
    key = uuid.uuid4().hex
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def run() -> None:
        try:
            with tenant_session(app, tenant) as db:
                barrier.wait(timeout=10)
                r = actions.open_ticket(
                    db, scope=scope, actor=STAFF, holds=holds_all,
                    command=CreateTicket(title="race"), key=key, ports=ports,
                )  # fmt: skip
                db.commit()
                outcomes.append(r.replayed)
        except Exception as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not any(th.is_alive() for th in threads), "a request never finished"
    crashed = [o for o in outcomes if isinstance(o, Exception)]
    assert not crashed, f"the second request crashed: {crashed!r}"
    assert _count(admin, tenant, "tickets") == 1
    # one request made the ticket, the other was answered with the same one
    assert sorted(outcomes) == [False, True]


# ── review round 2 ──────────────────────────────────────────────────────────

EMPLOYEE = TicketActor("employee", party_id=uuid.uuid4())


def test_history_and_comments_keep_the_ref_and_the_address(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, actor=EMAIL_ONLY, holds=holds_none,
                  requester_kind="email", requester_email="someone@example.test")  # fmt: skip
        actions.reply(
            db, scope=scope, actor=EMAIL_ONLY, holds=holds_none, ticket_id=t.id,
            body="hi", is_internal=False, key=uuid.uuid4().hex, ports=ports,
            proof=RequesterProof(t.id, EMAIL_ONLY),
        )  # fmt: skip
        actions.reply(
            db, scope=scope, actor=RULE, holds=holds_none, ticket_id=t.id,
            body="auto", is_internal=True, key=uuid.uuid4().hex, ports=ports, proof=None,
        )  # fmt: skip
        db.commit()
        scoped(db, tenant)
        lines = {
            (c.actor_kind, c.actor_email, c.actor_code)
            for c in service.list_ticket_changes(db, scope=scope, ticket_id=t.id)
        }
        comments = sorted(
            (c.author_kind, c.author_email, c.author_code)
            for c in service.list_comments(
                db, scope=scope, ticket_id=t.id, include_internal=True
            )
        )
        db.rollback()
    assert lines == {("customer", "someone@example.test", None)}
    assert comments == [
        ("customer", "someone@example.test", None),
        ("rule", None, "north-first"),
    ]


def test_an_employee_asks_for_help_without_the_work_permission(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(
            db, scope, ports, actor=EMPLOYEE, holds=holds_none, opener_kind="employee"
        )
        assert (t.opened_by_id, t.opener_kind) == (EMPLOYEE.party_id, "employee")
        actions.reply(
            db, scope=scope, actor=EMPLOYEE, holds=holds_none, ticket_id=t.id, body="x",
            is_internal=False, key=uuid.uuid4().hex, ports=ports,
            proof=RequesterProof(t.id, EMPLOYEE),
        )  # fmt: skip
        with pytest.raises(ForbiddenError):
            actions.reply(
                db, scope=scope, actor=EMPLOYEE, holds=holds_all, ticket_id=t.id, body="n",
                is_internal=True, key=uuid.uuid4().hex, ports=ports,
                proof=RequesterProof(t.id, EMPLOYEE),
            )  # fmt: skip
        db.rollback()


def test_a_requester_reply_needs_the_applications_proof_for_this_ticket(
    app, admin, tenant, kit
):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        mine = _open(db, scope, ports, actor=CUSTOMER, holds=holds_none)
        other = _open(db, scope, ports, actor=CUSTOMER, holds=holds_none)
        someone_else = TicketActor("customer", party_id=uuid.uuid4())
        for proof in (
            None,
            RequesterProof(other.id, CUSTOMER),
            RequesterProof(mine.id, someone_else),
        ):
            with pytest.raises(ForbiddenError):
                actions.reply(
                    db, scope=scope, actor=CUSTOMER, holds=holds_none, ticket_id=mine.id,
                    body="x", is_internal=False, key=uuid.uuid4().hex, ports=ports, proof=proof,
                )  # fmt: skip
        db.rollback()


def test_opening_with_an_assignee_needs_the_assign_right_and_the_opener_kind_must_match(
    app, admin, tenant, kit
):
    ports, *_ = kit

    def only_work(permission: str) -> bool:
        return permission == "ticketing.work"

    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        with pytest.raises(ForbiddenError):
            _open(db, scope, ports, holds=only_work, assigned_to_id=PERSON)
        db.rollback()
        scoped(db, tenant)
        _open(db, scope, ports, holds=only_work)  # plain open stays allowed
        _open(db, scope, ports, holds=holds_all, assigned_to_id=PERSON)
        with pytest.raises(BadRequestError):
            _open(
                db, scope, ports, actor=CUSTOMER, holds=holds_none, opener_kind="staff"
            )
        db.rollback()
        scoped(db, tenant)
        with pytest.raises(ForbiddenError):  # a requester opens only for themselves
            _open(
                db,
                scope,
                ports,
                actor=CUSTOMER,
                holds=holds_none,
                requested_by_id=uuid.uuid4(),
            )
        # an import may say what the original opener was
        _open(
            db,
            scope,
            ports,
            actor=TicketActor("import", ref="run-1"),
            holds=holds_none,
            opener_kind="customer",
        )
        db.rollback()


def test_only_what_changes_is_asked_of_the_application(app, admin, tenant, kit):
    ports, _, _, people, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, assigned_to_id=PERSON, assigned_team_id=TEAM)
        people.checks.clear()
        people.team_checks.clear()
        people.ok.discard(PERSON)  # the person may no longer be assignable
        t = actions.assign(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, assignee_id=None, ports=ports,
        )  # fmt: skip
        assert t.assigned_to_id is None and t.assigned_team_id == TEAM
        assert not people.team_checks  # clearing the person did not re-check the team
        t = actions.assign(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, assignee_id=OTHER, team_id=None, ports=ports,
        )  # fmt: skip
        assert not people.team_checks and [c.person_id for c in people.checks] == [
            OTHER
        ]
        people.checks.clear()
        t = actions.assign(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, assignee_id=OTHER, team_id=None, ports=ports,
        )  # fmt: skip
        assert (
            t.assigned_team_id is None and not people.checks and not people.team_checks
        )
        db.rollback()


def test_names_are_asked_by_kind(app, admin, tenant, kit):
    ports, _, _, people, _ = kit
    scope = TenantScope(tenant)
    install_ticketing_ports(ports)
    try:
        with tenant_session(app, tenant) as db:
            got = actions.names_by_kind(
                db, scope,
                [(PERSON, "staff"), (CUSTOMER.party_id, "customer"), (EMPLOYEE.party_id, "employee"),
                 (uuid.uuid4(), "system"), (None, "staff")],
            )  # fmt: skip
            db.rollback()
    finally:
        clear_ticketing_ports()
    assert sorted(r.kind for r in people.name_requests) == [
        "customer",
        "employee",
        "staff",
    ]
    assert len(got) == 3


def test_observers_hear_due_dates_and_replies_and_nested_changes_wait_their_turn(
    app, admin, tenant, kit
):
    ports, _, _, _, observer = kit
    scope = TenantScope(tenant)
    seen: list[tuple[str, int]] = []

    class Nested:
        """A rule that reacts to the first change by changing the ticket again."""

        def __init__(self, db) -> None:
            self.db, self.done = db, False

        def changed(self, db, scope_, change):
            seen.append(("nested-saw", change.version))
            if not self.done and change.command == "edit":
                self.done = True
                actions.assign(
                    db, scope=scope_, actor=RULE, holds=holds_none, ticket_id=change.ticket_id,
                    expected_version=change.version, assignee_id=PERSON, ports=ports,
                )  # fmt: skip

    with tenant_session(app, tenant) as db:
        later = TicketingPorts(
            people=ports.people, recorder=ports.recorder, guard=ports.guard,
            next_number=ports.next_number, observers=(Nested(db), observer),
        )  # fmt: skip
        t = _open(db, scope, later)
        due = datetime(2027, 1, 2, tzinfo=UTC)
        actions.edit_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, edit=TicketEdit(due_at=due), ports=later,
        )  # fmt: skip
        reply_id = actions.reply(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id, body="first",
            is_internal=False, key=uuid.uuid4().hex, ports=later, proof=None,
        ).comment.id  # fmt: skip
        db.rollback()
    updates = [c for c in observer.changes if c.command == "edit"]
    assert (
        updates
        and updates[0].due_at is not None
        and updates[0].due_at.after == str(due)
    )
    # every observer saw the versions in order, including the nested assignment
    versions = [c.version for c in observer.changes if c.command != "reply"]
    assert versions == sorted(versions) and len(versions) == len(set(versions))
    assert [c.command for c in observer.changes if c.command != "reply"][-2:] == [
        "edit",
        "assign",
    ]
    replies = [c for c in observer.changes if c.command == "reply"]
    assert len(replies) == 1 and replies[0].reply.is_internal is False
    assert replies[0].reply.comment_id == reply_id


def test_the_history_reads_in_a_stable_command_order(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, assigned_to_id=PERSON, tags=["a"])
        db.commit()
        scoped(db, tenant)
        first = [
            (c.id, c.line_no)
            for c in service.list_ticket_changes(db, scope=scope, ticket_id=t.id)
        ]
        again = [
            (c.id, c.line_no)
            for c in service.list_ticket_changes(db, scope=scope, ticket_id=t.id)
        ]
        db.rollback()
    assert [n for _, n in first] == list(range(1, len(first) + 1))
    assert first == again


def test_a_nested_history_delete_is_refused_while_the_tenant_exists(
    app, admin, tenant, kit
):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _open(db, scope, ports)
        db.commit()
    with admin.connect() as c:
        c.execute(text("CREATE TEMP TABLE poke (i int)"))
        c.execute(
            text(
                "CREATE FUNCTION pg_temp.kill() RETURNS trigger LANGUAGE plpgsql AS $$ "  # noqa: S608
                f"BEGIN DELETE FROM mod_tkt.ticket_changes WHERE tenant_id = '{tenant}'; "
                "RETURN NEW; END $$"
            )
        )
        c.execute(
            text(
                "CREATE TRIGGER poke_kill AFTER INSERT ON poke "
                "FOR EACH ROW EXECUTE FUNCTION pg_temp.kill()"
            )
        )
        # the delete runs nested (trigger depth 2) but the tenant still exists
        with pytest.raises(DBAPIError):
            c.execute(text("INSERT INTO poke VALUES (1)"))
        c.rollback()


# ── the conversation contract (for T3) ──────────────────────────────────────


def test_removed_comments_stay_out_unless_asked_for(app, admin, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports)
        keep = actions.reply(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id, body="kept",
            is_internal=False, key=uuid.uuid4().hex, ports=ports, proof=None,
        ).comment  # fmt: skip
        gone = actions.reply(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id, body="gone",
            is_internal=False, key=uuid.uuid4().hex, ports=ports, proof=None,
        ).comment  # fmt: skip
        gone.deleted_at = datetime.now(UTC)
        db.flush()
        shown = actions.comments_for(db, scope, t.id, include_internal=False)
        everything = actions.comments_for(
            db, scope, t.id, include_internal=True, include_removed=True
        )
        shown_ids = [c.id for c in shown]
        every_ids = {c.id for c in everything}
        keep_id, gone_id = keep.id, gone.id
        db.rollback()
    assert shown_ids == [keep_id]
    assert every_ids == {keep_id, gone_id}
    assert actions.can_see_removed_text(holds_all) is True
    assert actions.can_see_removed_text(holds_none) is False


def test_a_reply_key_reused_with_other_mentions_or_files_is_refused(
    app, admin, tenant, kit
):
    from dotmac_ticketing.contracts import FileRef, MentionTarget

    ports, *_ = kit
    scope = TenantScope(tenant)
    key = uuid.uuid4().hex
    person = uuid.uuid4()
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports)

        def send(**extra):
            return actions.reply(
                db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                body="same", is_internal=False, key=key, ports=ports, proof=None,
                **extra,
            )  # fmt: skip

        first = send(mentions=(MentionTarget(person_id=person),))
        again = send(mentions=(MentionTarget(person_id=person),))
        assert again.replayed and again.comment.id == first.comment.id
        with pytest.raises(IdempotencyConflict):
            send(mentions=(MentionTarget(person_id=uuid.uuid4()),))
        with pytest.raises(IdempotencyConflict):
            send(
                mentions=(MentionTarget(person_id=person),),
                file_refs=(FileRef(uuid.uuid4()),),
            )
        db.rollback()


def test_commented_and_assigned_events_are_emitted_once_without_personal_data(
    app, admin, tenant, kit
):
    ports, recorder, *_ = kit
    scope = TenantScope(tenant)
    me = TicketActor("staff", uuid.uuid4(), email="agent@example.test")
    with tenant_session(app, tenant) as db:
        t = _open(db, scope, ports, actor=me)
        actions.reply(
            db, scope=scope, actor=me, holds=holds_all, ticket_id=t.id, body="secret words",
            is_internal=False, key="k1", ports=ports, proof=None,
        )  # fmt: skip
        actions.assign(
            db, scope=scope, actor=me, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, assignee_id=PERSON, team_id=None, ports=ports,
        )  # fmt: skip
        db.rollback()
    kinds = [e.event_type for e in recorder.events]
    assert kinds.count("ticketing.comment.added") == 1
    assert kinds.count("ticketing.ticket.assigned") == 1
    flat = repr([e.payload for e in recorder.events])
    assert "agent@example.test" not in flat and "secret words" not in flat
