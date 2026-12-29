"""The command road on two PostgreSQL connections, on tables of its own.

Every case runs twice: clean, where it must pass, and with one step of the road
replaced, where it must fail. A case that passes both ways proves nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from dotmac_kernel import command_guard, commands, locked_reads
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import job_actor, job_run, set_audit_person
from dotmac_kernel.booking import Booking, Entry, Line, bind_ledger
from dotmac_kernel.command_guard import (
    UnguardedWriteError,
    road_table_statements,
)
from dotmac_kernel.commands import (
    Command,
    Effect,
    Equality,
    Key,
    LockOrderError,
    Move,
    run_command,
    run_together,
)
from dotmac_kernel.exceptions import ConflictError, ForbiddenError, NotFoundError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role
from dotmac_kernel.modules import (
    ModuleManifest,
    ModuleRegistry,
    ModuleRegistryError,
    MoneyTable,
)
from dotmac_kernel.permissions import (
    DuplicatePermissionError,
    PermissionCatalogue,
    PermissionSpec,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.testing.commands import (
    Actor,
    planted,
    tenant_session,
    together,
    unequal,
)
from sqlalchemy import (
    DateTime,
    Numeric,
    String,
    Uuid,
    create_engine,
    select,
    text,
    true,
    update,
)
from sqlalchemy.exc import (
    DBAPIError,
    InvalidRequestError,
    OperationalError,
    ProgrammingError,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    object_session,
    relationship,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = "mod_kittoy"


class Base(DeclarativeBase):
    pass


class _Row:
    __table_args__: ClassVar[dict[str, str]] = {"schema": SCHEMA}
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid())


class Part(_Row, Base):
    __tablename__ = "kt_parts"


class Shelf(_Row, Base):
    __tablename__ = "kt_shelves"
    part_id: Mapped[uuid.UUID] = mapped_column(Uuid())
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    held: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    #: Loaded on demand: a record with its collection, for the stale-read case.
    claims: Mapped[list[Claim]] = relationship(
        "Claim",
        primaryjoin="and_(Shelf.part_id == foreign(Claim.part_id), "
        "Shelf.tenant_id == Claim.tenant_id)",
        viewonly=True,
    )


class Claim(_Row, Base):
    __tablename__ = "kt_claims"
    part_id: Mapped[uuid.UUID] = mapped_column(Uuid())
    ref: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(20))
    made_by: Mapped[str] = mapped_column(String(80))
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[str | None] = mapped_column(String(80))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Note(_Row, Base):
    __tablename__ = "kt_notes"


_TABLES = ("kt_parts", "kt_shelves", "kt_claims", "kt_notes")
_MONEY = (
    MoneyTable("kt_parts", "reference", reason="names only", kind="reference"),
    MoneyTable("kt_shelves", "open", writers=("the test's seeding",), kind="quantity"),
    MoneyTable("kt_claims", "road", kind="quantity"),
    MoneyTable("kt_notes", "open", writers=("another command",), kind="log"),
)


_LOCK_ORDER = ("kt_parts", "kt_shelves", "kt_claims")


def _manifest(
    money: tuple[MoneyTable, ...] = _MONEY, lock_order: tuple[str, ...] = _LOCK_ORDER
) -> ModuleManifest:
    return ModuleManifest(
        code="kittoy",
        version="1",
        short_code="kittoy",
        migration_prefix="kt",
        migration_branch="kittoy",
        tables=_TABLES,
        lock_order=lock_order,
        money_tables=money,
        audit_actions=("kittoy.claim.made", "kittoy.claim.ended"),
        jobs=(
            JobSpec(
                code="sweep",
                handler="kittoy.jobs:sweep",
                plane="tenant",
                interval_seconds=60,
                permissions=("kittoy.claim",),
            ),
            JobSpec(
                code="idle",
                handler="kittoy.jobs:idle",
                plane="tenant",
                interval_seconds=60,
            ),
        ),
        commands=(
            "kittoy.claim",
            "kittoy.release",
            "kittoy.expire",
            "kittoy.claim_by_collection",
            "kittoy.careless",
            "kittoy.stray",
            "kittoy.reaching",
            "kittoy.rooted",
        ),
        permissions=(
            PermissionSpec(
                code="kittoy.claim",
                description="Claim and release.",
                default_roles=("keeper",),
            ),
        ),
    )


MODULE = _manifest()


@dataclass(frozen=True)
class Ask:
    part_id: uuid.UUID
    ref: str
    quantity: Decimal


@dataclass(frozen=True)
class End:
    claim_id: uuid.UUID


def _shelves(db, tenant_id, part_id):
    return db.scalars(
        select(Shelf.id).where(Shelf.tenant_id == tenant_id, Shelf.part_id == part_id)
    ).all()


def _find_ask(db, tenant_id, value: Ask):
    # Deliberately not in lock order: the road orders, not the command.
    return {
        Shelf: _shelves(db, tenant_id, value.part_id),
        Part: [value.part_id],
    }


def _find_end(db, tenant_id, value: End):
    part_id = db.scalar(
        select(Claim.part_id).where(
            Claim.tenant_id == tenant_id, Claim.id == value.claim_id
        )
    )
    if part_id is None:
        raise NotFoundError("claim not found")
    return {
        Claim: [value.claim_id],
        Part: [part_id],
        Shelf: _shelves(db, tenant_id, part_id),
    }


def _claim(locked, value: Ask, now):
    shelf = locked.one(Shelf)
    if shelf is None or shelf.total - shelf.held < value.quantity:
        raise ConflictError("Not enough.", code="not_enough")
    shelf.held = shelf.held + value.quantity
    return [
        Claim(
            tenant_id=locked.tenant_id,
            part_id=value.part_id,
            ref=value.ref,
            quantity=value.quantity,
            status="held",
            made_by=locked.actor_id,
            made_at=now,
        )
    ]


def _claim_from_the_collection(locked, value: Ask, now):
    """As `_claim`, judging by the claims hanging from the shelf."""
    shelf = locked.one(Shelf)
    held = sum((c.quantity for c in shelf.claims if c.status == "held"), Decimal(0))
    if shelf.total - held < value.quantity:
        raise ConflictError("Not enough.", code="not_enough")
    return _claim(locked, value, now)


def _reaching(reach) -> Command:
    """`_claim`, after the rule has reached for something it was not given."""

    def rule(locked, value, now):
        shelf = locked.one(Shelf)
        reach(object_session(shelf), shelf)
        return _claim(locked, value, now)

    return replace(CLAIM, name="kittoy.reaching", rule=rule)


def _emptied(db, shelf_id) -> None:
    db.get(Shelf, shelf_id).total = Decimal(0)


def _find_end_of_any_tenant(db, tenant_id, value: End):
    """A lookup that forgot the tenant."""
    part_id = db.scalar(select(Claim.part_id).where(Claim.id == value.claim_id))
    return {
        Claim: [value.claim_id],
        Part: [part_id],
        Shelf: db.scalars(select(Shelf.id).where(Shelf.part_id == part_id)).all(),
    }


def _end(status: str):
    def rule(locked, value: End, now):
        claim, shelf = locked.one(Claim), locked.one(Shelf)
        shelf.held = shelf.held - claim.quantity
        claim.status, claim.ended_by, claim.ended_at = status, locked.actor_id, now
        return []

    return rule


_HELD = Equality(
    "held on a shelf is what its claims hold",
    f"SELECT s.id, s.held FROM {SCHEMA}.kt_shelves s "  # noqa: S608
    f"LEFT JOIN {SCHEMA}.kt_claims c ON c.tenant_id = s.tenant_id "
    "AND c.part_id = s.part_id AND c.status = 'held' "
    "GROUP BY s.id, s.held HAVING s.held <> coalesce(sum(c.quantity), 0)",
)
CLAIM = Command(
    name="kittoy.claim",
    module=MODULE,
    permission="kittoy.claim",
    action="kittoy.claim.made",
    record=Claim,
    find=_find_ask,
    rule=_claim,
    writes=(Shelf, Claim),
    stamp=lambda row: (row.made_by, row.made_at),
    effect=Effect(
        constraint="uq_kt_claim_live",
        identity=lambda v: {"ref": v.ref},
        content=lambda v: {"part_id": v.part_id, "quantity": v.quantity},
        live=("held",),
    ),
    equalities=(_HELD,),
)


def _ending(name: str, end: str) -> Command:
    return Command(
        name=name,
        module=MODULE,
        permission="kittoy.claim",
        action="kittoy.claim.ended",
        record=Claim,
        find=_find_end,
        rule=_end(end),
        writes=(Shelf, Claim),
        stamp=lambda row: (row.ended_by, row.ended_at),
        move=Move(
            record_id=lambda v: v.claim_id,
            end=end,
            from_states=("held",),
            refusals={"expired": "This claim has already expired."},
        ),
        equalities=(_HELD,),
    )


RELEASE = _ending("kittoy.release", "released")
EXPIRE = _ending("kittoy.expire", "expired")
BY_COLLECTION = replace(
    CLAIM, name="kittoy.claim_by_collection", rule=_claim_from_the_collection
)
CARELESS = replace(RELEASE, name="kittoy.careless", find=_find_end_of_any_tenant)
#: Writes a table it does not declare.
STRAY = replace(
    CLAIM,
    name="kittoy.stray",
    rule=lambda locked, value, now: [
        *_claim(locked, value, now),
        Note(tenant_id=locked.tenant_id),
    ],
)


def _claim_from_what_the_part_covers(locked, value: Ask, now):
    """Judged by rows read through the session, under the part's lock."""
    held = sum(
        locked.session().scalars(
            select(Claim.quantity).where(
                Claim.tenant_id == locked.tenant_id,
                Claim.part_id == value.part_id,
                Claim.status == "held",
            )
        ),
        Decimal(0),
    )
    if Decimal("10") - held < value.quantity:
        raise ConflictError("Not enough.", code="not_enough")
    return [
        Claim(
            tenant_id=locked.tenant_id,
            part_id=value.part_id,
            ref=value.ref,
            quantity=value.quantity,
            status="held",
            made_by=locked.actor_id,
            made_at=now,
        )
    ]


