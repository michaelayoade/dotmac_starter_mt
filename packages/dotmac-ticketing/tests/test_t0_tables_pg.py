"""T0's tables on real PostgreSQL: row security on every table, the cross-tenant
canary, the rights, the constraints, and the way down and up again."""

# ruff: noqa: E501  (lines kept whole by `# fmt: skip`)
from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_ticketing.models import TENANT_TABLES
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from ticketing_support import (
    add_tenant,
    alembic_config,
    clear_new_data,
    scratch_database,
    tenant_session,
)

from alembic import command

NEW_TABLES = TENANT_TABLES[3:]
#: Where the module lets the runtime role delete: nowhere else.
DELETABLE = {"tickets", "ticket_comments", "ticket_category_links", "ticket_links", "ticket_relations"}  # fmt: skip
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    with scratch_database("tkt0") as (_, admin_url, app_url):
        command.upgrade(alembic_config(admin_url), "heads")
        yield admin_url, app_url


@pytest.fixture(scope="module")
def admin(database) -> Iterator[Engine]:
    engine = create_engine(database[0])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app(database) -> Iterator[Engine]:
    engine = create_engine(database[1])
    yield engine
    engine.dispose()


def _ticket(admin: Engine, tenant: uuid.UUID) -> uuid.UUID:
    ticket = uuid.uuid4()
    with admin.begin() as c:
        c.execute(
            text(
                "INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, status, "
                "priority) VALUES (:i, :t, :n, 'T', 'new', 'medium')"
            ),
            {"i": ticket, "t": tenant, "n": f"N-{ticket.hex[:8]}"},
        )
    return ticket


def _seed(admin: Engine, tenant: uuid.UUID) -> dict[str, uuid.UUID]:
    """One row in every new table for the tenant; returns the ids."""
    ticket, other = _ticket(admin, tenant), _ticket(admin, tenant)
    ids = {n: uuid.uuid4() for n in NEW_TABLES}
    comment = uuid.uuid4()
    with admin.begin() as c:
        c.execute(
            text(
                "INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, body) "
                "VALUES (:c, :t, :i, 'x')"
            ),
            {"c": comment, "t": tenant, "i": ticket},
        )
        for sql, extra in (
            ("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name) VALUES (:id, :t, 'c', 'C')", {}),
            ("INSERT INTO mod_tkt.ticket_category_links (id, tenant_id, category_id, link_kind) VALUES (:id, :t, :cat, 'site')", {"cat": ids["ticket_categories"]}),
            ("INSERT INTO mod_tkt.ticket_reasons (id, tenant_id, code, label, statuses) VALUES (:id, :t, 'r', 'R', CAST(:s AS jsonb))", {"s": json.dumps(["open"])}),
            ("INSERT INTO mod_tkt.ticket_settings (id, tenant_id) VALUES (:id, :t)", {}),
            ("INSERT INTO mod_tkt.ticket_people (id, tenant_id, ticket_id, person_id, role, source) VALUES (:id, :t, :tk, :p, 'owner', 'person')", {"tk": ticket, "p": uuid.uuid4()}),
            ("INSERT INTO mod_tkt.ticket_links (id, tenant_id, ticket_id, kind, ref_text) VALUES (:id, :t, :tk, 'site', 'Hill')", {"tk": ticket}),
            ("INSERT INTO mod_tkt.ticket_relations (id, tenant_id, ticket_id, other_id, kind, actor_kind, at) VALUES (:id, :t, :tk, :o, 'related', 'staff', :n)", {"tk": ticket, "o": other, "n": NOW}),
            ("INSERT INTO mod_tkt.ticket_mentions (id, tenant_id, comment_id, ticket_id, person_id) VALUES (:id, :t, :cm, :tk, :p)", {"cm": comment, "tk": ticket, "p": uuid.uuid4()}),
            ("INSERT INTO mod_tkt.ticket_confirmations (id, tenant_id, ticket_id, round, state, asked_at) VALUES (:id, :t, :tk, 1, 'asked', :n)", {"tk": ticket, "n": NOW}),
        ):  # fmt: skip
            table = sql.split("INSERT INTO mod_tkt.")[1].split(" ")[0]
            c.execute(text(sql), {"id": ids[table], "t": tenant, **extra})
    return ids


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_row_security_is_on_forced_and_tied_to_the_tenant(admin, table):
    with admin.connect() as c:
        enabled, forced = c.execute(
            text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = CAST(:r AS regclass)"),
            {"r": f"mod_tkt.{table}"},
        ).one()  # fmt: skip
        policies = c.execute(
            # Restrictive policies only narrow (the recycle bin's); what admits
            # rows is what must be tied to the tenant.
            text("SELECT qual, with_check FROM pg_policies WHERE schemaname = 'mod_tkt' AND tablename = :t AND permissive = 'PERMISSIVE'"),
            {"t": table},
        ).all()  # fmt: skip
    assert (enabled, forced) == (True, True)
    assert policies and all(
        "app_current_tenant_id" in q and "app_current_tenant_id" in w
        for q, w in policies
    )


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_the_runtime_role_deletes_only_where_the_module_says(admin, table):
    with admin.connect() as c:
        can = {
            priv: c.execute(
                text("SELECT has_table_privilege('app_user', CAST(:r AS regclass), :p)"),
                {"r": f"mod_tkt.{table}", "p": priv},
            ).scalar()
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE")
        }  # fmt: skip
    if table == "ticket_changes":
        assert can == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}
    else:
        assert can["SELECT"] and can["INSERT"] and can["UPDATE"]
        assert can["DELETE"] is (table in DELETABLE)


