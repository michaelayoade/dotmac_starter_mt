"""`ro_0002_clock_rework` over a database that already holds first-shape rows."""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError
import uuid

import pytest
from ro_support import add_tenant, alembic_config, scratch_database
from sqlalchemy import create_engine, text

from alembic import command


def test_upgrade_keeps_old_rows_and_downgrade_refuses_new_shape() -> None:
    with scratch_database("romig") as (_, admin_url, app_url):
        config = alembic_config(admin_url)
        command.upgrade(config, "ro_0001_response_obligations")
        admin = create_engine(admin_url)
        try:
            tenant = add_tenant(admin, "legacy")
            policy, t_default, t_urgent, t_first = (uuid.uuid4() for _ in range(4))
            c1, c2, c3 = (uuid.uuid4() for _ in range(3))
            o1, o2, o3 = (uuid.uuid4() for _ in range(3))
            with admin.begin() as cn:
                cn.execute(
                    text(
                        "INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type) "
                        "VALUES (:i, :t, 'p', 'P', 'ticket')"
                    ),
                    {"i": policy, "t": tenant},
                )
                for tid, prio, kind, secs in (
                    (t_default, None, "RESOLUTION", 7200),
                    (t_urgent, "urgent", "RESOLUTION", 600),
                    (t_first, None, "FIRST_RESPONSE", 300),
                ):
                    cn.execute(
                        text(
                            "INSERT INTO mod_sla.sla_targets (id, tenant_id, policy_id, kind, priority, target_seconds, warning_seconds) "
                            "VALUES (:i, :t, :p, :k, :pr, :s, :w)"
                        ),
                        {"i": tid, "t": tenant, "p": policy, "k": kind, "pr": prio, "s": secs, "w": 60 if secs > 600 else None},
                    )
                # Two settled rounds and one live clock for the same subject and kind.
                rows = (
                    (c1, "MET", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", None),
                    (c2, "BREACHED", "2026-01-02T00:00:00Z", "2026-01-02T02:00:00Z", "2026-01-02T02:00:00Z"),
                    (c3, "RUNNING", "2026-01-03T00:00:00Z", "2026-01-03T02:00:00Z", None),
                )
                for cid, status, started, due, breached in rows:
                    cn.execute(
                        text(
                            "INSERT INTO mod_sla.sla_clocks (id, tenant_id, policy_id, target_id, subject_type, "
                            "subject_reference, dedup_key, kind, status, started_at, due_at, warn_at, breached_at) "
                            "VALUES (:i, :t, :p, :tg, 'ticket', 'T-1', :d, 'RESOLUTION', :s, :st, :du, "
                            "CAST(:du AS timestamptz) - interval '60 seconds', :b)"
                        ),
                        {"i": cid, "t": tenant, "p": policy, "tg": t_default, "d": f"k-{cid}", "s": status, "st": started, "du": due, "b": breached},
                    )
                # Two breach observations for one clock (a due time that moved once).
                for oid, due in ((o1, "2026-01-02T02:00:00Z"), (o2, "2026-01-02T03:00:00Z")):
                    cn.execute(
                        text(
                            "INSERT INTO mod_sla.sla_observations (id, tenant_id, clock_id, dedup_key, kind, due_at, observed_at) "
                            "VALUES (:i, :t, :c, :d, 'BREACH', :du, :du)"
                        ),
                        {"i": oid, "t": tenant, "c": c2, "d": f"obs-{oid}", "du": due},
                    )
                cn.execute(
                    text(
                        "INSERT INTO mod_sla.sla_observations (id, tenant_id, clock_id, dedup_key, kind, due_at, observed_at) "
                        "VALUES (:i, :t, :c, 'obs-w', 'WARNING', '2026-01-03T02:00:00Z', '2026-01-03T01:00:00Z')"
                    ),
                    {"i": o3, "t": tenant, "c": c3},
                )

            command.upgrade(config, "heads")

            with admin.begin() as cn:
                targets = dict(
                    (r[0], tuple(r[1:]))
                    for r in cn.execute(
                        text("SELECT id, match_kind, match_ref, list_code, no_target, active FROM mod_sla.sla_targets")
                    )
                )
                assert targets[t_default][:2] == ("default", None)
                assert targets[t_urgent][:2] == ("priority", "urgent")
                assert all(v[2] is None and v[3] is False and v[4] for v in targets.values())
                clocks = {
                    r[0]: tuple(r[1:])
                    for r in cn.execute(
                        text("SELECT id, round, due_source, target_seconds, warning_seconds, due_revision, next_check_at FROM mod_sla.sla_clocks")
                    )
                }
                assert [clocks[c][0] for c in (c1, c2, c3)] == [1, 2, 3]
                assert clocks[c1][1:4] == ("target", 7200, 60)
                assert clocks[c2][4] == 1  # two observations: revisions 0 and 1
                assert clocks[c2][5] is None  # already late: nothing left to tell
                assert clocks[c3][5] is not None
                # The warning was told, so the next look is the due time.
                assert clocks[c3][5].isoformat().startswith("2026-01-03T02:00:00")
                revisions = [
                    r[0]
                    for r in cn.execute(
                        text("SELECT due_revision FROM mod_sla.sla_observations WHERE clock_id = :c ORDER BY observed_at"),
                        {"c": c2},
                    )
                ]
                assert revisions == [0, 1]
                assert cn.execute(
                    text("SELECT first_response_enabled FROM mod_sla.sla_policies WHERE id = :i"),
                    {"i": policy},
                ).scalar() is True
                # The append-only rule is back on.
                with pytest.raises(DBAPIError, match="append-only"):
                    cn.execute(text("UPDATE mod_sla.sla_observations SET kind = 'WARNING'"))

            # The first shape cannot hold rounds above one: the downgrade refuses.
            with pytest.raises(RuntimeError, match="cannot downgrade"):
                command.downgrade(config, "ro_0001_response_obligations")
        finally:
            admin.dispose()


def test_downgrade_works_while_nothing_new_exists() -> None:
    with scratch_database("romig") as (_, admin_url, _app):
        config = alembic_config(admin_url)
        command.upgrade(config, "heads")
        command.downgrade(config, "ro_0001_response_obligations")
        command.upgrade(config, "heads")


def test_every_new_table_has_forced_row_security_and_no_extra_rights() -> None:
    with scratch_database("romig") as (_, admin_url, _app):
        command.upgrade(alembic_config(admin_url), "heads")
        admin = create_engine(admin_url)
        try:
            with admin.begin() as cn:
                rows = cn.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'mod_sla' AND c.relkind = 'r'"
                    )
                ).all()
                names = {r[0] for r in rows}
                assert {"sla_policy_stops", "sla_clocks", "sla_targets", "sla_policies", "sla_clock_pauses", "sla_observations"} <= names
                assert all(r[1] and r[2] for r in rows), rows
                policies = {
                    r[0]
                    for r in cn.execute(
                        text("SELECT tablename FROM pg_policies WHERE schemaname = 'mod_sla'")
                    )
                }
                assert names <= policies
                not_null = cn.execute(
                    text(
                        "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'mod_sla' "
                        "AND table_name = 'sla_policy_stops' AND column_name = 'tenant_id' AND is_nullable = 'NO'"
                    )
                ).scalar()
                assert not_null == 1
        finally:
            admin.dispose()