ROOTED = replace(
    CLAIM,
    name="kittoy.rooted",
    root=Part,
    find=lambda db, tenant_id, value: {Part: [value.part_id]},
    rule=_claim_from_what_the_part_covers,
    writes=(Claim,),
    equalities=(),
)


# ── The database ─────────────────────────────────────────────────────────────


def _url_for(base: str, database: str, user: str | None = None) -> str:
    head, _, _ = base.rpartition("/")
    if user is not None:
        scheme, _, rest = head.partition("://")
        head = f"{scheme}://{user}@{rest.rpartition('@')[2]}"
    return f"{head}/{database}"


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    superuser = os.getenv("TEST_MIGRATION_DATABASE_URL")
    if not superuser:
        pytest.skip("TEST_MIGRATION_DATABASE_URL not set: needs PostgreSQL")
    name = f"commands_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    admin_url = _url_for(superuser, name, "app_admin")
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        with setup.connect() as connection:
            for statement in (
                "ALTER SCHEMA public OWNER TO app_admin",
                f'GRANT CREATE ON DATABASE "{name}" TO app_admin',
                f'GRANT CONNECT ON DATABASE "{name}" TO app_user',
                "GRANT USAGE ON SCHEMA public TO app_user",
            ):
                connection.execute(text(statement))
        from alembic import command
        from alembic.config import Config

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{REPO_ROOT}/packages/dotmac-kernel/src/dotmac_kernel/migrations/versions "
            f"{REPO_ROOT}/alembic/versions",
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(config, "heads")
        with setup.connect() as connection:
            connection.execute(text(f"CREATE SCHEMA {SCHEMA}"))
            connection.execute(text(f"GRANT USAGE ON SCHEMA {SCHEMA} TO app_user"))
            Base.metadata.create_all(connection)
            connection.execute(
                text(
                    f"CREATE UNIQUE INDEX uq_kt_claim_live ON {SCHEMA}.kt_claims "
                    "(tenant_id, ref) WHERE status = 'held'"
                )
            )
            connection.execute(
                text(
                    f"ALTER TABLE {SCHEMA}.kt_shelves ADD FOREIGN KEY (part_id) "
                    f"REFERENCES {SCHEMA}.kt_parts (id)"
                )
            )
            connection.execute(
                text(f"GRANT ALL ON ALL TABLES IN SCHEMA {SCHEMA} TO app_user")
            )
            for table in _TABLES:
                connection.execute(
                    text(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
                )
                connection.execute(
                    text(
                        f"CREATE POLICY mine ON {SCHEMA}.{table} USING (tenant_id = "
                        "current_setting('app.current_tenant')::uuid)"
                    )
                )
        yield _url_for(superuser, name), _url_for(superuser, name, "app_user")
    finally:
        setup.dispose()
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


@dataclass
class World:
    actor: Actor
    owner: Any
    parts: tuple[uuid.UUID, uuid.UUID]

    def ask(self, ref="r1", quantity="4", part=0) -> Ask:
        return Ask(self.parts[part], ref, Decimal(quantity))

    def claim(self, ref="r1", quantity="4", part=0, key=None, command=CLAIM):
        return self.actor.run(
            command, self.ask(ref, quantity, part), key or _key(), _NOW
        )

    def end(self, claim_id, command=RELEASE, key=None):
        return self.actor.run(command, End(claim_id), key or _key(), _NOW)

    def shelf_of(self, part: int) -> uuid.UUID:
        with self.owner.connect() as connection:
            return connection.execute(
                select(Shelf.id).where(Shelf.part_id == self.parts[part])
            ).scalar_one()

    def total_of(self, part: int) -> Decimal:
        with self.owner.connect() as connection:
            return connection.execute(
                select(Shelf.total).where(Shelf.part_id == self.parts[part])
            ).scalar_one()

    def stranger_past_row_security(self) -> Actor:
        """Another tenant's person on a connection row security does not bind."""
        tenant_id = uuid.uuid4()
        with self.owner.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'S')"
                ),
                {"i": tenant_id, "s": f"s-{tenant_id.hex[:10]}"},
            )
        return replace(self.actor, tenant_id=tenant_id, engine=self.owner)

    def count(self, table: str) -> int:
        with self.owner.connect() as connection:
            return connection.execute(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                {"t": self.actor.tenant_id},
            ).scalar_one()


_NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


def _keeper(owner, tenant_id: uuid.UUID, name: str) -> uuid.UUID:
    """A person of the tenant who holds the role."""
    person = uuid.uuid4()
    with Session(owner) as db:
        role = db.scalars(
            select(Role).where(Role.tenant_id == tenant_id, Role.slug == "keeper")
        ).first()
        if role is None:
            role = Role(tenant_id=tenant_id, slug="keeper", name="Keeper")
            db.add(role)
        db.add(
            Party(
                id=person,
                tenant_id=tenant_id,
                party_type=PartyType.person,
                display_name=name,
            )
        )
        db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=person, role_id=role.id))
        db.commit()
    return person


def _key(value: str | None = None) -> Key:
    return Key("form", value or uuid.uuid4().hex)