def test_every_new_table_hides_other_tenants(admin, app):
    mine, theirs = add_tenant(admin, "t0a"), add_tenant(admin, "t0b")
    _seed(admin, mine)
    for table in NEW_TABLES:
        with tenant_session(app, theirs) as db:
            seen = db.execute(text(f"SELECT count(*) FROM mod_tkt.{table}")).scalar()  # noqa: S608
            db.rollback()
        assert seen == 0, table
        with tenant_session(app, mine) as db:
            seen = db.execute(text(f"SELECT count(*) FROM mod_tkt.{table}")).scalar()  # noqa: S608
            db.rollback()
        assert seen >= 1, table
    # and a write for the other tenant is refused outright
    with tenant_session(app, theirs) as db, pytest.raises(DBAPIError):
        db.execute(
            text("INSERT INTO mod_tkt.ticket_reasons (id, tenant_id, code, label, statuses) VALUES (:i, :t, 'x', 'X', CAST('[\"open\"]' AS jsonb))"),
            {"i": uuid.uuid4(), "t": mine},
        )  # fmt: skip


def test_categories_go_two_levels_deep_and_no_further(admin):
    tenant = add_tenant(admin, "t0depth")
    top, mid, low = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name) VALUES (:i, :t, 'top', 'T')"), {"i": top, "t": tenant})  # fmt: skip
        c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name, parent_id) VALUES (:i, :t, 'mid', 'M', :p)"), {"i": mid, "t": tenant, "p": top})  # fmt: skip
    with admin.connect() as c:
        with pytest.raises(DBAPIError) as deep:  # a third level
            c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name, parent_id) VALUES (:i, :t, 'low', 'L', :p)"), {"i": low, "t": tenant, "p": mid})  # fmt: skip
        c.rollback()
        assert "two levels" in str(deep.value)
        with pytest.raises(DBAPIError):  # a parent with children becoming a child
            c.execute(text("UPDATE mod_tkt.ticket_categories SET parent_id = :m WHERE id = :t"), {"m": mid, "t": top})  # fmt: skip
        c.rollback()
        with pytest.raises(DBAPIError):  # its own parent
            c.execute(text("UPDATE mod_tkt.ticket_categories SET parent_id = id WHERE id = :t"), {"t": top})  # fmt: skip
        c.rollback()
    other = add_tenant(admin, "t0depth2")
    with admin.connect() as c, pytest.raises(DBAPIError):  # a parent of another tenant
        c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name, parent_id) VALUES (:i, :t, 'x', 'X', :p)"), {"i": uuid.uuid4(), "t": other, "p": top})  # fmt: skip


