"""Reserve, cancel and expire on two PostgreSQL connections, as ``app_user``.

Every case ends with both equalities: reserved on a balance, and on a lot
balance, is what the reservations holding stock still hold. A case with a fault
also runs with one step of the road replaced, and must then fail in the named
way.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest import mock

import pytest
from dotmac_inventory import (
    CANCEL_RESERVATION,
    EXPIRE_RESERVATION,
    RESERVE_STOCK,
    InsufficientStock,
    InventoryError,
    InventoryNotFound,
    ReservationCancel,
    ReservationCreate,
    ReservationExpire,
    due_reservations,
    module,
)
from dotmac_inventory.contracts import DocumentKind
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    StockBalance,
    StockDocument,
    StockDocumentLine,
    StockPostingAccounts,
    StockReservation,
    Warehouse,
)
from dotmac_kernel import command_guard, commands, locked_reads
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.command_guard import UnguardedWriteError
from dotmac_kernel.commands import Answer, Command, Key, run_command
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.testing.commands import (
    Actor,
    planted,
    tenant_session,
    together,
    unequal,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from tests.test_inventory_isolation import build_inventory_database

_NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
_RIGHT = "inventory.reservation.manage"
#: The app's own job that expires reservations, naming the right it acts with.
_APP = ModuleManifest(
    code="stockapp",
    version="1",
    short_code="stockapp",
    migration_prefix="sa",
    migration_branch="stockapp",
    jobs=(
        JobSpec(
            code="expire",
            handler="stockapp.jobs:expire",
            plane="tenant",
            interval_seconds=60,
            permissions=(_RIGHT,),
        ),
    ),
)


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    yield from build_inventory_database()


@pytest.fixture
def world(database) -> Iterator[Callable[[], World]]:
    admin = create_engine(database[0])
    engine = create_engine(database[1])
    catalogue = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([module, _APP]))
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    command_guard.guard([module])
    try:
        yield lambda: _make(admin, engine)
    finally:
        install_permissions(catalogue)
        engine.dispose()
        admin.dispose()


def _make(admin: Any, engine: Any) -> World:
    """A tenant with 10 of a plain item and 10 of a lot-tracked one."""
    tenant_id, person = uuid.uuid4(), uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'T')"),
            {"i": tenant_id, "s": f"t-{tenant_id.hex[:10]}"},
        )
    with Session(admin) as db:
        role = Role(tenant_id=tenant_id, slug="admin", name="Admin")
        db.add(role)
        db.add(
            Party(
                id=person,
                tenant_id=tenant_id,
                party_type=PartyType.person,
                display_name="Storekeeper",
            )
        )
        db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=person, role_id=role.id))
        db.commit()
    actor = Actor(engine, tenant_id, str(person), frozenset())
    with tenant_session(engine, tenant_id) as db:
        actor.sign_in(db)
        warehouse = Warehouse(tenant_id=tenant_id, code="A", name="Store")
        items = [
            Item(
                tenant_id=tenant_id,
                sku=sku,
                name=sku,
                base_uom="each",
                currency_code="NGN",
                track_lots=lots,
            )
            for sku, lots in (("PLAIN", False), ("SECOND", False), ("LOTTED", True))
        ]
        db.add_all(
            [
                warehouse,
                *items,
                StockPostingAccounts(tenant_id=tenant_id, name="None", books=False),
            ]
        )
        db.flush()
        store, plain, second, lotted = warehouse.id, *(x.id for x in items)
    made = World(actor, admin, store, plain, second, lotted, uuid.UUID(int=0))
    made.receive(plain, store)
    made.receive(lotted, store, lot_code="L1")
    with tenant_session(engine, tenant_id) as db:
        made.lot = db.scalar(select(Lot.id).where(Lot.item_id == lotted))
    return made


def _key(value: str | None = None) -> Key:
    return Key("form", value or uuid.uuid4().hex)


@dataclass
class World:
    actor: Actor
    admin: Any
    warehouse: uuid.UUID
    plain: uuid.UUID
    second: uuid.UUID
    lotted: uuid.UUID
    lot: uuid.UUID

    def line(self, ref="line-1", quantity="4", **other) -> ReservationCreate:
        values = {
            "item_id": self.plain,
            "warehouse_id": self.warehouse,
            "quantity": Decimal(quantity),
            "reservation_ref": ref,
            **other,
        }
        return ReservationCreate(**values)

    def document(
        self,
        db: Session,
        kind: DocumentKind,
        item: uuid.UUID,
        quantity: str,
        **said: Any,
    ) -> None:
        """A stock document of one line, made and booked."""
        self.actor.sign_in(db)
        ctx = self.actor.context(db, _NOW)
        line = {"item": item, "quantity": Decimal(quantity)}
        for name in (
            "unit_cost",
            "currency_code",
            "lot_code",
            "reservation",
            "serial_numbers",
        ):
            if name in said:
                line[name] = said.pop(name)
        document = StockDocument(
            id=uuid.uuid4(),
            tenant_id=self.actor.tenant_id,
            number=f"SM-{uuid.uuid4().hex[:10]}",
            movement=kind,
            happened_on=_NOW.date(),
            **said,
        )
        db.add(document)
        db.flush()
        db.add(
            StockDocumentLine(
                tenant_id=self.actor.tenant_id,
                document=document.id,
                line=1,
                **line,
            )
        )
        db.flush()
        carry_out(
            ctx, StockDocument, "book", document.id, key=Key("form", uuid.uuid4().hex)
        )

    def receive(self, item: uuid.UUID, store: uuid.UUID, **said: Any) -> None:
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.document(
                db,
                DocumentKind.RECEIPT,
                item,
                "10",
                to_warehouse=store,
                unit_cost=Decimal(5),
                currency_code="NGN",
                **said,
            )

    def warehouse_of_their_own(self) -> uuid.UUID:
        """A second store holding the second item, so two lines share no record."""
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            store = Warehouse(
                tenant_id=self.actor.tenant_id, code="B", name="Other store"
            )
            db.add(store)
            db.flush()
            found = store.id
        self.receive(self.second, found)
        return found

    def reserve(self, ref="line-1", quantity="4", key=None, **other) -> Answer:
        return self.actor.run(
            RESERVE_STOCK, self.line(ref, quantity, **other), key or _key(), _NOW
        )

    def cancel(self, reservation, key=None, now=_NOW) -> Answer:
        return self.actor.run(
            CANCEL_RESERVATION,
            ReservationCancel(reservation, "work cancelled"),
            key or _key(),
            now,
        )

    def expire(self, reservation, key=None, now=_NOW) -> Answer:
        return self.actor.run(
            EXPIRE_RESERVATION, ReservationExpire(reservation), key or _key(), now
        )

    def due(self) -> uuid.UUID:
        """A reservation whose time has passed."""
        return self.reserve(expires_at=_NOW - timedelta(hours=1)).record_id

    def issue(self, reservation, quantity="4") -> None:
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.issue_on(db, reservation, quantity)

    def issue_on(self, db: Session, reservation, quantity="4") -> None:
        self.document(
            db,
            DocumentKind.ISSUE,
            self.plain,
            quantity,
            from_warehouse=self.warehouse,
            reservation=str(reservation),
        )

    def read(self, model, *where) -> Any:
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            row = db.scalars(select(model).where(*where)).one()
            db.expunge(row)
            return row

    def balance(self) -> StockBalance:
        return self.read(StockBalance, StockBalance.item_id == self.plain)

    def reservation(self, row_id) -> StockReservation:
        return self.read(StockReservation, StockReservation.id == row_id)

    def count(self, table: str) -> int:
        with self.admin.connect() as connection:
            return connection.execute(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                {"t": self.actor.tenant_id},
            ).scalar_one()


def _code(outcome) -> str | None:
    return getattr(outcome.error, "code", None)


# ── The cases ────────────────────────────────────────────────────────────────


def two_cancels_at_once(world: World) -> None:
    row = world.reserve().record_id
    one, two, waited = together(lambda: world.cancel(row), lambda: world.cancel(row))
    assert waited, "did not wait"
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]


def two_requests_for_one_line(world: World) -> None:
    one, two, waited = together(world.reserve, world.reserve)
    assert waited, "did not wait"
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]
    assert two.result().record_id == one.result().record_id


def one_line_on_two_items(world: World) -> None:
    """No record to lock in common: the database has the say."""
    other = world.warehouse_of_their_own()
    one, two, waited = together(
        world.reserve,
        lambda: world.reserve(item_id=world.second, warehouse_id=other),
        at="_wrote",
    )
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert _code(two) == "effect_differs", two


def two_expiry_runs(world: World) -> None:
    world.due()
    with tenant_session(world.actor.engine, world.actor.tenant_id) as db:
        (row,) = due_reservations(db, tenant_id=world.actor.tenant_id, at=_NOW)
    one, two, _ = together(lambda: world.expire(row), lambda: world.expire(row))
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]


def failure_after_each_write(world: World) -> None:
    for step in ("rule", "audit"):
        original = commands._wrote

        def fail(db, reached, step=step, original=original):
            original(db, reached)
            if reached == step:
                raise RuntimeError(step)

        with planted(commands, "_wrote", fail), pytest.raises(RuntimeError):
            world.reserve()
        assert world.count("mod_inventory.stock_reservations") == 0, step
        assert world.count("public.audit_events") == 0, step
        assert world.balance().quantity_reserved == 0, step


def cancel_against_expiry(world: World) -> None:
    row = world.due()
    one, two, waited = together(lambda: world.cancel(row), lambda: world.expire(row))
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert _code(two) == "wrong_state", two


def cancel_against_issue(world: World) -> None:
    """Today's issue takes the item first; so must a command."""
    row = world.reserve().record_id
    one, two, waited = together(
        lambda: world.cancel(row), lambda: world.issue(row), at="_took"
    )
    victims = [
        side
        for side in (one, two)
        if isinstance(side.error, OperationalError)
        and "deadlock detected" in str(side.error)
    ]
    if victims:
        _one_victim_one_winner(world, row, one, two, victims)
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert isinstance(two.error, InventoryError), two