@pytest.fixture
def world(database, monkeypatch) -> Iterator[Callable[[], World]]:
    owner_url, app_url = database
    owner = create_engine(owner_url)
    engine = create_engine(app_url)
    monkeypatch.setattr(commands, "_rank", lambda module: 900)
    install_audit_actions(AuditActionRegistry.from_manifests([MODULE]))
    catalogue = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([MODULE]))
    command_guard.guard([MODULE])

    def make() -> World:
        tenant_id = uuid.uuid4()
        parts = (uuid.uuid4(), uuid.uuid4())
        with owner.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'T')"
                ),
                {"i": tenant_id, "s": f"t-{tenant_id.hex[:10]}"},
            )
            for part in parts:
                connection.execute(
                    text(
                        f"INSERT INTO {SCHEMA}.kt_parts VALUES (:i, :t)"  # noqa: S608
                    ),
                    {"i": part, "t": tenant_id},
                )
                connection.execute(
                    Shelf.__table__.insert().values(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        part_id=part,
                        total=Decimal("10"),
                        held=Decimal("0"),
                    )
                )
        person = _keeper(owner, tenant_id, "keeper")
        actor = Actor(engine, tenant_id, str(person), frozenset({"kittoy.claim"}))
        return World(actor, owner, parts)

    try:
        yield make
    finally:
        install_permissions(catalogue)
        engine.dispose()
        owner.dispose()


def _code(outcome) -> str | None:
    return getattr(outcome.error, "code", None)


# ── The cases ────────────────────────────────────────────────────────────────


def two_releases_at_once(world: World) -> None:
    claim = world.claim().record_id
    one, two, waited = together(lambda: world.end(claim), lambda: world.end(claim))
    assert waited, "did not wait"
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]


def two_requests_for_one_line(world: World) -> None:
    one, two, waited = together(lambda: world.claim(), lambda: world.claim())
    assert waited, "did not wait"
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]
    assert two.result().record_id == one.result().record_id


def one_line_on_two_parts(world: World) -> None:
    one, two, waited = together(
        lambda: world.claim(part=0), lambda: world.claim(part=1), at="_wrote"
    )
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert _code(two) == "effect_differs", two


def two_expiry_runs(world: World) -> None:
    claim = world.claim().record_id
    one, two, _ = together(
        lambda: world.end(claim, EXPIRE), lambda: world.end(claim, EXPIRE)
    )
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]


def release_against_expiry(world: World) -> None:
    claim = world.claim().record_id
    one, two, waited = together(
        lambda: world.end(claim), lambda: world.end(claim, EXPIRE)
    )
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert _code(two) == "wrong_state", two


def a_rule_reaching_through_a_relation(world: World) -> None:
    """Even a collection the caller had loaded is not the rule's to read."""
    world.claim("a", "6")
    actor = world.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        shelf = db.scalars(select(Shelf).where(Shelf.part_id == world.parts[0])).one()
        loaded = list(shelf.claims)
        with pytest.raises(InvalidRequestError, match="lazy='raise'"):
            run_command(
                actor.context(db, _NOW), BY_COLLECTION, world.ask("b", "1"), _key()
            )
        # The caller's own reading is as it was.
        run_command(actor.context(db, _NOW), CLAIM, world.ask("c", "1"), _key())
        assert len(shelf.claims) == len(loaded) + 1


def a_rule_changing_a_row_nobody_locked(world: World) -> None:
    other = world.shelf_of(1)
    with pytest.raises(UnguardedWriteError, match="not locked"):
        world.claim(command=_reaching(lambda db, shelf: _emptied(db, other)))
    assert world.total_of(1) == Decimal("10")


def a_rule_writing_past_the_session(world: World) -> None:
    with pytest.raises(UnguardedWriteError, match="not locked"):
        world.claim(
            command=_reaching(
                lambda db, shelf: db.execute(update(Shelf).values(total=Decimal(99)))
            )
        )
    assert world.total_of(1) == Decimal("10")


def asking_as_somebody_else(world: World) -> None:
    actor = world.actor
    with pytest.raises(ForbiddenError, match="yourself"):
        with tenant_session(actor.engine, actor.tenant_id) as db:
            actor.sign_in(db)
            other = replace(
                actor, actor_id=str(_keeper(world.owner, actor.tenant_id, "Ann"))
            )
            run_command(other.context(db, _NOW), CLAIM, world.ask(), _key())


def with_nobody_signed_in(world: World) -> None:
    actor = world.actor
    with pytest.raises(ForbiddenError, match="signed in"):
        with tenant_session(actor.engine, actor.tenant_id) as db:
            run_command(actor.context(db, _NOW), CLAIM, world.ask(), _key())


def a_person_sending_a_job_key(world: World) -> None:
    with pytest.raises(ForbiddenError, match="job"):
        world.claim(key=Key("job", "nightly"))


def a_job_under_its_own_name(world: World) -> None:
    actor = replace(world.actor, actor_id="kittoy.sweep")
    with job_run("kittoy.sweep"):
        with tenant_session(actor.engine, actor.tenant_id) as db:
            run_command(
                actor.context(db, _NOW), CLAIM, world.ask(), Key("job", "run-1")
            )
    with world.owner.connect() as connection:
        assert connection.execute(
            text(
                "SELECT actor_type, actor_id FROM public.audit_events "
                "WHERE tenant_id = :t"
            ),
            {"t": actor.tenant_id},
        ).all() == [("system", "kittoy.sweep")]


def one_key_asked_twice_at_once(world: World) -> None:
    """The second finds the first's answer even when its own judging refuses:
    here as if the effect had ended before the second came to judge."""
    key = _key("twice")
    with planted(commands, "_before", lambda *_: None):
        one, two, waited = together(
            lambda: world.claim(quantity="6", key=key),
            lambda: world.claim(quantity="6", key=key),
        )
    assert waited, "did not wait"
    assert two.result().outcome == "repeat"
    assert two.result().record_id == one.result().record_id


def another_tenant_past_row_security(world: World) -> None:
    claim = world.claim().record_id
    stranger = world.stranger_past_row_security()
    # The stranger holds no right; the road's own reads are what is asked here.
    with planted(commands, "_permitted", lambda *_: True):
        with pytest.raises(ConflictError) as refused:
            stranger.run(CARELESS, End(claim), _key(), _NOW)
    assert refused.value.code == "record_changed"


def failure_after_each_write(world: World) -> None:
    for step in ("rule", "audit"):
        original = commands._wrote

        def fail(db, reached, step=step, original=original):
            original(db, reached)
            if reached == step:
                raise RuntimeError(step)

        with planted(commands, "_wrote", fail), pytest.raises(RuntimeError):
            world.claim()
        assert world.count(f"{SCHEMA}.kt_claims") == 0, step
        assert world.count("public.audit_events") == 0, step


def loaded_before_the_lock(world: World) -> None:
    claim = world.claim().record_id
    actor = world.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        seen = db.get(Claim, claim)
        assert seen is not None and seen.status == "held"
        world.end(claim)
        answer = run_command(actor.context(db, _NOW), RELEASE, End(claim), _key())
    assert answer.outcome == "already_done"


def two_lines_for_six_of_ten(world: World) -> None:
    one, two, _ = together(lambda: world.claim("a", "6"), lambda: world.claim("b", "6"))
    assert one.result().outcome == "done"
    assert _code(two) == "not_enough", two


def the_same_request_an_hour_later(world: World) -> None:
    key = _key("once")
    first = world.claim(key=key)
    later = world.actor.run(CLAIM, world.ask(), key, _NOW + timedelta(hours=1))
    assert (later.outcome, later.record_id) == ("repeat", first.record_id)


def a_row_added_to_the_part_meanwhile(world: World) -> None:
    added = uuid.uuid4()

    def add() -> None:
        with tenant_session(world.actor.engine, world.actor.tenant_id) as db:
            db.add(
                Shelf(
                    id=added,
                    tenant_id=world.actor.tenant_id,
                    part_id=world.parts[0],
                    total=Decimal("0"),
                    held=Decimal("0"),
                )
            )

    one, two, waited = together(lambda: world.claim(), add)
    one.result(), two.result()
    with world.owner.begin() as connection:
        connection.execute(Shelf.__table__.delete().where(Shelf.id == added))
    assert waited, "did not wait"


