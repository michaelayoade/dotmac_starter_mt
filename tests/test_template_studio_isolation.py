"""Tenant-isolation canary for the FIRST module schema (`mod_tstudio`).

Both of Template Studio's tables are tenant-scoped RLS tables created by
`ts_0001_templates`. This proves, against real Postgres, that:

- a tenant cannot READ another tenant's templates or versions;
- a tenant cannot INSERT a row stamped with another tenant's id (the policy's
  `WITH CHECK`);
- the composite `(tenant_id, template_id)` foreign key makes a cross-tenant
  version reference unrepresentable even when RLS is bypassed.

That last one is the reason the FK is composite rather than a plain
`template_id`, and it is checked as `app_admin` — RLS is not the only defence,
and a proof that only exercises RLS would not notice if the constraint were
quietly simplified.

Requires real Postgres (`make test-db-up` / `make test-integration`).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

# The schema is spelled LITERALLY in the SQL below, not interpolated: a
# canary that built its own table names could drift from the migration it
# is meant to prove, and the interpolation reads as an injection vector to
# every scanner that looks at it.
SCHEMA = "mod_tstudio"


@pytest.fixture(scope="module")
def tenant_engine() -> Generator[Engine, None, None]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — these tests require a real Postgres")
    engine = create_engine(url, future=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def tenant_sessionmaker(tenant_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=tenant_engine, autocommit=False, autoflush=False)


def _as_tenant(factory: sessionmaker[Session], tenant_id: uuid.UUID) -> Session:
    session = factory()
    session.execute(
        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )
    return session


def _insert_template(session: Session, *, tenant_id: uuid.UUID, slug: str) -> uuid.UUID:
    tid = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO mod_tstudio.templates "
            "(id, tenant_id, slug, channel, context, name, is_active) "
            "VALUES (:id, :tenant_id, :slug, 'email', 'default', :slug, true)"
        ),
        {"id": str(tid), "tenant_id": str(tenant_id), "slug": slug},
    )
    return tid


def _insert_version(
    session: Session, *, tenant_id: uuid.UUID, template_id: uuid.UUID
) -> uuid.UUID:
    vid = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO mod_tstudio.template_versions "
            "(id, tenant_id, template_id, version, body, variables) "
            "VALUES (:id, :tenant_id, :template_id, 1, 'hello', '[]'::jsonb)"
        ),
        {"id": str(vid), "tenant_id": str(tenant_id), "template_id": str(template_id)},
    )
    return vid


def test_template_in_tenant_a_is_invisible_to_tenant_b(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        tid = _insert_template(a, tenant_id=tenant_a.id, slug="welcome-a")
        a.commit()
    finally:
        a.close()

    try:
        b = _as_tenant(tenant_sessionmaker, tenant_b.id)
        try:
            rows = b.execute(
                text("SELECT id FROM mod_tstudio.templates WHERE id = :id"),
                {"id": str(tid)},
            ).fetchall()
            assert rows == []  # tenant B: invisible
        finally:
            b.rollback()
            b.close()

        a2 = _as_tenant(tenant_sessionmaker, tenant_a.id)
        try:
            row = a2.execute(
                text("SELECT id FROM mod_tstudio.templates WHERE id = :id"),
                {"id": str(tid)},
            ).fetchone()
            assert row is not None  # tenant A: visible
        finally:
            a2.rollback()
            a2.close()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


def test_version_in_tenant_a_is_invisible_to_tenant_b(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        tid = _insert_template(a, tenant_id=tenant_a.id, slug="welcome-versions")
        vid = _insert_version(a, tenant_id=tenant_a.id, template_id=tid)
        a.commit()
    finally:
        a.close()

    try:
        b = _as_tenant(tenant_sessionmaker, tenant_b.id)
        try:
            rows = b.execute(
                text("SELECT id FROM mod_tstudio.template_versions WHERE id = :id"),
                {"id": str(vid)},
            ).fetchall()
            assert rows == []
        finally:
            b.rollback()
            b.close()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


def test_with_check_denies_a_cross_tenant_template_insert(
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    """Tenant B cannot INSERT a template stamped with tenant A's id."""
    b = _as_tenant(tenant_sessionmaker, tenant_b.id)
    try:
        with pytest.raises(DBAPIError, match="row-level security"):
            _insert_template(b, tenant_id=tenant_a.id, slug="smuggled")
    finally:
        b.rollback()
        b.close()