def _one_victim_one_winner(world: World, row, cancel, issue, victims) -> None:
    """PostgreSQL picks the victim: either side. The other one's work stands."""
    assert len(victims) == 1, victims
    winner = issue if victims[0] is cancel else cancel
    assert winner.error is None, winner
    held = world.balance()
    expected = (10, 0, "cancelled") if winner is cancel else (6, 0, "fulfilled")
    assert (
        held.quantity_on_hand,
        held.quantity_reserved,
        world.reservation(row).status,
    ) == expected
    assert unequal(world.actor.engine, world.actor.tenant_id, RESERVE_STOCK) == {}
    raise AssertionError("deadlock: one victim, one winner")


def loaded_before_the_lock(world: World) -> None:
    row = world.reserve().record_id
    actor = world.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        seen = db.get(StockReservation, row)
        assert seen is not None and seen.status == "reserved"
        world.cancel(row)
        answer = run_command(
            actor.context(db, _NOW),
            CANCEL_RESERVATION,
            ReservationCancel(row, "again"),
            _key(),
        )
    assert answer.outcome == "already_done"


def two_lines_for_six_of_ten(world: World) -> None:
    one, two, _ = together(
        lambda: world.reserve("a", "6"), lambda: world.reserve("b", "6")
    )
    assert one.result().outcome == "done"
    assert isinstance(two.error, InsufficientStock), two


