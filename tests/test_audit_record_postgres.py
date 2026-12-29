"""Recorded tables with the recycle bin and a migration backfill, on PostgreSQL.

The probe table, its removal declaration and its removal guard are made for the
test and taken away again; the other registered guards are put back.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import UnrecordedWriteError, set_audit_actor
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.db import tenant_session
from dotmac_kernel.migrations.recorded import recording_migrations
from dotmac_kernel.recycle_bin import (
    HIDE_DELETED,
    BinMarked,
    deleted_visible,
    mark_deleted,
    remove_record,
    restore_marked,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TABLE = "audit_bin_probe"


class _Base(DeclarativeBase):
    pass


@audited()
class _Probe(_Base, BinMarked):
    __tablename__ = TABLE

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid())
    name: Mapped[str] = mapped_column(sa.String(40))
    notes: Mapped[str] = mapped_column(sa.Text(), default="")


_GUARD = f"{TABLE}_guard"


@pytest.fixture
def probe(admin_engine: sa.Engine) -> Iterator[None]:
    with admin_engine.begin() as db:
        _Base.metadata.create_all(db)
        for statement in (
            f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY {TABLE}_tenant ON {TABLE} "
            "USING (tenant_id = public.app_current_tenant_id())",
            f"CREATE POLICY {TABLE}_hide_deleted ON {TABLE} "
            f"AS RESTRICTIVE USING {HIDE_DELETED}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO app_user",
            f"GRANT SELECT, UPDATE, DELETE ON {TABLE} TO app_admin",
            f"CREATE FUNCTION public.{_GUARD}(uuid, uuid, uuid, uuid[]) "
            "RETURNS TABLE (refusal text, action text, entity_type text, "
            "entity_id text, actor uuid) LANGUAGE sql AS "
            "$$ SELECT NULL::text, 'probe.removed'::text, 'audit_bin_probe'::text, "
            "$3::text, NULL::uuid $$",
            "CREATE TABLE saved_guards AS SELECT * FROM record_removal_guards",
            "DELETE FROM record_removal_guards",
            f"INSERT INTO record_removal_guards VALUES ('public', '{_GUARD}')",  # noqa: S608
            f"INSERT INTO record_removal_tables VALUES "  # noqa: S608
            f"('public', '{TABLE}', '', '', '', NULL, NULL, 0)",
        ):
            db.execute(sa.text(statement))
    yield
    with admin_engine.begin() as db:
        for statement in (
            "DELETE FROM record_removal_guards",
            "INSERT INTO record_removal_guards SELECT * FROM saved_guards",
            "DROP TABLE saved_guards",
            f"DELETE FROM record_removal_tables WHERE record_table = '{TABLE}'",  # noqa: S608
            f"DROP FUNCTION public.{_GUARD}(uuid, uuid, uuid, uuid[])",
            f"DROP TABLE {TABLE}",
        ):
            db.execute(sa.text(statement))


def _events(admin_engine: sa.Engine, tenant: UUID) -> list:
    with admin_engine.connect() as db:
        return db.execute(
            sa.select(AuditEvent.__table__)
            .where(AuditEvent.tenant_id == tenant)
            .order_by(AuditEvent.created_at)
        ).all()


def _make(tenant: UUID) -> UUID:
    with tenant_session(tenant) as db:
        set_audit_actor(db, actor_type="user", actor_id="ada")
        row = _Probe(tenant_id=tenant, name="one", notes="said in private")
        db.add(row)
        db.flush()
        return row.id


def test_the_bin_and_the_recorder_work_together(
    probe: None, admin_engine: sa.Engine, tenant_a
) -> None:
    tenant, scope, entry = tenant_a.id, TenantScope(tenant_a.id), uuid4()
    record = _make(tenant)
    for step in ("delete", "restore", "delete", "remove"):
        with tenant_session(tenant) as db:
            set_audit_actor(db, actor_type="user", actor_id="ada")
            with deleted_visible(db):
                if step == "delete":
                    now = datetime.now(UTC)
                    where = _Probe.id == record
                    assert mark_deleted(
                        db, scope, _Probe, where, entry_id=entry, now=now
                    )
                elif step == "restore":
                    assert restore_marked(db, scope, entry, _Probe) == 1
                else:
                    remove_record(db, scope, _Probe, record)
    events = [e for e in _events(admin_engine, tenant) if e.entity_id == str(record)]
    actions = [e.action for e in events]
    # Earlier lines stay; the permanent removal leaves exactly its own one.
    assert sorted(actions) == sorted(
        ["record.created", *["record.changed"] * 3, "probe.removed"]
    )
    assert [e.details for e in events if e.action == "probe.removed"] == [{}]
    assert "said in private" not in str([e.details for e in events])


def test_a_migration_leaves_one_line_per_organisation(
    probe: None, admin_engine: sa.Engine, tenant_a
) -> None:
    tenant = tenant_a.id
    _make(tenant)
    _make(tenant)
    before = len(_events(admin_engine, tenant))
    update = f"UPDATE {TABLE} SET name = 'filled'"  # noqa: S608
    remove = f"DELETE FROM {TABLE}"  # noqa: S608
    step = SimpleNamespace(up_revision_id="0099_probe")
    with admin_engine.connect() as connection:
        with pytest.raises(UnrecordedWriteError):
            connection.execute(sa.text(update))
        connection.rollback()
        with recording_migrations(connection) as applied:
            connection.execute(sa.text(update))
            connection.execute(sa.text(remove))  # the organisation's last rows
            applied(step=step, ctx=None, heads=(), run_args={})
        with pytest.raises(UnrecordedWriteError):
            connection.execute(sa.text(update))
        connection.commit()
    added = _events(admin_engine, tenant)[before:]
    assert [(e.action, e.entity_type, e.actor_label) for e in added] == [
        ("record.migrated", TABLE, "changed by migration 0099_probe")
    ]