def test_a_writer_that_knows_nothing_of_the_revision_keeps_working() -> None:
    """New columns are empty-able or defaulted, so a direct insert of the old
    shape still lands."""
    with scratch_database("romig") as (_, admin_url, _app):
        command.upgrade(alembic_config(admin_url), "heads")
        admin = create_engine(admin_url)
        try:
            tenant = add_tenant(admin, "old-writer")
            policy, target, clock = (uuid.uuid4() for _ in range(3))
            with admin.begin() as cn:
                cn.execute(
                    text("INSERT INTO mod_sla.sla_policies (id, tenant_id, code, name, subject_type) VALUES (:i, :t, 'p', 'P', 'ticket')"),
                    {"i": policy, "t": tenant},
                )
                cn.execute(
                    text("INSERT INTO mod_sla.sla_targets (id, tenant_id, policy_id, kind, target_seconds) VALUES (:i, :t, :p, 'RESOLUTION', 60)"),
                    {"i": target, "t": tenant, "p": policy},
                )
                cn.execute(
                    text(
                        "INSERT INTO mod_sla.sla_clocks (id, tenant_id, policy_id, target_id, subject_type, subject_reference, "
                        "dedup_key, kind, status, started_at, due_at) VALUES (:i, :t, :p, :g, 'ticket', 'x', 'k', 'RESOLUTION', "
                        "'RUNNING', now(), now())"
                    ),
                    {"i": clock, "t": tenant, "p": policy, "g": target},
                )
        finally:
            admin.dispose()