def the_same_request_an_hour_later(world: World) -> None:
    key = _key("once")
    first = world.reserve(key=key)
    later = world.actor.run(RESERVE_STOCK, world.line(), key, _NOW + timedelta(hours=1))
    assert (later.outcome, later.record_id) == ("repeat", first.record_id)


def a_lot_added_to_the_item_meanwhile(world: World) -> None:
    def add() -> None:
        with tenant_session(world.actor.engine, world.actor.tenant_id) as db:
            db.add(
                Lot(
                    tenant_id=world.actor.tenant_id,
                    item_id=world.plain,
                    code="NEW",
                    received_at=_NOW,
                    unit_cost=Decimal("1"),
                    status="available",
                )
            )

    one, two, waited = together(world.reserve, add)
    one.result(), two.result()
    assert waited, "did not wait"


def the_same_key_after_cancelling(world: World) -> None:
    key = _key("again")
    row = world.reserve(key=key).record_id
    world.cancel(row)
    again = world.reserve(key=key)
    assert (again.outcome, again.state) == ("repeat", "cancelled")


def the_same_line_with_other_content(world: World) -> None:
    world.reserve()
    for change in ({"quantity": "5"}, {"item_id": world.second}):
        with pytest.raises(ConflictError) as refused:
            world.reserve(**change)
        assert refused.value.code == "effect_differs"


