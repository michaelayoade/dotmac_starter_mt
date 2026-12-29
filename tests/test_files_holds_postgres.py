"""PostgreSQL proofs for holds, declared uses, takeover and clean-up."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_files import (
    FileHeld,
    FileInUse,
    FileState,
    attach_file,
    deletion_target,
    finalize_purge,
    list_holds,
    place_hold,
    release_hold,
    request_deletion,
    request_unused_deletions,
    retained_originals,
)
from dotmac_files.cleanup import CLEANUP_JOBS
from dotmac_files.manifest import module as files
from dotmac_files.uses import FileUse
from dotmac_kernel import audit_actions
from dotmac_kernel.cache import TenantScope
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.file_use_support import declared
from tests.test_files_links_postgres import (
    BOTH,
    NOW,
    ModulePlane,
    _config,
    _file,
    _session,
    _tenant,
    scratch,  # noqa: F401  (fixture)
)

LATER = datetime.now(UTC) + timedelta(days=40)


def _hold(db, tenant_id: uuid.UUID, file_id: uuid.UUID):
    return place_hold(
        db,
        scope=TenantScope(tenant_id),
        file_id=file_id,
        reason="audit",
        placed_by=uuid.uuid4(),
        now=NOW,
    )


def test_holds_are_isolated_and_cannot_be_rewritten_or_removed(scratch) -> None:  # noqa: F811
    admin_url, app_url = scratch(BOTH)
    mine, other = _tenant(admin_url), _tenant(admin_url)
    file_id = _file(app_url, mine)
    with _session(app_url, mine) as db:
        hold = _hold(db, mine, file_id)
        db.commit()
        with pytest.raises(FileHeld):
            request_deletion(db, scope=TenantScope(mine), file_id=file_id, now=NOW)
    with _session(app_url, other) as db:
        assert db.scalar(text("SELECT count(*) FROM mod_files.file_holds")) == 0
        assert (
            release_hold(
                db,
                scope=TenantScope(other),
                hold_id=hold.hold_id,
                released_by=uuid.uuid4(),
                now=NOW,
            )
            is None
        )
    for statement in (
        "UPDATE mod_files.file_holds SET reason = 'x'",
        "DELETE FROM mod_files.file_holds",
        "SELECT * FROM mod_files.platform_file_holds",
    ):
        with _session(app_url, mine) as db, pytest.raises(DBAPIError, match="denied"):
            db.execute(text(statement))
    with _session(app_url, mine) as db:
        released = release_hold(
            db,
            scope=TenantScope(mine),
            hold_id=hold.hold_id,
            released_by=uuid.uuid4(),
            now=NOW,
        )
        db.commit()
    assert released is not None and released.released_at is not None
    with _session(app_url, mine) as db:
        assert len(list_holds(db, scope=TenantScope(mine), file_id=file_id)) == 1
        stored = request_deletion(db, scope=TenantScope(mine), file_id=file_id, now=NOW)
        assert stored.state == FileState.DELETION_PENDING


def test_clean_up_runs_as_the_online_role_under_row_security(scratch) -> None:  # noqa: F811
    admin_url, app_url = scratch(BOTH)
    mine, other = _tenant(admin_url), _tenant(admin_url)
    use = FileUse(
        code="pg.receipt",
        label="Receipt",
        extensions=(".pdf",),
        max_bytes=4096,
        unused_after_days=30,
    )
    with declared(use):
        unused, linked, theirs = (
            _file(app_url, mine),
            _file(app_url, mine),
            _file(app_url, other),
        )
        engine = create_engine(admin_url)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE mod_files.stored_files SET use_code = 'pg.receipt'")
            )
        engine.dispose()
        with _session(app_url, mine) as db:
            attach_file(
                db,
                scope=TenantScope(mine),
                file_id=linked,
                record_type="expenses.claim",
                record_id=uuid.uuid4(),
                now=NOW,
            )
            marked = request_unused_deletions(db, scope=TenantScope(mine), now=LATER)
            db.commit()
            assert marked == 1
            with pytest.raises(FileInUse):
                request_deletion(db, scope=TenantScope(mine), file_id=linked, now=NOW)
        engine = create_engine(admin_url)
        with engine.connect() as conn:
            states = dict(
                conn.execute(text("SELECT id, state FROM mod_files.stored_files"))
                .tuples()
                .all()
            )
        engine.dispose()
        assert states[unused] == "deletion_pending"
        assert states[linked] == states[theirs] == "available"
        assert [job.code for job in CLEANUP_JOBS] == ["file_cleanup"]


def test_tenant_only_has_no_platform_hold_table_and_downgrades(scratch) -> None:  # noqa: F811
    from alembic import command

    admin_url, _ = scratch((ModulePlane.TENANT,))
    engine = create_engine(admin_url)
    query = text("SELECT to_regclass(:name) IS NOT NULL")
    with engine.connect() as conn:
        assert conn.execute(query, {"name": "mod_files.file_holds"}).scalar()
        assert not conn.execute(
            query, {"name": "mod_files.platform_file_holds"}
        ).scalar()
    command.downgrade(_config((ModulePlane.TENANT,)), "fi_0004_uploader")
    with engine.connect() as conn:
        assert not conn.execute(query, {"name": "mod_files.file_holds"}).scalar()
        assert not conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = "
                "'mod_files' AND column_name IN ('use_code', 'taken_over_at')"
            )
        ).first()
    command.upgrade(_config((ModulePlane.TENANT,)), "heads")
    with engine.connect() as conn:
        assert conn.execute(query, {"name": "mod_files.file_holds"}).scalar()
    engine.dispose()


def test_purging_a_taken_over_row_is_audited_as_the_online_role(
    scratch,  # noqa: F811
    monkeypatch,
) -> None:
    admin_url, app_url = scratch(BOTH)
    mine = _tenant(admin_url)
    file_id = _file(app_url, mine)
    engine = create_engine(admin_url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE mod_files.stored_files SET taken_over_at = now()"))
    engine.dispose()
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        audit_actions.AuditActionRegistry.from_manifests([files]),
    )
    with _session(app_url, mine) as db:
        scope = TenantScope(mine)
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)
        target = deletion_target(db, scope=scope, file_id=file_id)
        finalize_purge(db, target=target, now=NOW)
        db.commit()
    with _session(app_url, mine) as db:
        assert [r.file_id for r in retained_originals(db, scope=scope)] == [file_id]
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM public.audit_events "
                    "WHERE action = 'files.file.original_retained'"
                )
            )
            == 1
        )


def test_later_clean_up_runs_reach_files_behind_the_held_ones(
    scratch,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_url, app_url = scratch(BOTH)
    mine = _tenant(admin_url)
    use = FileUse(
        code="pg.receipt",
        label="Receipt",
        extensions=(".pdf",),
        max_bytes=4096,
        unused_after_days=30,
    )
    with declared(use):
        ids = [_file(app_url, mine) for _ in range(12)]
        engine = create_engine(admin_url)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE mod_files.stored_files SET use_code = 'pg.receipt'")
            )
        engine.dispose()
        monkeypatch.setattr(
            "dotmac_files.cleanup.is_referenced",
            lambda db, *, tenant_id, file_id: file_id != ids[-1],
        )
        monkeypatch.setattr("dotmac_files.cleanup.HELD_PER_RUN", 3)
        marked = 0
        for run in range(8):
            with _session(app_url, mine) as db:
                marked += request_unused_deletions(
                    db,
                    scope=TenantScope(mine),
                    now=LATER + timedelta(hours=6 * run),
                )
                db.commit()
        assert marked == 1