def the_same_key_after_releasing(world: World) -> None:
    key = _key("again")
    claim = world.claim(key=key).record_id
    world.end(claim)
    again = world.claim(key=key)
    assert (again.outcome, again.state) == ("repeat", "released")


def the_same_line_with_other_content(world: World) -> None:
    world.claim()
    for change in ({"quantity": "5"}, {"part": 1}):
        with pytest.raises(ConflictError) as refused:
            world.claim(**change)
        assert refused.value.code == "effect_differs"


def the_same_key_with_other_content(world: World) -> None:
    key = _key("one")
    world.claim(key=key)
    with pytest.raises(ConflictError) as refused:
        world.claim("r2", key=key)
    assert refused.value.code == "request_differs"


def a_table_the_command_did_not_declare(world: World) -> None:
    with pytest.raises(UnguardedWriteError):
        world.claim(command=STRAY)
    assert world.count(f"{SCHEMA}.kt_notes") == 0


def a_road_table_written_past_the_road(world: World) -> None:
    with pytest.raises(UnguardedWriteError):
        with tenant_session(world.actor.engine, world.actor.tenant_id) as db:
            db.execute(text(f"DELETE FROM {SCHEMA}.kt_claims"))  # noqa: S608


def a_second_live_row_with_the_code_check_off(world: World) -> None:
    first = world.claim()
    with planted(commands, "_before", lambda *_: None):
        second = world.claim()
    assert (second.outcome, second.record_id) == ("already_done", first.record_id)


def two_commands_whose_first_records_differ(world: World) -> None:
    claim = world.claim("a", "1").record_id
    one, two, _ = together(
        lambda: world.claim("b", "1"), lambda: world.end(claim), at="_took"
    )
    one.result(), two.result()


def a_record_that_moved(world: World) -> None:
    original = commands._took

    def add_a_shelf(db, model):
        original(db, model)
        if model is Part:
            db.execute(
                Shelf.__table__.insert().values(
                    id=uuid.uuid4(),
                    tenant_id=world.actor.tenant_id,
                    part_id=world.parts[0],
                    total=Decimal("0"),
                    held=Decimal("0"),
                )
            )

    with planted(commands, "_took", add_a_shelf):
        with pytest.raises(ConflictError) as refused:
            world.claim()
    assert refused.value.code == "record_changed"


def a_table_without_a_status(world: World) -> None:
    with pytest.raises(ModuleRegistryError, match="kt_notes"):
        _manifest(_MONEY[:-1])


def claiming_a_right_one_does_not_hold(world: World) -> None:
    """Signed in as themselves, without the role, and naming the permission."""
    actor = replace(world.actor, actor_id=str(uuid.uuid4()))
    assert "kittoy.claim" in actor.permissions
    with pytest.raises(ForbiddenError, match="right"):
        actor.run(CLAIM, world.ask(), _key(), _NOW)


def without_the_right(world: World) -> None:
    nobody = replace(world.actor, actor_id=str(uuid.uuid4()), permissions=frozenset())
    with pytest.raises(ForbiddenError, match="right"):
        nobody.run(CLAIM, world.ask(), _key())


def an_app_persons_own_rights(world: World) -> None:
    """A person from an app's own sign-in: their rights, not the caller's."""
    actor = replace(world.actor, actor_id=str(uuid.uuid4()))

    def ask(rights: set[str], ref: str) -> Any:
        person = SignedInPerson(
            id=uuid.UUID(actor.actor_id),
            tenant_id=actor.tenant_id,
            display_name="App person",
            email=None,
            audience="staff",
            permissions=frozenset(rights),
        )
        with tenant_session(actor.engine, actor.tenant_id) as db:
            set_audit_person(
                db,
                person_id=person.id,
                name=person.display_name,
                tenant_id=person.tenant_id,
                signed_in=person,
            )
            return run_command(
                actor.context(db, _NOW), CLAIM, world.ask(ref, "1"), _key()
            )

    with pytest.raises(ForbiddenError, match="right"):
        ask(set(), "a")
    assert ask({"kittoy.claim"}, "b").outcome == "done"


def a_job_without_the_right(world: World) -> None:
    actor = replace(world.actor, actor_id="kittoy.idle")
    with job_run("kittoy.idle"):
        with pytest.raises(ForbiddenError, match="right"):
            with tenant_session(actor.engine, actor.tenant_id) as db:
                run_command(
                    actor.context(db, _NOW), CLAIM, world.ask(), Key("job", "run-2")
                )


# ── The faults ───────────────────────────────────────────────────────────────


def _step(name: str, replacement: Any, target: Any = commands):
    return lambda database: planted(target, name, replacement)


def _no_lock(query):
    return query.execution_options(populate_existing=True)


def _weak_lock(query):
    return query.with_for_update(key_share=True).execution_options(
        populate_existing=True
    )


@contextmanager
def _no_unique_rule(database) -> Iterator[None]:
    engine = create_engine(database[0])
    index = f"{SCHEMA}.uq_kt_claim_live"
    with engine.begin() as connection:
        connection.execute(text(f"DROP INDEX {index}"))
    try:
        yield
    finally:
        with engine.begin() as connection:
            with planted(command_guard, "_allowed", lambda *_: None):
                connection.execute(
                    text(f"DELETE FROM {SCHEMA}.kt_claims")  # noqa: S608
                )
            connection.execute(
                text(
                    f"CREATE UNIQUE INDEX uq_kt_claim_live ON {SCHEMA}.kt_claims "
                    "(tenant_id, ref) WHERE status = 'held'"
                )
            )
        engine.dispose()


def _loading_lock(query):
    return query.with_for_update().execution_options(populate_existing=True)


def _raise_refusal(ctx, command, refusal, once):
    raise refusal


def _recorded_as_a_person(db, **line):
    write_audit_event(db, **{**line, "actor_type": "user"})


def _saved_halfway(db, step):
    db.commit()


@contextmanager
def _road_not_reading_again(database) -> Iterator[None]:
    """The first layer out: the road itself no longer reads the row again."""
    with planted(commands, "_forget", lambda db: db.flush()):
        with planted(commands, "_hold", lambda q: q.with_for_update()):
            yield


@contextmanager
def _listener_off() -> Iterator[None]:
    """The second layer out: the kernel's listener changes no read."""
    with planted(locked_reads, "_loaded", lambda statement: set()):
        yield


@contextmanager
def _not_read_again(database) -> Iterator[None]:
    """Both layers out: the road's own reading, and the listener under it."""
    with _road_not_reading_again(database):
        with _listener_off():
            yield


def _any_command(declared, table, status):
    if declared is None and status == "road":
        raise UnguardedWriteError(table[1])


_NOT_RAISED = pytest.fail.Exception


@dataclass(frozen=True)
class Fault:
    """A replaced step, and how the case must then fail."""

    plant: Callable[[tuple[str, str]], Any]
    raises: type[BaseException]
    saying: str


def _did_not_wait(plant) -> Fault:
    return Fault(plant, AssertionError, "did not wait")


def _not_refused(plant, refusal: str) -> Fault:
    return Fault(plant, _NOT_RAISED, f"DID NOT RAISE.*{refusal}")


_UNLOCKED = _did_not_wait(_step("_hold", _no_lock))
#: The second command went ahead and did it again.
_DONE_AGAIN = r"Outcome\(value=Answer\(outcome='done'"