def test_a_ticket_can_only_name_a_category_of_its_own_tenant(admin):
    a, b = add_tenant(admin, "t0ca"), add_tenant(admin, "t0cb")
    cat = uuid.uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name) VALUES (:i, :t, 'x', 'X')"), {"i": cat, "t": a})  # fmt: skip
    ticket = _ticket(admin, b)
    with admin.connect() as c, pytest.raises(IntegrityError):
        c.execute(text("UPDATE mod_tkt.tickets SET category_id = :c WHERE id = :i"), {"c": cat, "i": ticket})  # fmt: skip


def test_the_row_rules(admin):
    tenant = add_tenant(admin, "t0rules")
    ticket, other = _ticket(admin, tenant), _ticket(admin, tenant)
    comment = uuid.uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, body) VALUES (:c, :t, :i, 'x')"), {"c": comment, "t": tenant, "i": ticket})  # fmt: skip
    bad = [
        ("a link needs a reference", "INSERT INTO mod_tkt.ticket_links (id, tenant_id, ticket_id, kind) VALUES (gen_random_uuid(), :t, :tk, 'site')"),
        ("a link has only one", "INSERT INTO mod_tkt.ticket_links (id, tenant_id, ticket_id, kind, ref_id, ref_text) VALUES (gen_random_uuid(), :t, :tk, 's', gen_random_uuid(), 'x')"),
        ("a ticket is not related to itself", "INSERT INTO mod_tkt.ticket_relations (id, tenant_id, ticket_id, other_id, kind, actor_kind, at) VALUES (gen_random_uuid(), :t, :tk, :tk, 'related', 'staff', now())"),
        ("a mention names someone", "INSERT INTO mod_tkt.ticket_mentions (id, tenant_id, comment_id, ticket_id) VALUES (gen_random_uuid(), :t, :cm, :tk)"),
        ("a mention names one", "INSERT INTO mod_tkt.ticket_mentions (id, tenant_id, comment_id, ticket_id, person_id, team_id) VALUES (gen_random_uuid(), :t, :cm, :tk, gen_random_uuid(), gen_random_uuid())"),
        ("a state is one of the five", "INSERT INTO mod_tkt.ticket_confirmations (id, tenant_id, ticket_id, round, state, asked_at) VALUES (gen_random_uuid(), :t, :tk, 1, 'maybe', now())"),
        ("a reason needs a status", "INSERT INTO mod_tkt.ticket_reasons (id, tenant_id, code, label, statuses) VALUES (gen_random_uuid(), :t, 'e', 'E', CAST('[]' AS jsonb))"),
        ("a source is person, rule or import", "INSERT INTO mod_tkt.ticket_people (id, tenant_id, ticket_id, person_id, role, source) VALUES (gen_random_uuid(), :t, :tk, gen_random_uuid(), 'o', 'robot')"),
        ("a settings value is one of three", "INSERT INTO mod_tkt.ticket_settings (id, tenant_id, category_required) VALUES (gen_random_uuid(), :t, 'sometimes')"),
    ]  # fmt: skip
    for why, sql in bad:
        with admin.connect() as c, pytest.raises(IntegrityError) as refused:
            c.execute(text(sql), {"t": tenant, "tk": ticket, "cm": comment})
        # a constraint said no (class 23), not a typing mistake in the statement
        assert str(refused.value.orig.sqlstate).startswith("23"), why

    def add(sql: str, **v: object) -> None:
        with admin.begin() as c:
            c.execute(text(sql), {"t": tenant, "tk": ticket, "o": other, **v})

    # one live row per ticket, person and role; a left one frees the place
    person = uuid.uuid4()
    people = "INSERT INTO mod_tkt.ticket_people (id, tenant_id, ticket_id, person_id, role, source, left_at) VALUES (gen_random_uuid(), :t, :tk, :p, 'helper', 'person', :l)"
    add(people, p=person, l=None)
    with pytest.raises(IntegrityError):
        add(people, p=person, l=None)
    add(people, p=person, l=NOW)
    # at most one merge per ticket; one asked confirmation per ticket
    rel = "INSERT INTO mod_tkt.ticket_relations (id, tenant_id, ticket_id, other_id, kind, actor_kind, at) VALUES (gen_random_uuid(), :t, :tk, :o, 'merged_into', 'staff', now())"
    add(rel)
    third = _ticket(admin, tenant)
    with pytest.raises(IntegrityError):
        add(rel.replace(":o", ":x"), x=third)
    conf = "INSERT INTO mod_tkt.ticket_confirmations (id, tenant_id, ticket_id, round, state, asked_at) VALUES (gen_random_uuid(), :t, :tk, :r, :s, now())"
    add(conf, r=1, s="asked")
    with pytest.raises(IntegrityError):
        add(conf, r=2, s="asked")
    add(conf, r=2, s="confirmed")
    with pytest.raises(IntegrityError):  # one row per round
        add(conf, r=2, s="withdrawn")