def a_table_the_command_did_not_declare(world: World) -> None:
    def touching(locked, value, now):
        locked.one(Item).name = "changed"
        return RESERVE_STOCK.rule(locked, value, now)

    stray: Command = replace(RESERVE_STOCK, rule=touching)
    with pytest.raises(UnguardedWriteError):
        world.actor.run(stray, world.line(), _key(), _NOW)
    assert world.read(Item, Item.id == world.plain).name == "PLAIN"


def a_second_live_row_with_the_code_check_off(world: World) -> None:
    first = world.reserve()
    with planted(commands, "_before", lambda *_: None):
        second = world.reserve()
    assert (second.outcome, second.record_id) == ("already_done", first.record_id)


def cancelling_an_expired_reservation(world: World) -> None:
    row = world.due()
    world.expire(row)
    with pytest.raises(ConflictError, match="already expired") as refused:
        world.cancel(row)
    assert refused.value.code == "wrong_state"
    assert world.balance().quantity_reserved == 0


def expiring_a_cancelled_reservation(world: World) -> None:
    row = world.due()
    world.cancel(row)
    with pytest.raises(ConflictError, match="was cancelled") as refused:
        world.expire(row)
    assert refused.value.code == "wrong_state"


def releasing_a_fulfilled_reservation(world: World) -> None:
    row = world.reserve(expires_at=_NOW - timedelta(hours=1)).record_id
    world.issue(row)
    for release in (world.cancel, world.expire):
        with pytest.raises(ConflictError, match="issued in full") as refused:
            release(row)
        assert refused.value.code == "wrong_state"


def without_the_right(world: World) -> None:
    nobody = replace(
        world.actor, actor_id=str(uuid.uuid4()), permissions=frozenset({_RIGHT})
    )
    with pytest.raises(ForbiddenError, match="right"):
        nobody.run(RESERVE_STOCK, world.line(), _key(), _NOW)


# Cases with no step of the road to take away.


def expiring_before_its_time(world: World) -> None:
    for when in (None, _NOW + timedelta(hours=1)):
        row = world.reserve(f"line-{when}", "1", expires_at=when).record_id
        with pytest.raises(ConflictError, match="has not expired"):
            world.expire(row)
    assert world.balance().quantity_reserved == 2


def part_issued_then_cancelled(world: World) -> None:
    """Moved from the unit test, with its values."""
    row = world.reserve("work-order:WO-42:line-1", "6").record_id
    world.issue(row, "4")
    held = world.reservation(row)
    assert (held.status, held.quantity_fulfilled) == ("partially_fulfilled", 4)
    balance = world.balance()
    assert (balance.quantity_on_hand, balance.quantity_reserved) == (6, 2)
    assert balance.quantity_available == 4
    world.cancel(row)
    held = world.reservation(row)
    assert (held.status, held.quantity_released) == ("cancelled", 2)
    assert world.balance().quantity_reserved == 0


def cancelled_then_reserved_again(world: World) -> None:
    first = world.reserve().record_id
    world.cancel(first)
    second = world.reserve()
    assert second.outcome == "done" and second.record_id != first
    assert world.balance().quantity_reserved == 4


def a_lot_tracked_line(world: World) -> None:
    # The lot may be left open, to be chosen at handing out: no lot holds it.
    open_one = world.reserve("open", item_id=world.lotted).record_id
    assert world.read(LotBalance, LotBalance.lot_id == world.lot).quantity_reserved == 0
    world.cancel(open_one)
    row = world.reserve(item_id=world.lotted, lot_id=world.lot).record_id
    lot = world.read(LotBalance, LotBalance.lot_id == world.lot)
    assert lot.quantity_reserved == 4
    with pytest.raises(InsufficientStock):
        world.reserve("more", "7", item_id=world.lotted, lot_id=world.lot)
    world.cancel(row)
    assert world.read(LotBalance, LotBalance.lot_id == world.lot).quantity_reserved == 0


def stock_that_is_not_there(world: World) -> None:
    with pytest.raises(InsufficientStock, match="0.000000 available"):
        world.reserve(item_id=world.second)
    with pytest.raises(InventoryNotFound):
        world.reserve(item_id=uuid.uuid4())


def another_tenants_reservation(world: World) -> None:
    row = world.reserve().record_id
    stranger = _make(world.admin, world.actor.engine)
    with pytest.raises(InventoryNotFound):
        stranger.cancel(row)