CASES: list[tuple[Callable[[World], None], dict[str, Fault]]] = [
    (two_releases_at_once, {"judged without a lock": _UNLOCKED}),
    (two_requests_for_one_line, {"judged without a lock": _UNLOCKED}),
    (
        one_line_on_two_parts,
        {
            "no unique rule": _did_not_wait(_no_unique_rule),
            "clash not translated": Fault(
                _step("_clash", lambda *_: False), AssertionError, "UniqueViolation"
            ),
        },
    ),
    (
        two_expiry_runs,
        {
            "no state check": Fault(
                _step("_judge_state", lambda *_: False),
                AssertionError,
                r"\['done', 'done'\]",
            )
        },
    ),
    (
        release_against_expiry,
        {
            "judged without a lock": _UNLOCKED,
            "no state check": Fault(
                _step("_judge_state", lambda *_: False), AssertionError, _DONE_AGAIN
            ),
        },
    ),
    (
        failure_after_each_write,
        {
            "saved halfway": Fault(
                _step("_wrote", _saved_halfway), AssertionError, r"^rule\b"
            )
        },
    ),
    (
        loaded_before_the_lock,
        {
            "not read again": Fault(
                _not_read_again, AssertionError, "'done' == 'already_done'"
            )
        },
    ),
    (
        a_rule_reaching_through_a_relation,
        {
            "relations load": _not_refused(
                _step("_hold", _loading_lock), "InvalidRequestError"
            )
        },
    ),
    (
        a_rule_changing_a_row_nobody_locked,
        {
            "rows not checked": _not_refused(
                _step("_is_held", lambda *_: True, command_guard),
                "UnguardedWriteError",
            )
        },
    ),
    (
        a_rule_writing_past_the_session,
        {
            "statements not checked": _not_refused(
                _step("_by_the_session", lambda *_: True, command_guard),
                "UnguardedWriteError",
            )
        },
    ),
    (
        asking_as_somebody_else,
        {
            "caller believed": _not_refused(
                _step("_signed_in", lambda *_: "user"), "ForbiddenError"
            )
        },
    ),
    (
        with_nobody_signed_in,
        {
            "caller believed": _not_refused(
                _step("_signed_in", lambda *_: "user"), "ForbiddenError"
            )
        },
    ),
    (
        a_person_sending_a_job_key,
        {
            "kind of key not asked": _not_refused(
                _step("_signed_in", lambda *_: "user"), "ForbiddenError"
            )
        },
    ),
    (
        a_job_under_its_own_name,
        {
            "recorded as a person": Fault(
                _step("write_audit_event", _recorded_as_a_person),
                AssertionError,
                "'user'",
            )
        },
    ),
    (
        one_key_asked_twice_at_once,
        {
            "refusal is final": Fault(
                _step("_answered_already", _raise_refusal), ConflictError, "Not enough"
            )
        },
    ),
    (
        two_lines_for_six_of_ten,
        {
            "judged without a lock": Fault(
                _step("_hold", _no_lock), AssertionError, _DONE_AGAIN
            )
        },
    ),
    (
        the_same_request_an_hour_later,
        {
            "time in the fingerprint": Fault(
                _step("_fingerprint", lambda command, value, ctx: ctx.now.isoformat()),
                ConflictError,
                "already used for something else",
            )
        },
    ),
    (
        a_row_added_to_the_part_meanwhile,
        {"lighter lock": _did_not_wait(_step("_hold", _weak_lock))},
    ),
    (
        the_same_key_after_releasing,
        {
            "no state now": Fault(
                _step("_state_now", lambda *_: "held"),
                AssertionError,
                r"\('repeat', 'held'\)",
            )
        },
    ),
    (
        the_same_line_with_other_content,
        {
            "content not compared": _not_refused(
                _step("_differs", lambda *_: False), "ConflictError"
            )
        },
    ),
    (
        the_same_key_with_other_content,
        {
            "request not compared": _not_refused(
                _step("_fingerprint", lambda *_: None), "ConflictError"
            )
        },
    ),
    (
        a_table_the_command_did_not_declare,
        {
            "only asks whether a command runs": _not_refused(
                _step("_allowed", _any_command, command_guard), "UnguardedWriteError"
            )
        },
    ),
    (
        a_road_table_written_past_the_road,
        {
            "no guard": _not_refused(
                _step("_allowed", lambda *_: None, command_guard),
                "UnguardedWriteError",
            )
        },
    ),
    (
        a_second_live_row_with_the_code_check_off,
        {
            "no index": Fault(
                _no_unique_rule, AssertionError, r"(?s)\('done'.*\('already_don"
            )
        },
    ),
    (
        two_commands_whose_first_records_differ,
        {
            "order from the command": Fault(
                _step("_order", lambda _c, t: list(t)),
                OperationalError,
                "deadlock detected",
            )
        },
    ),
    (
        a_record_that_moved,
        {
            "not looked up again": _not_refused(
                _step("_changed", lambda *_: False), "ConflictError"
            )
        },
    ),
    (
        a_table_without_a_status,
        {
            "status check off": _not_refused(
                _step("_validate_money", lambda self: None, ModuleManifest),
                "ModuleRegistryError",
            )
        },
    ),
    (
        without_the_right,
        {
            "check left out": _not_refused(
                _step("_permitted", lambda *_: True), "ForbiddenError"
            )
        },
    ),
    (
        claiming_a_right_one_does_not_hold,
        {
            "caller's list believed": _not_refused(
                _step(
                    "_permitted",
                    lambda ctx, command, actor_type: ctx.can(command.permission),
                ),
                "ForbiddenError",
            )
        },
    ),
    (
        an_app_persons_own_rights,
        {
            "check left out": _not_refused(
                _step("_permitted", lambda *_: True), "ForbiddenError"
            )
        },
    ),
    (
        a_job_without_the_right,
        {
            "check left out": _not_refused(
                _step("_permitted", lambda *_: True), "ForbiddenError"
            )
        },
    ),
    (
        another_tenant_past_row_security,
        {
            "tenant not asked": _not_refused(
                _step("_mine", lambda *_: true()), "ConflictError"
            )
        },
    ),
]


@pytest.mark.parametrize("case", [c for c, _ in CASES], ids=lambda c: c.__name__)
def test_the_road(world, case) -> None:
    made = world()
    case(made)
    assert unequal(made.actor.engine, made.actor.tenant_id, CLAIM) == {}


@pytest.mark.parametrize(
    ("case", "fault"),
    [(case, fault) for case, faults in CASES for fault in faults.values()],
    ids=[f"{case.__name__}-{name}" for case, faults in CASES for name in faults],
)
def test_the_case_fails_with_its_fault(world, database, case, fault) -> None:
    made = world()
    with fault.plant(database):
        with pytest.raises(fault.raises, match=fault.saying):
            case(made)


def test_the_listener_alone_reads_the_row_again(world, database) -> None:
    """Two layers: the road's own reading (`_forget`, `_hold`) is taken out and
    the kernel's locked-read listener (`locked_reads`) stays on. The case that
    fails with both out passes with this one."""
    locked_reads.install_fresh_locked_reads()
    made = world()
    with _road_not_reading_again(database):
        loaded_before_the_lock(made)


def test_the_road_alone_reads_the_row_again(world) -> None:
    """Two layers: the listener is off and the road is intact. This turns red
    when the road (`_forget`, `_hold`) loses its own reading."""
    made = world()
    with _listener_off():
        loaded_before_the_lock(made)


