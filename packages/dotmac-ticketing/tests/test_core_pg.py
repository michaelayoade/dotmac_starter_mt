# ruff: noqa: E501
"""Ticket core on real PostgreSQL: moves, history, keys, writers, tenants, grants."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    active_permissions,
    install_permissions,
)
from dotmac_ticketing import service
from dotmac_ticketing.contracts import (
    AssignableQuery,
    CreateTicket,
    StaleTicketVersion,
    TicketActor,
    TicketEdit,
    TicketFilter,
    TicketNotAssignable,
)
from dotmac_ticketing.lifecycle import Priority, Status, TransitionError
from dotmac_ticketing.vocabulary import CORE_REASONS, register_reasons
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from ticketing_reference import KernelPeople
from ticketing_support import (
    add_tenant,
    alembic_config,
    core,
    scratch_database,
    tenant_session,
    url_for,
)

from alembic import command

PEOPLE = KernelPeople()
WORK_ROLES = ("agent", "supervisor", "admin")


@pytest.fixture(autouse=True)
def _permissions_and_reasons() -> Iterator[None]:
    previous = active_permissions()
    install_permissions(
        PermissionCatalogue(
            [
                (
                    "ticketing",
                    PermissionSpec("ticketing.work", default_roles=WORK_ROLES),
                )
            ]
        )
    )
    register_reasons(CORE_REASONS)
    yield
    install_permissions(previous)


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with scratch_database("tkcore") as (_, admin_url, app_url):
        command.upgrade(alembic_config(admin_url), "heads")
        yield admin_url, app_url


@pytest.fixture(scope="module")
def admin(database: tuple[str, str]) -> Iterator[Engine]:
    engine = create_engine(database[0])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app(database: tuple[str, str]) -> Iterator[Engine]:
    engine = create_engine(database[1])
    yield engine
    engine.dispose()


@pytest.fixture
def tenant(admin: Engine) -> uuid.UUID:
    return add_tenant(admin, "core")


STAFF = TicketActor("staff", uuid.uuid4())


def _scope(tenant: uuid.UUID) -> TenantScope:
    return TenantScope(tenant)


def _person(
    admin: Engine,
    tenant: uuid.UUID,
    name: str,
    *,
    roles: tuple[str, ...] = ("agent",),
    active: bool = True,
) -> uuid.UUID:
    party = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO public.parties (id, tenant_id, party_type, display_name, "
                "email, is_active) VALUES (:i, :t, 'person', :n, :e, :a)"
            ),
            {
                "i": party,
                "t": tenant,
                "n": name,
                "e": f"{party.hex[:8]}@example.com",
                "a": active,
            },
        )
        for slug in roles:
            role = connection.execute(
                text("SELECT id FROM public.roles WHERE tenant_id = :t AND slug = :s"),
                {"t": tenant, "s": slug},
            ).scalar()
            if role is None:
                role = uuid.uuid4()
                connection.execute(
                    text(
                        "INSERT INTO public.roles (id, tenant_id, slug, name) "
                        "VALUES (:i, :t, :s, :s)"
                    ),
                    {"i": role, "t": tenant, "s": slug},
                )
                # A role holds what `role_rights` says, never what its name says.
                for code in sorted(active_permissions().start_codes(slug)):
                    connection.execute(
                        text(
                            "INSERT INTO public.role_rights (id, tenant_id, role_id, "
                            "code) VALUES (:i, :t, :r, :c)"
                        ),
                        {"i": uuid.uuid4(), "t": tenant, "r": role, "c": code},
                    )
            connection.execute(
                text(
                    "INSERT INTO public.party_role_grants (id, tenant_id, party_id, "
                    "role_id) VALUES (:i, :t, :p, :r)"
                ),
                {"i": uuid.uuid4(), "t": tenant, "p": party, "r": role},
            )
    return party


def _numbers(prefix: str = "T"):
    counter = {"n": 0}

    def next_number() -> str:
        counter["n"] += 1
        return f"{prefix}-{uuid.uuid4().hex[:8]}-{counter['n']}"

    next_number.calls = counter  # type: ignore[attr-defined]
    return next_number


def _create(app: Engine, tenant: uuid.UUID, title: str = "Link down", **kw):
    key = kw.pop("key", uuid.uuid4().hex)
    command_ = CreateTicket(title=title, **kw)
    with tenant_session(app, tenant) as db:
        result = core.create_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            command=command_,
            key=key,
            number=_numbers(),
        )
        db.commit()
        return result.ticket.id


def _insert_ticket(admin: Engine, tenant: uuid.UUID, status: str) -> uuid.UUID:
    ticket = uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, status, "
                "priority) VALUES (:i, :t, :n, 'seeded', :s, 'medium')"
            ),
            {"i": ticket, "t": tenant, "n": f"S-{ticket.hex[:10]}", "s": status},
        )
    return ticket


def _view(app: Engine, tenant: uuid.UUID, ticket: uuid.UUID):
    with tenant_session(app, tenant) as db:
        row = service.get_ticket(db, scope=_scope(tenant), ticket_id=ticket)
        changes = service.list_ticket_changes(
            db, scope=_scope(tenant), ticket_id=ticket
        )
        db.expunge_all()
        db.rollback()
        return row, changes


# ── every allowed and refused move ──────────────────────────────────────────

ALLOWED = {
    "new": {
        "open",
        "pending",
        "waiting_on_customer",
        "on_hold",
        "resolved",
        "cancelled",
    },
    "open": {"pending", "waiting_on_customer", "on_hold", "resolved", "cancelled"},
    "pending": {"open", "waiting_on_customer", "on_hold", "resolved", "cancelled"},
    "waiting_on_customer": {"open", "pending", "on_hold", "resolved", "cancelled"},
    "on_hold": {"open", "pending", "waiting_on_customer", "resolved", "cancelled"},
    "resolved": {"open", "closed", "cancelled"},
    "closed": {"open"},
    "cancelled": {"open"},
    "merged": set(),
}
ALL = [s.value for s in Status]
PAIRS = [(a, b) for a in ALL for b in ALL]


def test_the_move_table_covers_all_81_pairs_and_31_allowed_moves() -> None:
    assert len(PAIRS) == 81
    assert sum(len(v) for v in ALLOWED.values()) == 31


@pytest.mark.parametrize(
    ("source", "target"), PAIRS, ids=[f"{a}->{b}" for a, b in PAIRS]
)
def test_every_move(
    app: Engine, admin: Engine, tenant: uuid.UUID, source: str, target: str
) -> None:
    ticket = _insert_ticket(admin, tenant, source)
    with tenant_session(app, tenant) as db:
        if target == "merged":
            with pytest.raises(BadRequestError):
                core.transition_ticket(
                    db,
                    scope=_scope(tenant),
                    actor=STAFF,
                    ticket_id=ticket,
                    expected_version=1,
                    target=Status(target),
                )
            db.rollback()
            outcome = "refused"
        elif source == target:
            row = core.transition_ticket(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                target=Status(target),
            )
            db.commit()
            assert row.version == 1
            outcome = "noop"
        elif target in ALLOWED[source]:
            row = core.transition_ticket(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                target=Status(target),
            )
            db.commit()
            assert row.status == target
            assert row.version == 2
            outcome = "moved"
        else:
            with pytest.raises(TransitionError):
                core.transition_ticket(
                    db,
                    scope=_scope(tenant),
                    actor=STAFF,
                    ticket_id=ticket,
                    expected_version=1,
                    target=Status(target),
                )
            db.rollback()
            outcome = "refused"
    row, changes = _view(app, tenant, ticket)
    if outcome == "moved":
        assert [(c.field, c.old_value, c.new_value) for c in changes] == [
            ("status", source, target)
        ]
    else:
        assert row.status == source
        assert row.version == 1
        assert changes == []


def test_resolving_sets_resolved_at_and_reopening_clears_it(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    ticket = _insert_ticket(admin, tenant, "open")

    def move(version: int, target: Status, reason: str | None = None):
        with tenant_session(app, tenant) as db:
            row = core.transition_ticket(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=version,
                target=target,
                reason=reason,
            )
            db.commit()
            return row

    resolved = move(1, Status.RESOLVED, "awaiting_customer_confirmation")
    assert resolved.resolved_at is not None
    assert resolved.closed_at is None
    assert resolved.status_reason == "awaiting_customer_confirmation"
    closed = move(2, Status.CLOSED)
    assert closed.resolved_at is not None
    assert closed.closed_at is not None
    assert closed.status_reason is None
    reopened = move(3, Status.OPEN)
    assert reopened.resolved_at is None
    assert reopened.closed_at is None
    again = move(4, Status.RESOLVED)
    assert again.resolved_at is not None
    back = move(5, Status.OPEN)
    assert back.resolved_at is None


def test_reasons_are_validated_against_the_status(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    from dotmac_ticketing.vocabulary import UnknownReasonError

    ticket = _insert_ticket(admin, tenant, "open")
    with tenant_session(app, tenant) as db:
        with pytest.raises(UnknownReasonError):
            core.transition_ticket(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                target=Status.RESOLVED,
                reason="withdrawn_by_requester",
            )
        with pytest.raises(UnknownReasonError):
            core.transition_ticket(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                target=Status.RESOLVED,
                reason="made_up",
            )
        db.rollback()
    row, changes = _view(app, tenant, ticket)
    assert row.status == "open"
    assert changes == []


# ── a change line for every write ───────────────────────────────────────────


def test_every_write_leaves_exactly_its_change_lines(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    worker = _person(admin, tenant, "Ada Agent")
    ticket = _create(
        app, tenant, "Router dead", description="no lights", priority=Priority.MEDIUM
    )
    row, changes = _view(app, tenant, ticket)
    assert row.version == 1
    assert row.opened_by_id == STAFF.party_id
    assert row.status == "new"
    created = {(c.field, c.new_value) for c in changes}
    assert created == {
        ("title", "Router dead"),
        ("description", "no lights"),
        ("status", "new"),
        ("priority", "medium"),
    }
    assert {c.origin for c in changes} == {"create"}
    assert {(c.actor_kind, c.actor_id) for c in changes} == {("staff", STAFF.party_id)}
    assert {c.kind for c in changes} == {"change"}
    known = len(changes)

    with tenant_session(app, tenant) as db:
        # No-op edit writes nothing and keeps the version.
        same = core.update_ticket(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            expected_version=1,
            changes=TicketEdit(title="Router dead", priority=Priority.MEDIUM),
        )
        assert same.version == 1
        edited = core.update_ticket(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            expected_version=1,
            changes=TicketEdit(
                title="Router dead again",
                priority=Priority.HIGH,
                description=None,
                tags=("vip", " "),
            ),
            reason="customer called back",
        )
        assert edited.version == 2
        assert edited.tags == ["vip"]
        db.commit()
    _, changes = _view(app, tenant, ticket)
    new = changes[known:]
    assert {(c.field, c.old_value, c.new_value, c.reason, c.origin) for c in new} == {
        ("title", "Router dead", "Router dead again", "customer called back", "update"),
        ("priority", "medium", "high", "customer called back", "update"),
        ("description", "no lights", None, "customer called back", "update"),
        ("tags", None, '["vip"]', "customer called back", "update"),
    }
    known = len(changes)

    with tenant_session(app, tenant) as db:
        assigned = core.assign_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            expected_version=2,
            assignee_id=worker,
        )
        assert assigned.version == 3
        db.commit()
    with tenant_session(app, tenant) as db:
        cleared = core.assign_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            expected_version=3,
            assignee_id=None,
        )
        assert cleared.assigned_to_id is None and cleared.version == 4
        db.commit()
    _, changes = _view(app, tenant, ticket)
    assert [(c.field, c.old_value, c.new_value, c.origin) for c in changes[known:]] == [
        ("assigned_to_id", None, str(worker), "assign"),
        ("assigned_to_id", str(worker), None, "assign"),
    ]
    stamps = [c.recorded_at for c in changes]
    assert stamps == sorted(stamps)
    assert all(c.effective_at == c.recorded_at for c in changes)
    assert all(c.recorded_at <= datetime.now(UTC) for c in changes)


def test_take_ticket_assigns_the_actor_and_refuses_a_taken_ticket(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    me = _person(admin, tenant, "Me Myself")
    other = _person(admin, tenant, "Other One", roles=("supervisor",))
    ticket = _create(app, tenant)
    with tenant_session(app, tenant) as db:
        taken = core.take_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=TicketActor("staff", me),
            ticket_id=ticket,
            expected_version=1,
        )
        db.commit()
    assert taken.assigned_to_id == me and taken.version == 2
    with tenant_session(app, tenant) as db:
        with pytest.raises(ConflictError):
            core.take_ticket(
                db,
                people=PEOPLE,
                scope=_scope(tenant),
                actor=TicketActor("staff", other),
                ticket_id=ticket,
                expected_version=2,
            )
        db.rollback()
    with tenant_session(app, tenant) as db:
        with pytest.raises(BadRequestError):
            core.take_ticket(
                db,
                people=PEOPLE,
                scope=_scope(tenant),
                actor=TicketActor("customer", other),
                ticket_id=ticket,
                expected_version=2,
            )
        db.rollback()
    _, changes = _view(app, tenant, ticket)
    assert [c.origin for c in changes if c.field == "assigned_to_id"] == ["take"]


def test_only_active_people_holding_a_work_role_can_be_assigned(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    good = _person(admin, tenant, "Good Agent", roles=("agent",))
    boss = _person(admin, tenant, "Big Boss", roles=("admin",))
    viewer = _person(admin, tenant, "Just Viewer", roles=("viewer",))
    gone = _person(admin, tenant, "Gone Agent", roles=("agent",), active=False)
    ticket = _create(app, tenant)
    with tenant_session(app, tenant) as db:
        people = PEOPLE.assignable(db, _scope(tenant), AssignableQuery(limit=50))
        assert [p.party_id for p in people] == [boss, good]  # by name
        assert [
            p.party_id
            for p in PEOPLE.assignable(db, _scope(tenant), AssignableQuery("boss", 50))
        ] == [boss]
        for refused in (viewer, gone, uuid.uuid4()):
            with pytest.raises(TicketNotAssignable):
                core.assign_ticket(
                    db,
                    people=PEOPLE,
                    scope=_scope(tenant),
                    actor=STAFF,
                    ticket_id=ticket,
                    expected_version=1,
                    assignee_id=refused,
                )
        with pytest.raises(TicketNotAssignable):
            core.create_ticket(
                db,
                people=PEOPLE,
                scope=_scope(tenant),
                actor=STAFF,
                command=CreateTicket(title="x", assigned_to_id=viewer),
                key=uuid.uuid4().hex,
                number=_numbers(),
            )
        db.rollback()
    row, _ = _view(app, tenant, ticket)
    assert row.assigned_to_id is None
    # Nobody is assignable while the permission is undeclared.
    install_permissions(PermissionCatalogue([]))
    with tenant_session(app, tenant) as db:
        assert PEOPLE.assignable(db, _scope(tenant), AssignableQuery(limit=50)) == []
        db.rollback()


def test_a_person_of_another_tenant_cannot_be_assigned(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    other_tenant = add_tenant(admin, "elsewhere")
    foreign = _person(admin, other_tenant, "Foreign Agent")
    ticket = _create(app, tenant)
    with tenant_session(app, tenant) as db:
        with pytest.raises(TicketNotAssignable):
            core.assign_ticket(
                db,
                people=PEOPLE,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                assignee_id=foreign,
            )
        db.rollback()


# ── the same key once ───────────────────────────────────────────────────────


def test_the_same_key_creates_one_ticket_and_burns_one_number(
    app: Engine, tenant: uuid.UUID
) -> None:
    numbers = _numbers()
    command_ = CreateTicket(title="Once only")
    with tenant_session(app, tenant) as db:
        first = core.create_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            command=command_,
            key="k-1",
            number=numbers,
        )
        db.commit()
    with tenant_session(app, tenant) as db:
        second = core.create_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            command=command_,
            key="k-1",
            number=numbers,
        )
        assert service.count_tickets(db, scope=_scope(tenant)) == 1
        db.commit()
    assert (first.replayed, second.replayed) == (False, True)
    assert first.ticket.id == second.ticket.id
    assert numbers.calls["n"] == 1  # type: ignore[attr-defined]
    with tenant_session(app, tenant) as db:
        with pytest.raises(IdempotencyConflict):
            core.create_ticket(
                db,
                people=PEOPLE,
                scope=_scope(tenant),
                actor=STAFF,
                command=CreateTicket(title="A different request"),
                key="k-1",
                number=numbers,
            )
        db.rollback()


def test_the_same_key_adds_one_comment_and_a_different_request_is_refused(
    app: Engine, tenant: uuid.UUID
) -> None:
    ticket = _create(app, tenant)
    ids = []
    for _ in range(2):
        with tenant_session(app, tenant) as db:
            result = core.add_comment(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                body="We are on it.",
                is_internal=False,
                key="c-1",
            )
            db.commit()
            ids.append((result.comment.id, result.replayed))
    assert ids[0][0] == ids[1][0]
    assert [r for _, r in ids] == [False, True]
    with tenant_session(app, tenant) as db:
        with pytest.raises(IdempotencyConflict):
            core.add_comment(
                db,
                scope=_scope(tenant),
                actor=STAFF,
                ticket_id=ticket,
                body="Something else",
                is_internal=False,
                key="c-1",
            )
        assert (
            len(
                service.list_comments(
                    db, scope=_scope(tenant), ticket_id=ticket, include_internal=True
                )
            )
            == 1
        )
        db.rollback()


def test_an_internal_note_never_appears_without_include_internal(
    app: Engine, tenant: uuid.UUID
) -> None:
    ticket = _create(app, tenant)
    customer = TicketActor("customer", uuid.uuid4())
    with tenant_session(app, tenant) as db:
        core.add_comment(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            body="Public reply",
            is_internal=False,
            key="a",
        )
        core.add_comment(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            body="Secret note",
            is_internal=True,
            key="b",
        )
        core.add_comment(
            db,
            scope=_scope(tenant),
            actor=customer,
            ticket_id=ticket,
            body="Customer reply",
            is_internal=False,
            key="c",
        )
        with pytest.raises(BadRequestError):
            core.add_comment(
                db,
                scope=_scope(tenant),
                actor=customer,
                ticket_id=ticket,
                body="Sneaky",
                is_internal=True,
                key="d",
            )
        db.commit()
    with tenant_session(app, tenant) as db:
        public = service.list_comments(
            db, scope=_scope(tenant), ticket_id=ticket, include_internal=False
        )
        everything = service.list_comments(
            db, scope=_scope(tenant), ticket_id=ticket, include_internal=True
        )
        db.expunge_all()
        db.rollback()
    assert [c.body for c in public] == ["Public reply", "Customer reply"]
    assert [c.author_kind for c in public] == ["staff", "customer"]
    assert [c.body for c in everything] == [
        "Public reply",
        "Secret note",
        "Customer reply",
    ]
    assert not any(c.is_internal for c in public)


# ── two writers, one refused ────────────────────────────────────────────────


def test_a_stale_version_is_refused_and_the_winner_stays(
    app: Engine, tenant: uuid.UUID
) -> None:
    ticket = _create(app, tenant)
    one = tenant_session(app, tenant)
    two = tenant_session(app, tenant)
    first = core.update_ticket(
        one,
        scope=_scope(tenant),
        actor=STAFF,
        ticket_id=ticket,
        expected_version=1,
        changes=TicketEdit(title="Writer one"),
    )
    one.commit()
    assert first.version == 2
    with pytest.raises(StaleTicketVersion):
        core.update_ticket(
            two,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            expected_version=1,
            changes=TicketEdit(title="Writer two"),
        )
    two.rollback()
    one.close()
    two.close()
    row, changes = _view(app, tenant, ticket)
    assert (row.title, row.version) == ("Writer one", 2)
    assert [c.new_value for c in changes if c.field == "title"][-1] == "Writer one"
    assert issubclass(StaleTicketVersion, ConflictError)


def test_two_writers_at_the_same_moment_one_succeeds(
    app: Engine, tenant: uuid.UUID
) -> None:
    ticket = _create(app, tenant)
    holder = tenant_session(app, tenant)
    core.update_ticket(
        holder,
        scope=_scope(tenant),
        actor=STAFF,
        ticket_id=ticket,
        expected_version=1,
        changes=TicketEdit(title="First, uncommitted"),
    )
    outcome: dict[str, object] = {}

    def second() -> None:
        # Loaded before the first commit, so it still believes version 1.
        with tenant_session(app, tenant) as db:
            try:
                core.update_ticket(
                    db,
                    scope=_scope(tenant),
                    actor=STAFF,
                    ticket_id=ticket,
                    expected_version=1,
                    changes=TicketEdit(title="Second"),
                )
                db.commit()
                outcome["result"] = "saved"
            except StaleTicketVersion:
                db.rollback()
                outcome["result"] = "refused"

    thread = threading.Thread(target=second)
    thread.start()
    thread.join(timeout=1.5)
    assert thread.is_alive(), "the second writer should wait on the row lock"
    holder.commit()
    thread.join(timeout=20)
    holder.close()
    assert outcome == {"result": "refused"}
    row, changes = _view(app, tenant, ticket)
    assert (row.title, row.version) == ("First, uncommitted", 2)
    assert [c.new_value for c in changes if c.origin == "update"] == [
        "First, uncommitted"
    ]


# ── reads: filters, sort, counts ────────────────────────────────────────────


def test_lists_filter_sort_page_and_counts_agree(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    worker = _person(admin, tenant, "List Agent")
    ids = {}
    for title, priority in [
        ("Alpha fibre cut", Priority.LOW),
        ("Bravo billing", Priority.URGENT),
        ("Charlie 50% off", Priority.HIGH),
        ("Delta fibre", Priority.MEDIUM),
    ]:
        ids[title] = _create(app, tenant, title, priority=priority)
    with tenant_session(app, tenant) as db:
        core.assign_ticket(
            db,
            people=PEOPLE,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ids["Alpha fibre cut"],
            expected_version=1,
            assignee_id=worker,
        )
        core.transition_ticket(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ids["Delta fibre"],
            expected_version=1,
            target=Status.CANCELLED,
        )
        db.commit()

    scope = _scope(tenant)
    with tenant_session(app, tenant) as db:

        def titles(filters=None, **kw):
            return [
                t.title
                for t in service.list_tickets(db, scope=scope, filters=filters, **kw)
            ]

        assert service.count_tickets(db, scope=scope) == 4
        assert titles(TicketFilter(open_only=True), sort="number") is not None
        assert (
            service.count_tickets(db, scope=scope, filters=TicketFilter(open_only=True))
            == 3
        )
        assert len(titles(TicketFilter(open_only=True))) == 3
        assert titles(TicketFilter(statuses=frozenset({Status.CANCELLED}))) == [
            "Delta fibre"
        ]
        assert titles(TicketFilter(assigned_to_id=worker)) == ["Alpha fibre cut"]
        assert sorted(titles(TicketFilter(unassigned=True))) == [
            "Bravo billing",
            "Charlie 50% off",
            "Delta fibre",
        ]
        assert titles(TicketFilter(text="fibre"), sort="number") is not None
        assert sorted(titles(TicketFilter(text="fibre"))) == [
            "Alpha fibre cut",
            "Delta fibre",
        ]
        assert titles(TicketFilter(text="50%")) == ["Charlie 50% off"]
        assert titles(TicketFilter(text="%")) == ["Charlie 50% off"]
        assert titles(
            TicketFilter(priorities=frozenset({Priority.URGENT, Priority.HIGH})),
            sort="priority",
        ) == ["Bravo billing", "Charlie 50% off"]
        assert titles(sort="priority", descending=False) == [
            "Alpha fibre cut",
            "Delta fibre",
            "Charlie 50% off",
            "Bravo billing",
        ]
        # An id selection narrows, never widens.
        subset = select(service.TenantTicket.id).where(
            service.TenantTicket.id.in_([ids["Alpha fibre cut"], ids["Bravo billing"]])
        )
        assert sorted(titles(TicketFilter(ids=subset))) == [
            "Alpha fibre cut",
            "Bravo billing",
        ]
        assert (
            service.count_tickets(db, scope=scope, filters=TicketFilter(ids=subset))
            == 2
        )
        # Pages are disjoint and complete, and the count matches the list.
        page1 = service.list_tickets(db, scope=scope, limit=3, offset=0, sort="number")
        page2 = service.list_tickets(db, scope=scope, limit=3, offset=3, sort="number")
        assert len(page1) == 3 and len(page2) == 1
        assert len({t.id for t in page1 + page2}) == 4
        assert service.count_tickets(db, scope=scope) == len(page1 + page2)
        by_id = service.tickets_by_id(db, scope=scope, ids=list(ids.values()))
        assert set(by_id) == set(ids.values())
        with pytest.raises(BadRequestError):
            service.list_tickets(db, scope=scope, sort="status; drop table")
        with pytest.raises(BadRequestError):
            service.count_tickets(
                db,
                scope=scope,
                filters=TicketFilter(assigned_to_id=worker, unassigned=True),
            )
        by_number = service.get_ticket_by_number(
            db, scope=scope, number=page1[0].number
        )
        assert by_number is not None and by_number.id == page1[0].id
        assert (
            service.get_ticket_by_number(db, scope=scope, number="nope", required=False)
            is None
        )
        db.rollback()


# ── other tenants ───────────────────────────────────────────────────────────


def test_another_tenant_sees_and_changes_nothing(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    rival = add_tenant(admin, "rival")
    ticket = _create(app, tenant, "Private matter")
    with tenant_session(app, tenant) as db:
        core.add_comment(
            db,
            scope=_scope(tenant),
            actor=STAFF,
            ticket_id=ticket,
            body="note",
            is_internal=True,
            key="n1",
        )
        db.commit()
    scope = _scope(rival)
    with tenant_session(app, rival) as db:
        assert service.count_tickets(db, scope=scope) == 0
        assert service.list_tickets(db, scope=scope) == []
        assert service.tickets_by_id(db, scope=scope, ids=[ticket]) == {}
        assert (
            service.get_ticket(db, scope=scope, ticket_id=ticket, required=False)
            is None
        )
        assert service.list_ticket_changes(db, scope=scope, ticket_id=ticket) == []
        assert (
            service.list_comments(
                db, scope=scope, ticket_id=ticket, include_internal=True
            )
            == []
        )
        for call in (
            lambda: core.update_ticket(
                db,
                scope=scope,
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                changes=TicketEdit(title="hijack"),
            ),
            lambda: core.transition_ticket(
                db,
                scope=scope,
                actor=STAFF,
                ticket_id=ticket,
                expected_version=1,
                target=Status.OPEN,
            ),
            lambda: core.add_comment(
                db,
                scope=scope,
                actor=STAFF,
                ticket_id=ticket,
                body="hi",
                is_internal=False,
                key="x",
            ),
        ):
            with pytest.raises(NotFoundError):
                call()
        # Row-level security alone, with no tenant predicate in the query.
        for table in ("tickets", "ticket_comments", "ticket_changes"):
            count = db.execute(text(f"SELECT count(*) FROM mod_tkt.{table}")).scalar()  # noqa: S608
            assert count == 0, table
        # And a write into the wrong tenant is refused by the policy.
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO mod_tkt.ticket_changes (id, tenant_id, ticket_id, "
                    "field, effective_at, recorded_at, actor_kind, origin) VALUES "
                    "(:i, :t, :k, 'x', now(), now(), 'system', 'test')"
                ),
                {"i": uuid.uuid4(), "t": tenant, "k": ticket},
            )
        db.rollback()
    row, _ = _view(app, tenant, ticket)
    assert (row.title, row.version) == ("Private matter", 1)


def test_the_tenant_a_session_names_is_the_only_one_it_may_write_for(
    app: Engine, admin: Engine, tenant: uuid.UUID
) -> None:
    ticket = _create(app, tenant)
    rival = add_tenant(admin, "rival2")
    with tenant_session(app, rival) as db:
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO mod_tkt.ticket_changes (id, tenant_id, ticket_id, "
                    "field, effective_at, recorded_at, actor_kind, origin) VALUES "
                    "(:i, :t, :k, 'x', now(), now(), 'system', 'test')"
                ),
                {"i": uuid.uuid4(), "t": rival, "k": ticket},
            )  # composite FK: the ticket is not the rival's
        db.rollback()


# ── the history is append-only for the application roles ────────────────────


def _roles_url(database: tuple[str, str], role: str) -> str:
    base = database[1]
    return url_for(base, base.rsplit("/", 1)[1], user=role)


@pytest.mark.parametrize("role", ["app_user", "platform_api"])
def test_application_roles_can_read_and_add_history_but_not_alter_or_delete_it(
    database: tuple[str, str], admin: Engine, tenant: uuid.UUID, app: Engine, role: str
) -> None:
    ticket = _create(app, tenant)
    engine = create_engine(_roles_url(database, role))
    try:
        with engine.connect() as connection:
            privileges = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT privilege_type FROM information_schema.role_table_grants "
                        "WHERE table_schema = 'mod_tkt' AND table_name = 'ticket_changes' "
                        "AND grantee = :role"
                    ),
                    {"role": role},
                )
            }
        assert privileges == {"SELECT", "INSERT"}

        def attempt(sql: str) -> None:
            with engine.connect() as connection:
                transaction = connection.begin()
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :t, true)"),
                    {"t": str(tenant)},
                )
                try:
                    with pytest.raises(DBAPIError) as raised:
                        connection.execute(text(sql), {"k": ticket})
                    assert "permission denied" in str(raised.value)
                finally:
                    transaction.rollback()

        attempt(
            "UPDATE mod_tkt.ticket_changes SET new_value = 'tampered' WHERE ticket_id = :k"
        )
        attempt("DELETE FROM mod_tkt.ticket_changes WHERE ticket_id = :k")
        attempt("TRUNCATE mod_tkt.ticket_changes")
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant)},
            )
            seen = connection.execute(
                text(
                    "SELECT count(*) FROM mod_tkt.ticket_changes WHERE ticket_id = :k"
                ),
                {"k": ticket},
            ).scalar()
            assert seen and seen > 0
    finally:
        engine.dispose()


def test_a_ticket_with_history_cannot_be_deleted_but_a_tenant_can_go(
    admin: Engine, app: Engine
) -> None:
    doomed = add_tenant(admin, "doomed")
    ticket = _create(app, doomed)
    with pytest.raises(IntegrityError):
        with admin.begin() as connection:
            connection.execute(
                text("DELETE FROM mod_tkt.tickets WHERE id = :i"), {"i": ticket}
            )
    with admin.begin() as connection:
        connection.execute(
            text("DELETE FROM public.tenants WHERE id = :i"), {"i": doomed}
        )
        left = connection.execute(
            text("SELECT count(*) FROM mod_tkt.ticket_changes WHERE tenant_id = :i"),
            {"i": doomed},
        ).scalar()
    assert left == 0


def test_the_platform_history_table_is_closed_to_the_tenant_role(
    database: tuple[str, str],
) -> None:
    engine = create_engine(_roles_url(database, "app_user"))
    try:
        with engine.connect() as connection:
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                allowed = connection.execute(
                    text(
                        "SELECT has_table_privilege('app_user', "
                        "'mod_tkt.platform_ticket_changes', :p)"
                    ),
                    {"p": privilege},
                ).scalar()
                assert allowed is False, privilege
            for privilege in ("SELECT", "INSERT"):
                assert (
                    connection.execute(
                        text(
                            "SELECT has_table_privilege('platform_api', "
                            "'mod_tkt.platform_ticket_changes', :p)"
                        ),
                        {"p": privilege},
                    ).scalar()
                    is True
                )
            for privilege in ("UPDATE", "DELETE"):
                assert (
                    connection.execute(
                        text(
                            "SELECT has_table_privilege('platform_api', "
                            "'mod_tkt.platform_ticket_changes', :p)"
                        ),
                        {"p": privilege},
                    ).scalar()
                    is False
                )
    finally:
        engine.dispose()


def test_an_importer_writing_only_the_released_columns_still_works(
    admin: Engine, tenant: uuid.UUID
) -> None:
    """ERP v2's importer copies ids, original dates and ten ticket columns (six
    plus `is_internal` for comments) straight into the tables. No column added
    since has a missing default, ids and dates are taken as given, and a history
    line may carry the origin "import"."""
    ticket, comment = uuid.uuid4(), uuid.uuid4()
    then = datetime(2019, 3, 4, 5, 6, tzinfo=UTC)
    later = datetime(2019, 3, 9, 7, 8, tzinfo=UTC)
    with admin.begin() as c:
        c.execute(
            text(
                "INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, "
                "description, status, priority, assigned_to_id, created_at, "
                "updated_at) VALUES (:i, :t, 'IMP-1', 'Old', 'd', 'closed', "
                "'low', NULL, :d, :u)"
            ),
            {"i": ticket, "t": tenant, "d": then, "u": later},
        )
        c.execute(
            text(
                "INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, "
                "body, author_id, created_at, is_internal) VALUES "
                "(:c, :t, :i, 'hello', NULL, :d, false)"
            ),
            {"c": comment, "t": tenant, "i": ticket, "d": then},
        )
        c.execute(
            text(
                "INSERT INTO mod_tkt.ticket_changes (id, tenant_id, ticket_id, "
                "field, effective_at, recorded_at, actor_kind, origin) VALUES "
                "(:x, :t, :i, 'status', :u, :d, 'import', 'import')"
            ),
            {"x": uuid.uuid4(), "t": tenant, "i": ticket, "d": then, "u": later},
        )
        row = c.execute(
            text(
                "SELECT version, created_at, updated_at FROM mod_tkt.tickets "
                "WHERE id = :i"
            ),
            {"i": ticket},
        ).one()
    assert row[0] == 1 and (row[1], row[2]) == (then, later)


def test_a_comment_written_without_the_value_is_internal_and_a_customer_read_leaves_it_out(
    admin: Engine, app: Engine, tenant: uuid.UUID
) -> None:
    ticket, said, unsaid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
    with admin.begin() as c:
        c.execute(
            text(
                "INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, "
                "description, status, priority, assigned_to_id, created_at, "
                "updated_at) VALUES (:i, :t, 'IMP-9', 'Old', 'd', 'open', "
                "'low', NULL, :n, :n)"
            ),
            {"i": ticket, "t": tenant, "n": now},
        )
        # the importer's own columns, and no is_internal: the database decides
        c.execute(
            text(
                "INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, "
                "body, author_id, created_at) VALUES (:c, :t, :i, 'unsaid', NULL, :n)"
            ),
            {"c": unsaid, "t": tenant, "i": ticket, "n": now},
        )
        c.execute(
            text(
                "INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, "
                "body, author_id, created_at, is_internal) VALUES "
                "(:c, :t, :i, 'said public', NULL, :n, false)"
            ),
            {"c": said, "t": tenant, "i": ticket, "n": now},
        )
        assert (
            c.execute(
                text("SELECT is_internal FROM mod_tkt.ticket_comments WHERE id = :c"),
                {"c": unsaid},
            ).scalar()
            is True
        )
    with tenant_session(app, tenant) as db:
        customer_view = service.list_comments(
            db, scope=_scope(tenant), ticket_id=ticket, include_internal=False
        )
        staff_view = service.list_comments(
            db, scope=_scope(tenant), ticket_id=ticket, include_internal=True
        )
        db.expunge_all()
        db.rollback()
    assert [c.body for c in customer_view] == ["said public"]
    assert sorted(c.body for c in staff_view) == ["said public", "unsaid"]