def expired_by_the_apps_job(world: World) -> None:
    row = world.due()
    job = replace(world.actor, actor_id="stockapp.expire")
    with job_run("stockapp.expire"):
        with tenant_session(job.engine, job.tenant_id) as db:
            answer = run_command(
                job.context(db, _NOW),
                EXPIRE_RESERVATION,
                ReservationExpire(row),
                Key("job", "run-1"),
            )
    assert (answer.outcome, answer.by) == ("done", "stockapp.expire")


# ── The faults ───────────────────────────────────────────────────────────────

_NOT_RAISED = pytest.fail.Exception
_DONE_AGAIN = r"Outcome\(value=Answer\(outcome='done'"


@dataclass(frozen=True)
class Fault:
    plant: Callable[[tuple[str, str]], Any]
    raises: type[BaseException] | tuple[type[BaseException], ...]
    saying: str


def _step(name: str, replacement: Any, target: Any = commands):
    return lambda database: planted(target, name, replacement)


def _no_lock(query):
    return query.execution_options(populate_existing=True)


def _weak_lock(query):
    return query.with_for_update(key_share=True).execution_options(
        populate_existing=True
    )


def _not_refused(plant, refusal: str) -> Fault:
    return Fault(plant, _NOT_RAISED, f"DID NOT RAISE.*{refusal}")


_UNLOCKED = Fault(_step("_hold", _no_lock), AssertionError, "did not wait")
_UNJUDGED = _step("_judge_state", lambda *_: False)
_STATE_NOT_ASKED = _not_refused(_UNJUDGED, "ConflictError")
_RULE_INDEX = (
    "CREATE UNIQUE INDEX uq_inventory_reservation_live ON "
    "mod_inventory.stock_reservations (tenant_id, demand_source, reservation_ref) "
    "WHERE status IN ('reserved', 'partially_fulfilled', 'fulfilled')"
)


@contextmanager
def _no_unique_rule(database) -> Iterator[None]:
    engine = create_engine(database[0])
    with engine.begin() as connection:
        connection.execute(
            text("DROP INDEX mod_inventory.uq_inventory_reservation_live")
        )
    try:
        yield
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM mod_inventory.stock_reservations"))
            connection.execute(text(_RULE_INDEX))
        engine.dispose()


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


def _reservation_first(command, targets):
    return sorted(targets, key=lambda model: model is not StockReservation)


def _any_command(declared, table, status):
    return None