@pytest.mark.parametrize(
    ("wrong", "saying"),
    [
        ({"effect": None}, "exactly one of"),
        (
            {"move": Move(record_id=lambda v: v, end="x", from_states=("held",))},
            "exactly one of",
        ),
        ({"name": "kittoy.unlisted"}, "does not list it"),
        ({"name": "other.claim"}, "starts with"),
        ({"action": "kittoy.claim.undeclared"}, "no audit action"),
        ({"record": Note}, "one it writes"),
        ({"writes": (Shelf,)}, "one it writes"),
        ({"writes": (Claim, Part)}, "'kt_parts', which is not a money table"),
        (
            {"module": _manifest(lock_order=("kt_parts", "kt_shelves"))},
            "'kt_claims', which has no place in lock_order",
        ),
    ],
    ids=[
        "neither effect nor move",
        "both",
        "name not in the manifest",
        "another module's name",
        "action not declared",
        "record not written",
        "writes without the record",
        "writes a reference table",
        "writes a table with no place in the lock order",
    ],
)
def test_a_command_declared_wrong_is_refused(wrong, saying) -> None:
    with pytest.raises(ModuleRegistryError, match=saying):
        replace(CLAIM, **wrong)


@pytest.mark.parametrize(
    ("wrong", "saying"),
    [
        ({"status": "open", "writers": ("x",)}, "state its kind"),
        ({"status": "open", "writers": ("x",), "kind": "stock"}, "state its kind"),
        ({"status": "open", "writers": ("x",), "kind": "reference"}, "state its kind"),
        (
            {"status": "reference", "reason": "names", "kind": "quantity"},
            "state its kind",
        ),
        ({"status": "reference", "kind": "reference"}, "reference with a reason"),
    ],
    ids=[
        "no kind",
        "a kind nobody knows",
        "reference kind on a written table",
        "a quantity called reference by status",
        "reference without a reason",
    ],
)
def test_a_table_states_its_kind(wrong, saying) -> None:
    with pytest.raises(ModuleRegistryError, match=saying):
        MoneyTable("kt_parts", **wrong)


def test_a_module_without_a_lock_rank_is_refused() -> None:
    with pytest.raises(RuntimeError, match="has no lock rank"):
        commands._rank(MODULE)


def test_another_tenants_record_is_not_found(world) -> None:
    mine, theirs = world(), world()
    claim = mine.claim().record_id
    with pytest.raises(NotFoundError):
        theirs.end(claim)


# ── The database's own refusal (kernel 0052) ────────────────────────────────


def _as_the_app(database, tenant_id, statement: str, **values) -> None:
    engine = create_engine(database[1])
    try:
        with engine.begin() as connection:
            connection.execute(
                text("SELECT set_config('app.current_tenant', :t, true)"),
                {"t": str(tenant_id)},
            )
            connection.execute(text(statement), values)
    finally:
        engine.dispose()


_CLAIMS = f"{SCHEMA}.kt_claims"
_UPSERT = (
    f"INSERT INTO {_CLAIMS} SELECT * FROM {_CLAIMS} "  # noqa: S608
    "ON CONFLICT (id) DO UPDATE SET quantity = 9"
)
_PAST_THE_ROAD = {
    "update": f"UPDATE {_CLAIMS} SET quantity = 9",  # noqa: S608
    "insert": f"INSERT INTO {_CLAIMS} SELECT * FROM {_CLAIMS}",  # noqa: S608
    "insert updating on conflict": _UPSERT,
}


@pytest.fixture
def closed(database) -> Iterator[None]:
    """`kt_claims` as a module migration closes it: owned by the migration role,
    with the trigger, and no delete for the app. Taken off again, so that the
    cases above still prove the hook alone."""
    owner = create_engine(database[0])
    with owner.begin() as connection:
        before = connection.scalar(text("SELECT current_user"))
        for statement in (
            f"GRANT USAGE ON SCHEMA {SCHEMA} TO app_admin, platform_api",
            f"ALTER TABLE {_CLAIMS} OWNER TO app_admin",
            f"GRANT SELECT, UPDATE ON {_CLAIMS} TO platform_api",
            *road_table_statements(SCHEMA, "kt_claims"),
        ):
            connection.execute(text(statement))
    try:
        yield
    finally:
        with owner.begin() as connection:
            for statement in (
                f"DROP TRIGGER IF EXISTS road_only ON {_CLAIMS}",
                f"DROP TRIGGER road_only_truncate ON {_CLAIMS}",
                f'ALTER TABLE {_CLAIMS} OWNER TO "{before}"',
                f"REVOKE ALL ON {_CLAIMS} FROM platform_api",
                f"GRANT DELETE, TRUNCATE ON {_CLAIMS} TO app_user",
            ):
                connection.execute(text(statement))
        owner.dispose()


def test_the_commands_write_a_closed_table(world, closed) -> None:
    mine = world()
    claim = mine.claim().record_id
    assert mine.end(claim).outcome == "done"


@pytest.fixture
def hook_off(monkeypatch) -> None:
    """Only the database is left to refuse."""
    monkeypatch.setattr(command_guard, "_allowed", lambda *a: None)


@pytest.mark.parametrize("statement", _PAST_THE_ROAD.values(), ids=_PAST_THE_ROAD)
def test_the_database_refuses_sql_by_hand(
    statement, world, database, closed, hook_off
) -> None:
    mine = world()
    mine.claim()
    with pytest.raises(ProgrammingError, match="through its commands only"):
        _as_the_app(database, mine.actor.tenant_id, statement)


def test_the_database_refuses_a_delete_and_a_cascade(
    world, database, closed, hook_off
) -> None:
    mine = world()
    mine.claim()
    with pytest.raises(ProgrammingError, match="permission denied"):
        _as_the_app(
            database,
            mine.actor.tenant_id,
            f"DELETE FROM {_CLAIMS}",  # noqa: S608
        )
    with mine.owner.begin() as connection:
        connection.execute(
            text(
                f"ALTER TABLE {_CLAIMS} ADD CONSTRAINT kt_cascade FOREIGN KEY "
                f"(part_id) REFERENCES {SCHEMA}.kt_parts (id) ON DELETE CASCADE"
            )
        )
        connection.execute(
            text(
                f"ALTER TABLE {SCHEMA}.kt_shelves DROP CONSTRAINT "
                "kt_shelves_part_id_fkey"
            )
        )
    try:
        with pytest.raises(ProgrammingError, match="through its commands only"):
            _as_the_app(
                database,
                mine.actor.tenant_id,
                f"DELETE FROM {SCHEMA}.kt_parts WHERE id = :i",  # noqa: S608
                i=mine.parts[0],
            )
    finally:
        with mine.owner.begin() as connection:
            connection.execute(
                text(f"ALTER TABLE {_CLAIMS} DROP CONSTRAINT kt_cascade")
            )
            connection.execute(
                text(
                    f"ALTER TABLE {SCHEMA}.kt_shelves ADD FOREIGN KEY (part_id) "
                    f"REFERENCES {SCHEMA}.kt_parts (id)"
                )
            )


def test_a_write_after_the_command_is_refused(world, closed, hook_off) -> None:
    mine = world()
    actor = mine.actor
    with pytest.raises(ProgrammingError, match="through its commands only"):
        with tenant_session(actor.engine, actor.tenant_id) as db:
            actor.sign_in(db)
            run_command(actor.context(db, _NOW), CLAIM, mine.ask(), _key())
            db.execute(update(Claim).values(quantity=Decimal(9)))


def test_without_the_trigger_the_same_write_is_saved(
    world, database, closed, hook_off
) -> None:
    """The planted fault of the three cases above."""
    mine = world()
    mine.claim()
    with mine.owner.begin() as connection:
        connection.execute(text(f"DROP TRIGGER road_only ON {_CLAIMS}"))
    try:
        _as_the_app(database, mine.actor.tenant_id, _PAST_THE_ROAD["update"])
    finally:
        with mine.owner.begin() as connection:
            connection.execute(text(road_table_statements(SCHEMA, "kt_claims")[0]))


