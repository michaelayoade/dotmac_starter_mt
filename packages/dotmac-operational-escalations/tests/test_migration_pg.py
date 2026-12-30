"""The lineage upgrades, enforces forced row security, refuses unsafe downgrades."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

NEW = ("escalation_participants", "escalation_rooms")
ALL = ("escalation_policies", "escalation_policy_versions", "escalation_instances", *NEW)


def test_every_table_is_forced_rls_with_a_policy(engines):
    admin, _ = engines
    with admin.connect() as c:
        for table in ALL:
            row = c.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE oid = ('mod_escalations.' || :t)::regclass"
                ),
                {"t": table},
            ).one()
            assert tuple(row) == (True, True), table
            n = c.execute(
                text("SELECT count(*) FROM pg_policies WHERE schemaname='mod_escalations' AND tablename=:t"),
                {"t": table},
            ).scalar()
            assert n == 1, table
            assert c.execute(
                text("SELECT column_name FROM information_schema.columns WHERE table_schema='mod_escalations' AND table_name=:t AND column_name='tenant_id' AND is_nullable='NO'"),
                {"t": table},
            ).scalar() == "tenant_id"


def test_new_tables_grant_no_delete(engines):
    admin, _ = engines
    with admin.connect() as c:
        for table in NEW:
            privs = {
                r[0]
                for r in c.execute(
                    text("SELECT privilege_type FROM information_schema.role_table_grants WHERE grantee='app_user' AND table_schema='mod_escalations' AND table_name=:t"),
                    {"t": table},
                )
            }
            assert privs == {"SELECT", "INSERT", "UPDATE"}, table


def test_released_columns_are_empty_able_or_defaulted(engines):
    admin, _ = engines
    with admin.connect() as c:
        rows = c.execute(
            text(
                "SELECT table_name, column_name, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_schema='mod_escalations' AND "
                "column_name IN ('policy_id','affected','flagged','send_after','context','minimum_affected','flagged_only','channel_rules') "
                "AND NOT (table_name='escalation_policy_versions' AND column_name='policy_id') AND table_name IN ('escalation_policies','escalation_policy_versions','escalation_instances')"
            )
        ).all()
    assert len(rows) == 8
    for table, column, nullable, default in rows:
        assert nullable == "YES" or default is not None, (table, column)


def test_roles_cannot_see_across_tenants(engines):
    admin, app = engines
    from oe_support import add_tenant, tenant_session

    a, b = add_tenant(admin, "a"), add_tenant(admin, "b")
    with admin.begin() as c:
        c.execute(
            text("INSERT INTO mod_escalations.escalation_rooms (id, tenant_id, subject_type, subject_reference, provider, room_ref) VALUES (:i, :t, 's', 'r', 'p', 'x')"),
            {"i": uuid.uuid4(), "t": a},
        )
    with tenant_session(app, b) as s:
        assert s.execute(text("SELECT count(*) FROM mod_escalations.escalation_rooms")).scalar() == 0
        with pytest.raises(DBAPIError):
            s.execute(
                text("INSERT INTO mod_escalations.escalation_rooms (id, tenant_id, subject_type, subject_reference, provider, room_ref) VALUES (:i, :t, 's', 'r', 'p', 'y')"),
                {"i": uuid.uuid4(), "t": a},
            )
    with tenant_session(app, a) as s:
        assert s.execute(text("SELECT count(*) FROM mod_escalations.escalation_rooms")).scalar() == 1
