"""Old duplicate live rows stop the upgrade (naming them); a downgrade refuses
when it would lose data."""

from __future__ import annotations

import uuid

import pytest
from oe_support import add_tenant, alembic_config, scratch_database, setup_lock
from sqlalchemy import create_engine, text

from alembic import command

FIRST = "oe_0001_escalation_policy"
SECOND = "oe_0002_event_surface"


def _seed_old(admin):
    tenant = add_tenant(admin, "old")
    pol, ver = uuid.uuid4(), uuid.uuid4()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_escalations.escalation_policies (id, tenant_id, code, name, subject_type, trigger) VALUES (:i, :t, 'P', 'P', 'TICKET', 'LATE')"), {"i": pol, "t": tenant})
        c.execute(text("INSERT INTO mod_escalations.escalation_policy_versions (id, tenant_id, policy_id, version, level, channels, cooldown_seconds, state) VALUES (:i, :t, :p, 1, 1, '[\"EMAIL\"]', 0, 'ACTIVE')"), {"i": ver, "t": tenant, "p": pol})
    ids = []
    for key in ("a", "b"):
        i = uuid.uuid4()
        ids.append(i)
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_escalations.escalation_instances (id, tenant_id, policy_version_id, subject_type, subject_reference, trigger, level, dedup_key, status, raised_at) VALUES (:i, :t, :v, 'TICKET', 't-1', 'LATE', 1, :k, 'OPEN', now())"), {"i": i, "t": tenant, "v": ver, "k": key})
    return tenant, ids


def test_old_duplicates_stop_the_upgrade_and_are_named():
    with scratch_database("oed") as (_, admin_url, _app):
        admin = create_engine(admin_url)
        with setup_lock():
            command.upgrade(alembic_config(admin_url), FIRST)
        tenant, ids = _seed_old(admin)
        with setup_lock(), pytest.raises(RuntimeError) as err:
            command.upgrade(alembic_config(admin_url), SECOND)
        message = str(err.value)
        assert "1 policy/subject/trigger groups" in message
        assert str(tenant) in message and "TICKET/t-1" in message
        assert all(str(i) in message for i in ids)
        # nothing was half-applied
        with admin.connect() as c:
            assert c.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_schema='mod_escalations' AND table_name='escalation_instances' AND column_name='policy_id'")).scalar() == 0
        # settle one: the upgrade now passes and backfills the policy
        with admin.begin() as c:
            c.execute(text("UPDATE mod_escalations.escalation_instances SET status='RESOLVED', settled_at=now() WHERE id=:i"), {"i": ids[0]})
        with setup_lock():
            command.upgrade(alembic_config(admin_url), SECOND)
        with admin.connect() as c:
            assert c.execute(text("SELECT count(*) FROM mod_escalations.escalation_instances WHERE policy_id IS NULL")).scalar() == 0
        admin.dispose()


def test_downgrade_refuses_when_it_would_lose_data_then_round_trips():
    with scratch_database("oed") as (_, admin_url, _app):
        admin = create_engine(admin_url)
        with setup_lock():
            command.upgrade(alembic_config(admin_url), SECOND)
        tenant = add_tenant(admin, "dg")
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_escalations.escalation_rooms (id, tenant_id, subject_type, subject_reference, provider, room_ref) VALUES (:i, :t, 's', 'r', 'p', 'x')"), {"i": uuid.uuid4(), "t": tenant})
        with setup_lock(), pytest.raises(RuntimeError, match="owners, watchers, rooms or severity words exist"):
            command.downgrade(alembic_config(admin_url), FIRST)
        with admin.begin() as c:
            c.execute(text("DELETE FROM mod_escalations.escalation_rooms"))
            c.execute(text("INSERT INTO mod_escalations.escalation_policies (id, tenant_id, code, name, subject_type, trigger) VALUES (:i, :t, 'ANY', 'x', NULL, 'T')"), {"i": uuid.uuid4(), "t": tenant})
        with setup_lock(), pytest.raises(RuntimeError, match="any subject"):
            command.downgrade(alembic_config(admin_url), FIRST)
        with admin.begin() as c:
            c.execute(text("DELETE FROM mod_escalations.escalation_policies"))
            c.execute(text("INSERT INTO mod_escalations.escalation_policies (id, tenant_id, code, name, subject_type, trigger) VALUES (:i, :t, 'ANYT', 'x', 'ticket', NULL)"), {"i": uuid.uuid4(), "t": tenant})
        with setup_lock(), pytest.raises(RuntimeError, match="any trigger"):
            command.downgrade(alembic_config(admin_url), FIRST)
        with admin.begin() as c:
            c.execute(text("DELETE FROM mod_escalations.escalation_policies"))
        with setup_lock():
            command.downgrade(alembic_config(admin_url), FIRST)
            command.upgrade(alembic_config(admin_url), SECOND)
        admin.dispose()