def test_the_migration_role_writes_and_no_other_login(
    world, database, closed, hook_off
) -> None:
    mine = world()
    mine.claim()
    step = f"UPDATE {_CLAIMS} SET quantity = quantity"  # noqa: S608
    for user, passes in (("app_admin", True), ("platform_api", False)):
        engine = create_engine(_url_for(database[0], database[0].rsplit("/")[-1], user))
        try:
            with engine.begin() as connection:
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :t, true)"),
                    {"t": str(mine.actor.tenant_id)},
                )
                if passes:
                    connection.execute(text(step))
                    continue
                with pytest.raises(ProgrammingError, match="commands only"):
                    connection.execute(text(step))
        finally:
            engine.dispose()


def test_the_migration_entry_point_installs_no_guard(database) -> None:
    """A data step of a migration on a road table is not refused by the hook."""
    program = (
        "from alembic import command; from alembic.config import Config\n"
        "from dotmac_kernel import command_guard\n"
        "from sqlalchemy import event; from sqlalchemy.engine import Engine\n"
        "c = Config('alembic.ini')\n"
        "command.upgrade(c, 'heads')\n"
        "assert not command_guard._money\n"
        "assert not event.contains(Engine, 'before_cursor_execute', "
        "command_guard._check)\n"
        "print('unguarded')\n"
    )
    admin = database[0].rsplit("/", 1)[0].split("//")[1].rpartition("@")[2]
    scheme = database[0].split("//")[0]
    name = database[0].rsplit("/", 1)[1]
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", program],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "MIGRATION_DATABASE_URL": f"{scheme}//app_admin@{admin}/{name}",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert "unguarded" in done.stdout


# ── Two commands in one save ────────────────────────────────────────────────


def _two_releases(world: World, claims, *, together_: bool):
    actor = world.actor

    def work(order):
        def run() -> None:
            with tenant_session(actor.engine, actor.tenant_id) as db:
                actor.sign_in(db)
                calls = [(RELEASE, End(claim), _key()) for claim in order]
                if together_:
                    run_together(actor.context(db, _NOW), calls)
                    return
                for call in calls:
                    run_command(actor.context(db, _NOW), *call)

        return run

    return work(claims), work(claims[::-1])


def _claim_on_both_parts(world: World):
    return (
        world.claim("a", part=0).record_id,
        world.claim("b", part=1).record_id,
    )


def test_two_saves_in_opposite_order_do_not_deadlock(world) -> None:
    mine = world()
    claims = _claim_on_both_parts(mine)
    one, two, waited = together(*_two_releases(mine, claims, together_=True))
    assert waited, "did not wait"
    assert one.error is None and two.error is None, (one.error, two.error)
    assert unequal(mine.actor.engine, mine.actor.tenant_id, RELEASE) == {}


def test_without_the_one_order_they_deadlock(world, monkeypatch) -> None:
    """The planted fault: each command locks as it comes."""
    monkeypatch.setattr(commands, "_in_order", lambda db, targets, **_: None)
    mine = world()
    claims = _claim_on_both_parts(mine)
    first, second = _two_releases(mine, claims, together_=False)
    one, two, _ = together(first, second, at="_wrote")
    errors = [e for e in (one.error, two.error) if e is not None]
    assert errors and "deadlock" in str(errors[0]), errors


def test_a_second_command_needing_new_locks_is_refused(world) -> None:
    mine = world()
    claims = _claim_on_both_parts(mine)
    first, _ = _two_releases(mine, claims, together_=False)
    with pytest.raises(LockOrderError, match="run_together"):
        first()
    assert unequal(mine.actor.engine, mine.actor.tenant_id, RELEASE) == {}


def test_a_second_command_on_rows_already_locked_runs(world) -> None:
    mine = world()
    claim = mine.claim().record_id
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        for _ in range(2):
            run_command(actor.context(db, _NOW), RELEASE, End(claim), _key())


# ── What a `then` runs is named beforehand ─


@pytest.mark.parametrize("together_", [False, True])
def test_a_command_in_then_that_nobody_named_is_a_fault(world, together_) -> None:
    mine = world()
    one, two = _claim_on_both_parts(mine)
    before = replace(RELEASE, then=True)
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        ctx = actor.context(db, _NOW)

        def then() -> None:
            run_command(ctx, RELEASE, End(two), _key())

        with pytest.raises(LockOrderError):
            if together_:
                run_together(ctx, [commands.Call(before, End(one), _key(), then)])
            else:
                run_command(ctx, before, End(one), _key(), then=then)


def test_a_command_named_first_runs_in_then(world) -> None:
    mine = world()
    one, two = _claim_on_both_parts(mine)
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        ctx = actor.context(db, _NOW)
        answer = run_command(
            ctx,
            replace(RELEASE, then=True),
            End(one),
            _key(),
            first=[(RELEASE, End(two))],
            then=lambda: run_command(ctx, RELEASE, End(two), _key()),
        )
    assert answer.outcome == "done"


# ── All of them, or none ─


def _two_of_six(mine: World) -> list:
    return [(CLAIM, mine.ask(ref, "6"), _key()) for ref in ("a", "b")]


def test_a_refused_one_leaves_none_of_them_saved(world) -> None:
    mine = world()
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        with pytest.raises(ConflictError, match="Not enough"):
            run_together(actor.context(db, _NOW), _two_of_six(mine))
        after = [_set_now(db, name) for name, _ in commands._LIMITS[:2]]
        # The caller goes on and saves; nothing of the two is held or kept.
        run_command(actor.context(db, _NOW), CLAIM, mine.ask("c", "2"), _key())
    assert after == ["0", "0"]
    assert mine.total_of(0) == Decimal("10")
    assert mine.count(f"{SCHEMA}.kt_claims") == 1


def test_a_record_that_is_not_there_puts_the_limits_back(world) -> None:
    mine = world()
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        with pytest.raises(NotFoundError):
            run_together(
                actor.context(db, _NOW), [(RELEASE, End(uuid.uuid4()), _key())]
            )
        assert [_set_now(db, n) for n, _ in commands._LIMITS[:2]] == ["0", "0"]


def test_waiting_in_the_lock_step_is_busy_too(world, monkeypatch) -> None:
    mine = world()
    claim = mine.claim().record_id
    _short(monkeypatch, lock_wait_seconds=1)
    actor = mine.actor
    with mine.owner.connect() as holder:
        held = holder.begin()
        holder.execute(text(f"SELECT 1 FROM {_CLAIMS} FOR UPDATE"))  # noqa: S608
        with tenant_session(actor.engine, actor.tenant_id) as db:
            actor.sign_in(db)
            with pytest.raises(ConflictError) as said:
                run_together(actor.context(db, _NOW), [(RELEASE, End(claim), _key())])
        held.rollback()
    assert said.value.code == "busy"


def test_a_record_made_in_this_save_can_be_moved_in_it(world) -> None:
    mine = world()
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        made = run_command(actor.context(db, _NOW), CLAIM, mine.ask(), _key())
        moved = run_command(
            actor.context(db, _NOW), RELEASE, End(made.record_id), _key()
        )
    assert moved.outcome == "done"


def test_a_commands_line_stands_on_its_records_page(world) -> None:
    mine = world()
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        made = run_command(actor.context(db, _NOW), CLAIM, mine.ask(), _key())
        under = db.scalars(
            text(
                "SELECT entity_type FROM public.audit_events "
                "WHERE action = 'kittoy.claim.made' AND entity_id = :i"
            ),
            {"i": str(made.record_id)},
        ).all()
    # the record's History section asks the full table name
    assert set(under) == {f"{SCHEMA}.kt_claims"}


