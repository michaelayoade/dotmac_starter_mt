# ruff: noqa: E501, F811  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""The close count for rows that did not go through the move commands: imports and the
migration. Without it the first finish after a reopen would be round 1 again."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions, imports, service
from dotmac_ticketing.contracts import ImportTicket
from dotmac_ticketing.lifecycle import Priority, Status
from sqlalchemy import create_engine, text
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    STAFF,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import (
    add_tenant,
    alembic_config,
    scratch_database,
    tenant_session,
)

from alembic import command

WHEN = datetime(2024, 5, 4, 10, 30, tzinfo=UTC)


def _record(**kw):
    base = {
        "id": uuid.uuid4(),
        "number": f"OLD-{uuid.uuid4().hex[:6]}",
        "title": "Router dead",
        "status": Status.OPEN,
        "priority": Priority.HIGH,
        "created_at": WHEN,
        "updated_at": WHEN,
    }
    return ImportTicket(**{**base, **kw})


def test_an_imported_finished_ticket_has_round_one_or_the_sources_count(
    app, tenant, kit
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        a = _record(status=Status.CLOSED, closed_at=WHEN)
        b = _record(status=Status.RESOLVED, resolved_at=WHEN, close_count=3)
        c = _record(status=Status.OPEN)
        for r in (a, b, c):
            imports.import_ticket(db, scope=scope, record=r)
        db.flush()
        counts = {
            r.id: service.get_ticket(db, scope=scope, ticket_id=r.id).close_count
            for r in (a, b, c)
        }
        assert counts == {a.id: 1, b.id: 3, c.id: 0}
        db.rollback()


def test_an_imported_finished_ticket_without_a_finished_round_is_refused(
    app, tenant, kit
):
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        for bad in (
            _record(status=Status.CLOSED, closed_at=WHEN, close_count=0),
            _record(status=Status.OPEN, close_count=-1),
        ):
            with pytest.raises(imports.ImportRefused) as refused:
                imports.import_ticket(db, scope=scope, record=bad)
            assert refused.value.code == "bad_close_count"
        db.rollback()


def test_an_imported_reopened_ticket_finishes_in_the_next_round(app, tenant, kit):
    """Imported open with one recorded finish: its next finish is round 2, so it
    cannot collide with the round-1 rating or clock that was imported."""
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        r = _record(status=Status.OPEN, close_count=1)
        imports.import_ticket(db, scope=scope, record=r)
        db.flush()
        t = service.get_ticket(db, scope=scope, ticket_id=r.id)
        assert t.close_count == 1
        for target in (Status.RESOLVED, Status.CLOSED):
            closed = actions.move_ticket(
                db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=t.version, target=target, ports=ports,
            )  # fmt: skip
        assert closed.close_count == 2
        db.rollback()


def test_the_migration_counts_the_finishes_rows_already_have():
    with scratch_database("tkcc") as (_, admin_url, _app_url):
        config = alembic_config(admin_url)
        command.upgrade(config, "tk_0010_confirmations")
        engine = create_engine(admin_url)
        try:
            tenant = add_tenant(engine, "cc")
            made: dict[str, uuid.UUID] = {}

            def ticket(name, status, history):
                tid = uuid.uuid4()
                made[name] = tid
                with engine.begin() as c:
                    c.execute(
                        text("INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, status, priority) VALUES (:i, :t, :n, 'T', :s, 'medium')"),
                        {"i": tid, "t": tenant, "n": f"N-{name}", "s": status},
                    )  # fmt: skip
                    for line, (old, new) in enumerate(history, start=1):
                        c.execute(
                            text("INSERT INTO mod_tkt.ticket_changes (id, tenant_id, ticket_id, field, old_value, new_value, kind, effective_at, recorded_at, actor_kind, origin, ticket_version, line_no) VALUES (gen_random_uuid(), :t, :i, 'status', :o, :n, 'change', now(), now(), 'staff', 'transition', :v, 1)"),
                            {"t": tenant, "i": tid, "o": old, "n": new, "v": line},
                        )  # fmt: skip

            ticket("finished_no_history", "closed", [])
            ticket(
                "finished_once", "closed", [("new", "resolved"), ("resolved", "closed")]
            )
            ticket("reopened_twice_now_open", "open", [
                ("new", "resolved"), ("resolved", "closed"), ("closed", "open"),
                ("open", "resolved"), ("resolved", "open"),
            ])  # fmt: skip
            ticket("never_finished", "pending", [("new", "pending")])
            ticket("cancelled", "cancelled", [("new", "cancelled")])
            command.upgrade(config, "heads")
            with engine.connect() as c:
                got = {
                    name: c.execute(
                        text("SELECT close_count FROM mod_tkt.tickets WHERE id = :i"),
                        {"i": tid},
                    ).scalar_one()
                    for name, tid in made.items()
                }
            assert got == {
                "finished_no_history": 1,
                "finished_once": 1,
                "reopened_twice_now_open": 2,
                "never_finished": 0,
                "cancelled": 0,
            }
        finally:
            engine.dispose()