def test_with_check_denies_a_cross_tenant_version_insert(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        tid = _insert_template(a, tenant_id=tenant_a.id, slug="welcome-wc")
        a.commit()
    finally:
        a.close()

    try:
        b = _as_tenant(tenant_sessionmaker, tenant_b.id)
        try:
            with pytest.raises(DBAPIError, match="row-level security"):
                _insert_version(b, tenant_id=tenant_a.id, template_id=tid)
        finally:
            b.rollback()
            b.close()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


def test_composite_fk_blocks_a_cross_tenant_version_even_as_admin(
    admin_session: Session,
    tenant_a,
    tenant_b,
) -> None:
    """RLS is not the only defence.

    Run as `app_admin` (RLS bypassed) to isolate the CONSTRAINT: a version row
    stamped with tenant B but pointing at tenant A's template must violate the
    composite `(tenant_id, template_id)` foreign key. A plain single-column FK
    would happily accept this row.
    """
    tid = uuid.uuid4()
    admin_session.execute(
        text(
            "INSERT INTO mod_tstudio.templates "
            "(id, tenant_id, slug, channel, context, name, is_active) "
            "VALUES (:id, :tenant_id, 'fk-probe', 'email', 'default', 'FK probe', true)"
        ),
        {"id": str(tid), "tenant_id": str(tenant_a.id)},
    )
    admin_session.commit()
    try:
        with pytest.raises(IntegrityError):
            admin_session.execute(
                text(
                    "INSERT INTO mod_tstudio.template_versions "
                    "(id, tenant_id, template_id, version, body, variables) "
                    "VALUES (:id, :tenant_id, :template_id, 1, 'x', '[]'::jsonb)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tenant_id": str(tenant_b.id),
                    "template_id": str(tid),
                },
            )
        admin_session.rollback()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


# ── `html_body` (ts_0004): the new column inherits the table's isolation ─────

_SECRET_HTML = "<p>tenant A's confidential html part</p>"


def test_html_body_in_tenant_a_is_invisible_and_unwritable_by_tenant_b(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        tid = _insert_template(a, tenant_id=tenant_a.id, slug="welcome-html")
        vid = uuid.uuid4()
        a.execute(
            text(
                "INSERT INTO mod_tstudio.template_versions "
                "(id, tenant_id, template_id, version, body, html_body, variables) "
                "VALUES (:id, :tenant_id, :template_id, 1, 'text', :html, '[]'::jsonb)"
            ),
            {
                "id": str(vid),
                "tenant_id": str(tenant_a.id),
                "template_id": str(tid),
                "html": _SECRET_HTML,
            },
        )
        a.commit()
    finally:
        a.close()

    try:
        b = _as_tenant(tenant_sessionmaker, tenant_b.id)
        try:
            # Neither the row nor the column is reachable by any projection.
            assert (
                b.execute(
                    text(
                        "SELECT html_body FROM mod_tstudio.template_versions "
                        "WHERE id = :id"
                    ),
                    {"id": str(vid)},
                ).fetchall()
                == []
            )
            assert (
                b.execute(
                    text(
                        "SELECT count(*) FROM mod_tstudio.template_versions "
                        "WHERE html_body = :html"
                    ),
                    {"html": _SECRET_HTML},
                ).scalar_one()
                == 0
            )
            # Nor writable: the policy hides the row from UPDATE as well.
            updated = b.execute(
                text(
                    "UPDATE mod_tstudio.template_versions SET html_body = '<p>x</p>' "
                    "WHERE id = :id"
                ),
                {"id": str(vid)},
            )
            assert updated.rowcount == 0
        finally:
            b.rollback()
            b.close()

        a2 = _as_tenant(tenant_sessionmaker, tenant_a.id)
        try:
            assert (
                a2.execute(
                    text(
                        "SELECT html_body FROM mod_tstudio.template_versions "
                        "WHERE id = :id"
                    ),
                    {"id": str(vid)},
                ).scalar_one()
                == _SECRET_HTML
            )  # tenant A still reads its own, untouched
        finally:
            a2.rollback()
            a2.close()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


# ── `layout_slug` (ts_0005): the new column inherits the table's isolation ────


def test_layout_slug_in_tenant_a_is_invisible_and_unwritable_by_tenant_b(
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        tid = _insert_template(a, tenant_id=tenant_a.id, slug="welcome-layout")
        vid = uuid.uuid4()
        a.execute(
            text(
                "INSERT INTO mod_tstudio.template_versions "
                "(id, tenant_id, template_id, version, body, layout_slug, variables) "
                "VALUES (:id, :tenant_id, :template_id, 1, 'text', 'brand-a', "
                "'[]'::jsonb)"
            ),
            {"id": str(vid), "tenant_id": str(tenant_a.id), "template_id": str(tid)},
        )
        a.commit()
    finally:
        a.close()

    try:
        b = _as_tenant(tenant_sessionmaker, tenant_b.id)
        try:
            assert (
                b.execute(
                    text(
                        "SELECT count(*) FROM mod_tstudio.template_versions "
                        "WHERE layout_slug = 'brand-a'"
                    )
                ).scalar_one()
                == 0
            )
            updated = b.execute(
                text(
                    "UPDATE mod_tstudio.template_versions SET layout_slug = 'x' "
                    "WHERE id = :id"
                ),
                {"id": str(vid)},
            )
            assert updated.rowcount == 0
        finally:
            b.rollback()
            b.close()

        a2 = _as_tenant(tenant_sessionmaker, tenant_a.id)
        try:
            assert (
                a2.execute(
                    text(
                        "SELECT layout_slug FROM mod_tstudio.template_versions "
                        "WHERE id = :id"
                    ),
                    {"id": str(vid)},
                ).scalar_one()
                == "brand-a"
            )
        finally:
            a2.rollback()
            a2.close()
    finally:
        admin_session.execute(
            text("DELETE FROM mod_tstudio.templates WHERE id = :id"), {"id": str(tid)}
        )
        admin_session.commit()


# ── Notice tables (ts_0006) ──────────────────────────────────────────────────

_NOTICE_ROWS = {
    "notice_rules": (
        "(id, tenant_id, notice_code, enabled, channels, audiences, roles, "
        "may_opt_out) VALUES (:id, :tenant_id, 'a.b', true, '{}'::jsonb, "
        "'[]'::jsonb, '[]'::jsonb, true)"
    ),
    "notice_opt_outs": (
        "(id, tenant_id, party_id, notice_code, channel) "
        "VALUES (:id, :tenant_id, :id, 'a.b', 'email')"
    ),
    "notice_messages": (
        "(id, tenant_id, notice_code, dedupe_key, party_id, channel, status) "
        "VALUES (:id, :tenant_id, 'a.b', 'k', :id, 'email', 'queued')"
    ),
}


@pytest.mark.parametrize("table", sorted(_NOTICE_ROWS))
def test_notice_rows_of_one_tenant_are_closed_to_another(
    table: str,
    admin_session: Session,
    tenant_a,
    tenant_b,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    insert = text(f"INSERT INTO mod_tstudio.{table} {_NOTICE_ROWS[table]}")
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        a.execute(insert, {"id": str(uuid.uuid4()), "tenant_id": str(tenant_a.id)})
        a.commit()
    finally:
        a.close()

    count = text(f"SELECT count(*) FROM mod_tstudio.{table}")  # noqa: S608
    b = _as_tenant(tenant_sessionmaker, tenant_b.id)
    try:
        assert b.execute(count).scalar_one() == 0
        delete = text(f"DELETE FROM mod_tstudio.{table}")  # noqa: S608
        assert b.execute(delete).rowcount == 0
        with pytest.raises(ProgrammingError, match="row-level security"):
            b.execute(insert, {"id": str(uuid.uuid4()), "tenant_id": str(tenant_a.id)})
    finally:
        b.rollback()
        b.close()

    a2 = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        assert a2.execute(count).scalar_one() == 1
    finally:
        a2.close()


def test_raise_notice_queues_a_kernel_dispatch_as_the_application_role(
    admin_session: Session,
    tenant_a,
    tenant_sessionmaker: sessionmaker[Session],
) -> None:
    """The grants a raise needs: module tables and the kernel's dispatch and
    outbox tables, all as `app_user` under the tenant's row security."""
    from dotmac_kernel.models import Party
    from dotmac_template_studio import NoticeType, raise_notice, service

    notice = NoticeType(
        code="proof.sent",
        label="Proof",
        variables=("ref",),
        audiences=("requester",),
    )
    a = _as_tenant(tenant_sessionmaker, tenant_a.id)
    try:
        person = Party(
            tenant_id=tenant_a.id,
            party_type="person",
            display_name="P",
            email=f"p-{uuid.uuid4().hex[:8]}@example.test",
        )
        a.add(person)
        a.flush()
        from dotmac_template_studio.notices import register_notice_contexts

        register_notice_contexts((notice,))
        template = service.create_template(
            a,
            tenant_a.id,
            slug="proof-sent",
            channel="email",
            context=notice.code,
            name="Proof",
        )
        version = service.create_version(
            a, tenant_a.id, template.id, body="Ref {ref}", subject="Proof"
        )
        service.publish_version(
            a, tenant_a.id, template.id, version.version, actor_party_id=None
        )
        kwargs = {
            "key": "one",
            "values": {"ref": "R-1"},
            "audiences": {"requester": [person.id]},
        }
        assert raise_notice(a, tenant_a.id, notice, **kwargs) == 1
        assert raise_notice(a, tenant_a.id, notice, **kwargs) == 0
        for counted in (
            "SELECT count(*) FROM public.communication_dispatches",
            "SELECT count(*) FROM public.outbox_events "
            "WHERE event_type = 'delivery.dispatch.v1'",
        ):
            assert a.execute(text(counted)).scalar_one() == 1
    finally:
        a.rollback()
        a.close()