def test_the_trigger_function_looks_in_no_schema_a_login_can_write(world) -> None:
    mine = world()
    with mine.owner.connect() as connection:
        config = connection.execute(
            text("SELECT proconfig FROM pg_proc WHERE proname = 'dotmac_road_only'")
        ).scalar_one()
    assert config == ["search_path=pg_catalog, pg_temp"]


# ── One number, one request ─────────────────────────────────────────────────


def test_four_and_four_point_zero_are_one_request(world) -> None:
    mine = world()
    key = _key()
    assert mine.claim(quantity="4", key=key).outcome == "done"
    assert mine.claim(quantity="4.00", key=key).outcome == "repeat"
    whole = replace(mine.ask(), quantity=4)
    assert mine.actor.run(CLAIM, whole, key, _NOW).outcome == "repeat"


# ── Platform tables, lock rank, a run's rights ──────────────────────────────


@pytest.mark.parametrize(
    ("money", "order"),
    [
        (MoneyTable("platform_kt", "road", kind="money"), _LOCK_ORDER),
        (
            MoneyTable("platform_kt", "open", writers=("x",), kind="money"),
            (*_LOCK_ORDER, "platform_kt"),
        ),
    ],
    ids=["a road table", "a place in the lock order"],
)
def test_a_platform_table_is_never_on_the_road(money, order) -> None:
    with pytest.raises(ModuleRegistryError, match="without tenant_id"):
        replace(
            MODULE,
            money_tables=(*_MONEY, money),
            lock_order=order,
            platform_tables=("platform_kt",),
        )


def test_commands_without_a_lock_rank_stop_the_start() -> None:
    with pytest.raises(ModuleRegistryError, match="kittoy.*no lock rank"):
        ModuleRegistry([replace(MODULE, jobs=())])


def test_one_name_with_two_rights_stops_the_start() -> None:
    declaring = SimpleNamespace(
        name="kittoy",
        permissions=MODULE.permissions,
        jobs=MODULE.jobs,
        tasks=(SimpleNamespace(code="sweep", permissions=()),),
    )
    with pytest.raises(DuplicatePermissionError, match="kittoy.sweep"):
        PermissionCatalogue.from_manifests([declaring])


@pytest.mark.parametrize(
    ("outer", "asks"),
    [(job_actor, "kittoy.sweep"), (job_run, "kittoy.sweep")],
    ids=["a name taken only to record by", "inside another run"],
)
def test_a_run_cannot_take_another_jobs_rights(outer, asks, world) -> None:
    mine = world()
    actor = replace(mine.actor, actor_id=asks)
    with outer("kittoy.idle" if outer is job_run else asks):
        inner = job_actor if outer is job_actor else job_run
        with inner(asks):
            with pytest.raises(ForbiddenError, match="right"):
                with tenant_session(actor.engine, actor.tenant_id) as db:
                    run_command(
                        actor.context(db, _NOW), CLAIM, mine.ask(), Key("job", "r")
                    )


# ── How long a command may hold the others up ───────────────────────────────


def _short(monkeypatch, **seconds: int) -> None:
    real = commands._seconds
    monkeypatch.setattr(
        commands, "_seconds", lambda ctx, spec: seconds.get(spec.key, real(ctx, spec))
    )


def _set_now(db, name: str) -> str:
    return db.scalar(text("SELECT current_setting(:n)"), {"n": name})


def test_the_limits_hold_during_the_command_and_idle_stays(world, monkeypatch) -> None:
    mine = world()
    claim = mine.claim().record_id
    actor, seen = mine.actor, {}
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        original = commands._locked

        def look(session) -> None:
            for name, _ in commands._LIMITS:
                seen[name] = _set_now(session, name)
            original(session)

        monkeypatch.setattr(commands, "_locked", look)
        run_command(actor.context(db, _NOW), RELEASE, End(claim), _key())
        after = [_set_now(db, name) for name, _ in commands._LIMITS]
    assert list(seen.values()) == ["5s", "30s", "1min"]
    assert after == ["0", "0", "1min"]


def test_a_shorter_limit_already_set_is_kept(world) -> None:
    mine = world()
    actor = mine.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        db.execute(text("SET LOCAL statement_timeout = '2s'"))
        run_command(actor.context(db, _NOW), CLAIM, mine.ask(), _key())
        assert _set_now(db, "statement_timeout") == "2s"


def test_a_command_gives_up_waiting_for_a_held_record(world, monkeypatch) -> None:
    mine = world()
    claim = mine.claim().record_id
    _short(monkeypatch, lock_wait_seconds=1)
    with mine.owner.connect() as holder:
        held = holder.begin()
        holder.execute(text(f"SELECT 1 FROM {_CLAIMS} FOR UPDATE"))  # noqa: S608
        with pytest.raises(ConflictError, match="Try again") as said:
            mine.end(claim)
        assert said.value.code == "busy"
        assert "lock timeout" in str(said.value.__cause__)
        held.rollback()
    assert mine.end(claim).outcome == "done"


def test_a_caller_stopped_while_holding_records_is_ended(world, monkeypatch) -> None:
    mine = world()
    claim = mine.claim().record_id
    _short(monkeypatch, idle_seconds=1)
    actor = mine.actor
    with pytest.raises(DBAPIError, match="idle-in-transaction"):
        with tenant_session(actor.engine, actor.tenant_id) as db:
            actor.sign_in(db)
            run_command(actor.context(db, _NOW), RELEASE, End(claim), _key())
            time.sleep(2.5)  # stopped before it saved
            db.execute(text("SELECT 1"))
    # Nothing was saved and nothing is held.
    assert mine.end(claim).outcome == "done"


def test_a_rooted_rule_reads_after_the_one_before_it(world) -> None:
    mine = world()
    one, two, waited = together(
        lambda: mine.claim("a", "6", command=ROOTED),
        lambda: mine.claim("b", "6", command=ROOTED),
    )
    assert waited
    assert one.result().outcome == "done"
    assert _code(two) == "not_enough"


def test_only_a_rooted_command_reads_through_the_session() -> None:
    with pytest.raises(RuntimeError, match="root"):
        commands.Locked({}, "a", uuid.uuid4()).session()


def test_every_writer_of_a_rooted_table_names_the_same_root() -> None:
    assert commands.root_problems([ROOTED]) == []
    assert commands.root_problems([ROOTED, CLAIM]) == [
        "kittoy.claim writes Claim without its one root"
    ]


def test_a_root_is_first_in_the_lock_order() -> None:
    with pytest.raises(ModuleRegistryError, match="root"):
        replace(ROOTED, root=Shelf)


def test_a_booking_line_names_an_account_or_a_role() -> None:
    assert Line(role="receivable", debit=Decimal("1")).account_id is None
    with pytest.raises(ValueError, match="account or a role"):
        Line(debit=Decimal("1"))
    with pytest.raises(ValueError, match="account or a role"):
        Line(uuid.uuid4(), role="receivable", debit=Decimal("1"))


def test_further_documents_are_booked_in_the_same_save(world) -> None:
    mine = world()
    booked: list[tuple[str, uuid.UUID]] = []

    class Books:
        def book(self, db, *, kind, document_id, **_):
            booked.append((kind, document_id))
            return "entry"

        def booked(self, db, **_):
            return "entry"

    def entry(locked, value, record):
        return Entry(
            _NOW.date(),
            "NGN",
            (
                Line(role="receivable", debit=record.quantity),
                Line(role="revenue", credit=record.quantity),
            ),
        )

    other = SimpleNamespace(id=uuid.uuid4(), quantity=Decimal("1"))
    both = replace(
        ROOTED,
        booking=Booking("claim", entry),
        more_bookings=(Booking("note", entry, of=lambda *_: [other]),),
    )
    bind_ledger(Books())
    try:
        answer = mine.claim(command=both)
    finally:
        bind_ledger(None)
    assert booked == [("claim", answer.record_id), ("note", other.id)]