def test_a_settings_row_holds_the_module_defaults_and_one_per_tenant(admin):
    tenant = add_tenant(admin, "t0settings")
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_settings (id, tenant_id) VALUES (gen_random_uuid(), :t)"), {"t": tenant})  # fmt: skip
        row = c.execute(text("SELECT confirmation_enabled, confirmation_hours, auto_confirm, confirmation_link_hours, waiting_reason_required, cancel_reason_required, category_required, description_internal_default, duplicate_warn, duplicate_likely, duplicate_candidates, duplicate_shown, duplicate_block, bulk_limit, version FROM mod_tkt.ticket_settings WHERE tenant_id = :t"), {"t": tenant}).one()  # fmt: skip
    assert tuple(row) == (False, 24, True, 24, True, True, "never", True, 55, 80, 20, 5, False, 100, 1)  # fmt: skip
    with admin.connect() as c, pytest.raises(IntegrityError):
        c.execute(text("INSERT INTO mod_tkt.ticket_settings (id, tenant_id) VALUES (gen_random_uuid(), :t)"), {"t": tenant})  # fmt: skip


def test_the_ticket_and_comment_columns_added_here_are_safe_for_an_importer(admin):
    """Rows written with only the first revision's columns still load: the new
    columns are empty-able or hidden-by-default, and existing text is not shown."""
    tenant = add_tenant(admin, "t0old")
    ticket, comment = _ticket(admin, tenant), uuid.uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, body, is_internal) VALUES (:c, :t, :i, 'x', false)"), {"c": comment, "t": tenant, "i": ticket})  # fmt: skip
        row = c.execute(text("SELECT category_id, description_internal FROM mod_tkt.tickets WHERE id = :i"), {"i": ticket}).one()  # fmt: skip
        cols = c.execute(text("SELECT edited_at, edited_by_id, deleted_at, deleted_by_id FROM mod_tkt.ticket_comments WHERE id = :c"), {"c": comment}).one()  # fmt: skip
    assert tuple(row) == (None, True)  # no category, description hidden until said
    assert tuple(cols) == (None, None, None, None)


def test_the_way_down_and_up_again(database):
    """Down to the first of these revisions' parent and back: no object is left
    behind, and the same upgrade runs again."""
    admin_url, _ = database
    config = alembic_config(admin_url)
    engine = create_engine(admin_url)
    with engine.begin() as c:
        clear_new_data(c)
    command.downgrade(config, "tk_0003_idempotency_ledger")
    try:
        with engine.connect() as c:
            left = c.execute(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'mod_tkt' AND tablename = ANY(:n)"),
                {"n": list(NEW_TABLES)},
            ).scalar()  # fmt: skip
            funcs = c.execute(text("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'mod_tkt' AND p.proname = 'check_category_depth'")).scalar()  # fmt: skip
            cols = c.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'mod_tkt' AND ((table_name = 'tickets' AND column_name IN ('category_id', 'description_internal')) OR (table_name = 'ticket_comments' AND column_name IN ('edited_at', 'deleted_at')))")).scalar()  # fmt: skip
        assert (left, funcs, cols) == (0, 0, 0)
    finally:
        engine.dispose()
    command.upgrade(config, "heads")