Case = Callable[[World], None]
CASES: list[tuple[Case, dict[str, Fault]]] = [
    (two_cancels_at_once, {"judged without a lock": _UNLOCKED}),
    (two_requests_for_one_line, {"judged without a lock": _UNLOCKED}),
    (
        one_line_on_two_items,
        {
            "no unique rule": Fault(_no_unique_rule, AssertionError, "did not wait"),
            "clash not translated": Fault(
                _step("_clash", lambda *_: False), AssertionError, "UniqueViolation"
            ),
        },
    ),
    (
        two_expiry_runs,
        {"no state check": Fault(_UNJUDGED, AssertionError, r"\['done', 'done'\]")},
    ),
    (
        failure_after_each_write,
        {
            "saved halfway": Fault(
                _step("_wrote", _saved_halfway), AssertionError, r"^rule\b"
            )
        },
    ),
    (cancel_against_expiry, {"judged without a lock": _UNLOCKED}),
    (
        cancel_against_issue,
        {
            "reservation locked before the item": Fault(
                _step("_order", _reservation_first),
                AssertionError,
                "deadlock: one victim, one winner",
            )
        },
    ),
    (
        loaded_before_the_lock,
        {
            "not read again": Fault(
                _not_read_again,
                IntegrityError,
                "ck_inventory_stock_reserved_nonnegative",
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
        a_lot_added_to_the_item_meanwhile,
        {
            "lighter lock": Fault(
                _step("_hold", _weak_lock), AssertionError, "did not wait"
            )
        },
    ),
    (
        the_same_key_after_cancelling,
        {
            "no state now": Fault(
                _step("_state_now", lambda *_: "reserved"),
                AssertionError,
                r"\('repeat', 'reserved'\)",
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
        a_table_the_command_did_not_declare,
        {
            "only asks whether a command runs": _not_refused(
                _step("_allowed", _any_command, command_guard), "UnguardedWriteError"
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
    (cancelling_an_expired_reservation, {"no state check": _STATE_NOT_ASKED}),
    (expiring_a_cancelled_reservation, {"no state check": _STATE_NOT_ASKED}),
    (releasing_a_fulfilled_reservation, {"no state check": _STATE_NOT_ASKED}),
    (
        without_the_right,
        {
            "check left out": _not_refused(
                _step("_permitted", lambda *_: True), "ForbiddenError"
            )
        },
    ),
    (expiring_before_its_time, {}),
    (part_issued_then_cancelled, {}),
    (cancelled_then_reserved_again, {}),
    (a_lot_tracked_line, {}),
    (stock_that_is_not_there, {}),
    (another_tenants_reservation, {}),
    (expired_by_the_apps_job, {}),
]


@pytest.mark.parametrize("case", [c for c, _ in CASES], ids=lambda c: c.__name__)
def test_reservations(world, case) -> None:
    made = world()
    case(made)
    assert unequal(made.actor.engine, made.actor.tenant_id, RESERVE_STOCK) == {}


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


# ── Today's issue reads again what it locks ─────────────────────────────────


def test_a_quantity_finer_than_the_stock_keeps_is_refused_not_rounded(world) -> None:
    mine = world()
    with pytest.raises(InventoryError, match="6 decimal places"):
        mine.reserve(quantity="4.0000001")
    assert mine.reserve(quantity="4.000000000").outcome == "done"


@pytest.mark.parametrize(
    ("elsewhere", "other_lines", "left"),
    [
        (World.issue, ("5",), (6, 5)),
        (World.cancel, (), (10, 0)),
    ],
    ids=["issued-elsewhere", "cancelled-elsewhere"],
)
def test_an_issue_refuses_a_reservation_ended_after_it_was_read(
    world, elsewhere, other_lines, left
) -> None:
    made = world()
    row = made.reserve().record_id
    for number, quantity in enumerate(other_lines):
        made.reserve(f"other-{number}", quantity)
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        seen = db.get(StockReservation, row)  # held: the session keeps what it read
        assert seen is not None and seen.status == "reserved"
        elsewhere(made, row)
        with pytest.raises(InventoryError, match="does not cover"):
            made.issue_on(db, row)
    held = made.balance()
    assert (held.quantity_on_hand, held.quantity_reserved) == left
    assert unequal(made.actor.engine, made.actor.tenant_id, RESERVE_STOCK) == {}


# ── The equalities are seen failing ──────────────────────────────────────────

_ON_BALANCE, _ON_LOT = (item.name for item in RESERVE_STOCK.equalities)


def test_each_reserved_figure_that_is_off_is_named(world) -> None:
    made = world()
    made.reserve("plain", "4")
    made.reserve("lotted", "3", item_id=made.lotted, lot_id=made.lot)
    lotted = made.read(StockBalance, StockBalance.item_id == made.lotted)
    lot = made.read(LotBalance, LotBalance.lot_id == made.lot)
    figures = [
        ("stock_balances", made.balance().id, _ON_BALANCE),
        ("stock_balances", lotted.id, _ON_BALANCE),
        ("lot_balances", lot.id, _ON_LOT),
    ]
    tenant = made.actor.tenant_id
    assert unequal(made.actor.engine, tenant, RESERVE_STOCK) == {}
    for table, row, name in figures:

        def shift(by: int, table: str = table, row: uuid.UUID = row) -> None:
            past = mock.patch.dict(command_guard._money, clear=True)
            with past, made.admin.begin() as connection:
                connection.execute(
                    text(
                        f"UPDATE mod_inventory.{table} "  # noqa: S608
                        "SET quantity_reserved = quantity_reserved + :by "
                        "WHERE id = :id"
                    ),
                    {"by": by, "id": row},
                )

        shift(-1)
        found = unequal(made.actor.engine, tenant, RESERVE_STOCK)
        shift(1)
        assert {key: [r[0] for r in rows] for key, rows in found.items()} == {
            name: [row]
        }, table


# ── What a request is answered ───────────────────────────────────────────────


def _client(world: World) -> TestClient:
    """The commands behind routes, with the kernel's own error answers."""
    app = FastAPI()
    register_error_handlers(app)

    def run(command: Command, value: Any, key: str) -> dict[str, str]:
        answer = world.actor.run(command, value, _key(key), _NOW)
        return {"outcome": answer.outcome, "record": str(answer.record_id)}

    @app.post("/reserve")
    def reserve(body: dict[str, str]) -> dict[str, str]:
        line = world.line(
            body.get("ref", "line-1"),
            body.get("quantity", "4"),
            item_id=uuid.UUID(body["item"]) if "item" in body else world.plain,
        )
        return run(RESERVE_STOCK, line, body.get("key", uuid.uuid4().hex))

    @app.post("/cancel")
    def cancel(body: dict[str, str]) -> dict[str, str]:
        value = ReservationCancel(uuid.UUID(body["reservation"]), "work cancelled")
        return run(CANCEL_RESERVATION, value, uuid.uuid4().hex)

    @app.post("/issue")
    def issue(body: dict[str, str]) -> None:
        with tenant_session(world.actor.engine, world.actor.tenant_id) as db:
            world.document(
                db,
                DocumentKind.ISSUE,
                world.plain,
                "1",
                from_warehouse=world.warehouse,
                serial_numbers=body.get("serials") or None,
                **(
                    {"reservation": body["reservation"]}
                    if "reservation" in body
                    else {}
                ),
            )

    return TestClient(app, raise_server_exceptions=False)


def _answered(response: Any, status: int, code: str, message: str) -> None:
    """The status, the code, our own sentence and nothing else of the inside."""
    body = response.json()
    body.pop("request_id", None)
    assert body.pop("details", None) is None
    assert (response.status_code, body) == (
        status,
        {"code": code, "message": message},
    )


def _cancelled(world: World, client: TestClient) -> str:
    row = world.reserve("gone", "1").record_id
    world.cancel(row)
    return str(row)


def _bad_quantity(world, client):
    return client.post("/reserve", json={"quantity": "0"})


def _no_item(world, client):
    return client.post("/reserve", json={"item": str(uuid.uuid4())})


def _no_reservation(world, client):
    return client.post("/cancel", json={"reservation": str(uuid.uuid4())})


def _too_much(world, client):
    return client.post("/reserve", json={"quantity": "11"})


def _other_content(world, client):
    client.post("/reserve", json={})
    return client.post("/reserve", json={"quantity": "5"})


def _other_request(world, client):
    client.post("/reserve", json={"key": "one"})
    return client.post("/reserve", json={"key": "one", "ref": "line-2"})


def _moved_meanwhile(world, client):
    with planted(commands, "_changed", lambda *_: True):
        return client.post("/reserve", json={})


def _already_expired(world, client):
    row = world.due()
    world.expire(row)
    return client.post("/cancel", json={"reservation": str(row)})


def _serial_twice(world, client):
    return client.post("/issue", json={"serials": "a a"})


def _issue_of_a_cancelled_line(world, client):
    return client.post("/issue", json={"reservation": _cancelled(world, client)})


@pytest.mark.parametrize(
    ("ask", "status", "code", "message"),
    [
        (_bad_quantity, 400, "bad_request", "reservation quantity must be positive"),
        (_no_item, 404, "not_found", "active inventory item not found"),
        (_no_reservation, 404, "not_found", "stock reservation not found"),
        (_too_much, 409, "conflict", "10.000000 available, 11.000000 requested"),
        (
            _other_content,
            409,
            "effect_differs",
            "This was already done with other content.",
        ),
        (
            _other_request,
            409,
            "request_differs",
            "This request was already used for something else.",
        ),
        (
            _moved_meanwhile,
            409,
            "record_changed",
            "The records changed while this was asked. Try again.",
        ),
        (
            _already_expired,
            409,
            "wrong_state",
            "This reservation has already expired.",
        ),
        (
            _serial_twice,
            409,
            "conflict",
            "A serial number is named twice on one line.",
        ),
        (
            _issue_of_a_cancelled_line,
            400,
            "bad_request",
            "That reservation does not cover this line.",
        ),
    ],
    ids=lambda value: value.__name__.strip("_") if callable(value) else "",
)
def test_a_refusal_is_answered_with_its_code(world, ask, status, code, message) -> None:
    made = world()
    client = _client(made)
    _answered(ask(made, client), status, code, message)


def test_no_right_is_answered_403(world) -> None:
    made = world()
    made.actor = replace(made.actor, actor_id=str(uuid.uuid4()))
    _answered(
        _client(made).post("/reserve", json={}),
        403,
        "forbidden",
        "You do not have the right to do this.",
    )
