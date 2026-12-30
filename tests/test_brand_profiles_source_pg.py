# ruff: noqa: E501
"""The brand source on real PostgreSQL, as the online role (row-level rules on).

Two resellers kept apart, the tenant's lock at each level, "as of", the product
default when no brand row exists, and ONE statement per read.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from dotmac_brand_profiles import (
    BrandDefaults,
    LockedFieldError,
    ProfileFields,
    UpsertTenantProfileCommand,
    activate_tenant_profile,
    brand_source,
    module,
    retire_tenant_profile,
    upsert_tenant_profile,
)
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.brand_identity import (
    BrandIdentityError,
    BrandScope,
    BrandSource,
    validate_brand_source,
)
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from tests.test_brand_profiles_versions_pg import _tenant, scratch

TENANT = BrandScope("tenant")
R1, R2 = uuid.uuid4(), uuid.uuid4()
ORG = uuid.uuid4()
SRC = brand_source(
    product_defaults=BrandDefaults(
        display_name="Product Co",
        product_name="Product Suite",
        support_email="help@example.com",
    )
)


@pytest.fixture(autouse=True)
def _audit(kept_catalogues: None) -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


@contextmanager
def online():
    """A scratch database plus an app_user session bound to a fresh tenant."""
    with scratch() as db:
        with db["setup"].begin() as conn:
            tenant = _tenant(conn, "alpha")
            other = _tenant(conn, "bravo")
        engine = create_engine(db["app_user"])
        session = Session(engine)
        session.execute(
            text("SELECT set_config('app.current_tenant', :t, false)"),
            {"t": str(tenant)},
        )
        try:
            yield session, tenant, other, db, engine
        finally:
            session.close()
            engine.dispose()


def save(
    session,
    tenant,
    code,
    level,
    scope_id=None,
    *,
    expected=None,
    above=(),
    lock=(),
    activate=False,
    **fields,
):
    pid = upsert_tenant_profile(
        session,
        UpsertTenantProfileCommand(
            command_id=uuid.uuid4().hex,
            tenant_id=tenant,
            scope_type=level,
            scope_id=scope_id,
            profile_code=code,
            fields=ProfileFields(**{"display_name": f"{code} brand", **fields}),
            saved_by="alice",
            expected_version=expected,
            above=above,
            lock=lock,
        ),
    )
    if activate:
        activate_tenant_profile(
            session,
            command_id=uuid.uuid4().hex,
            tenant_id=tenant,
            profile_id=pid,
            saved_by="alice",
            expected_version=(expected or 0) + 1,
        )
    session.commit()
    return pid


@contextmanager
def counting(engine):
    statements: list[str] = []

    def hook(conn, cursor, statement, parameters, context, executemany):
        if (
            statement.lstrip().upper().startswith(("SELECT", "WITH"))
            and "set_config" not in statement
        ):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", hook)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", hook)


def test_the_source_fits_the_kernel_contract_and_needs_a_named_default() -> None:
    assert isinstance(SRC, BrandSource)
    validate_brand_source(SRC)
    with pytest.raises(BrandIdentityError):
        BrandDefaults(display_name="  ")


def test_no_brand_row_gives_the_product_default_never_a_starter_name() -> None:
    with online() as (session, tenant, _other, _db, _engine):
        brand = SRC.resolve(session, tenant, [TENANT])
        assert brand.display_name == "Product Co"
        assert brand.product_name == "Product Suite"
        assert brand.version == 0
        assert set(brand.sources.values()) == {"product"}
        assert SRC.resolve(session, tenant).display_name == "Product Co"
        assert SRC.legal_identity(session, tenant, scope=TENANT) is None


def test_a_draft_is_not_a_brand_yet() -> None:
    with online() as (session, tenant, _o, _d, _e):
        save(session, tenant, "t", "tenant", support_phone="1")
        assert SRC.resolve(session, tenant, [TENANT]).display_name == "Product Co"


def test_two_resellers_stay_apart() -> None:
    with online() as (session, tenant, _o, _d, _e):
        save(session, tenant, "t", "tenant", activate=True, display_name="Tenant Co")
        save(
            session,
            tenant,
            "r1",
            "reseller",
            R1,
            activate=True,
            display_name="Reseller One",
            tagline="one",
        )
        save(
            session,
            tenant,
            "r2",
            "reseller",
            R2,
            activate=True,
            display_name="Reseller Two",
        )
        one = SRC.resolve(session, tenant, [BrandScope("reseller", str(R1)), TENANT])
        two = SRC.resolve(session, tenant, [BrandScope("reseller", str(R2)), TENANT])
        staff = SRC.resolve(session, tenant, [TENANT])
        assert (one.display_name, one.tagline) == ("Reseller One", "one")
        assert (two.display_name, two.tagline) == ("Reseller Two", None)
        assert staff.display_name == "Tenant Co"
        assert one.source_of("display_name") == "reseller"
        assert one.source_of("product_name") == "product"
        # an unknown reseller has no brand of its own: the tenant's shows
        unknown = SRC.resolve(
            session, tenant, [BrandScope("reseller", str(uuid.uuid4())), TENANT]
        )
        assert unknown.display_name == "Tenant Co"
        # a scope id must be an identifier, and a scope cannot repeat
        with pytest.raises(BrandIdentityError):
            SRC.resolve(session, tenant, [BrandScope("reseller", "not-an-id")])
        with pytest.raises(BrandIdentityError):
            SRC.resolve(session, tenant, [TENANT, TENANT])


def test_the_tenants_lock_holds_at_every_level_and_refuses_the_save() -> None:
    with online() as (session, tenant, _o, _d, _e):
        save(
            session,
            tenant,
            "t",
            "tenant",
            activate=True,
            support_phone="tenant-phone",
            lock=["support_phone"],
        )
        # level two: a reseller cannot save it
        with pytest.raises(LockedFieldError) as raised:
            save(
                session,
                tenant,
                "r1",
                "reseller",
                R1,
                above=[("tenant", None)],
                support_phone="mine",
            )
        assert raised.value.level == "tenant"
        session.rollback()
        # level three: nor an organisation under that reseller
        with pytest.raises(LockedFieldError):
            save(
                session,
                tenant,
                "o",
                "organisation",
                ORG,
                above=[("tenant", None), ("reseller", R1)],
                support_phone="mine",
            )
        session.rollback()
        # a value that got in while nothing was locked still loses to the lock
        r = save(
            session,
            tenant,
            "r2",
            "reseller",
            R2,
            activate=True,
            support_phone="reseller-phone",
        )
        assert r
        # (saved before the lock was checked: above omitted by a careless caller)
        got = SRC.resolve(session, tenant, [BrandScope("reseller", str(R2)), TENANT])
        assert got.support_phone == "tenant-phone"
        assert got.source_of("support_phone") == "tenant"
        # fields nobody locked still follow the narrowest scope
        assert got.display_name == "r2 brand"


def test_a_locking_tenant_without_a_value_leaves_the_field_to_the_product_default() -> (
    None
):
    with online() as (session, tenant, _o, _d, _e):
        save(session, tenant, "t", "tenant", activate=True, lock=["support_email"])
        save(
            session,
            tenant,
            "r1",
            "reseller",
            R1,
            activate=True,
            support_email="r@example.com",
        )
        got = SRC.resolve(session, tenant, [BrandScope("reseller", str(R1)), TENANT])
        assert got.support_email == "help@example.com"
        assert got.source_of("support_email") == "product"


def test_legal_identity_is_whole_per_scope_and_never_inherited() -> None:
    with online() as (session, tenant, _o, _d, _e):
        save(
            session,
            tenant,
            "t",
            "tenant",
            activate=True,
            legal_name="Tenant Ltd",
            legal_address={"city": "Lagos", "line1": "1 Road", "country": "NG"},
        )
        save(
            session,
            tenant,
            "r1",
            "reseller",
            R1,
            activate=True,
            legal_name="Reseller One Ltd",
        )  # name only
        save(
            session,
            tenant,
            "r2",
            "reseller",
            R2,
            activate=True,
            legal_name="Reseller Two Ltd",
            legal_address={"line1": "2 Street"},
        )
        mine = SRC.legal_identity(session, tenant, scope=TENANT)
        assert mine.legal_name == "Tenant Ltd"
        assert mine.legal_address == ("1 Road", "Lagos", "NG")
        assert (mine.level, mine.scope_id) == ("tenant", None)
        assert (
            SRC.legal_identity(session, tenant, scope=BrandScope("reseller", str(R1)))
            is None
        )
        two = SRC.legal_identity(session, tenant, scope=BrandScope("reseller", str(R2)))
        assert (two.legal_name, two.legal_address, two.scope_id) == (
            "Reseller Two Ltd",
            ("2 Street",),
            str(R2),
        )


def test_as_of_answers_for_the_time_asked_and_retiring_changes_the_version() -> None:
    with online() as (session, tenant, _o, _d, _e):
        pid = save(
            session,
            tenant,
            "t",
            "tenant",
            activate=True,
            display_name="Old Name",
            legal_name="Old Ltd",
            legal_address={"line1": "1"},
        )
        time.sleep(0.05)
        mark = datetime.now(UTC)
        time.sleep(0.05)
        save(
            session,
            tenant,
            "t",
            "tenant",
            expected=2,
            display_name="New Name",
            legal_name="New Ltd",
            legal_address={"line1": "1"},
        )
        now = SRC.resolve(session, tenant, [TENANT])
        then = SRC.resolve(session, tenant, [TENANT], as_of=mark)
        before_any = SRC.resolve(
            session, tenant, [TENANT], as_of=datetime(2000, 1, 1, tzinfo=UTC)
        )
        assert (now.display_name, then.display_name) == ("New Name", "Old Name")
        assert before_any.display_name == "Product Co"
        assert then.version < now.version
        assert (
            SRC.legal_identity(session, tenant, scope=TENANT, as_of=mark).legal_name
            == "Old Ltd"
        )
        assert SRC.legal_identity(session, tenant, scope=TENANT).legal_name == "New Ltd"
        retire_tenant_profile(
            session,
            command_id=uuid.uuid4().hex,
            tenant_id=tenant,
            profile_id=pid,
            saved_by="alice",
            expected_version=3,
        )
        session.commit()
        gone = SRC.resolve(session, tenant, [TENANT])
        assert gone.display_name == "Product Co"
        assert gone.version > now.version  # retiring is a change too
        assert SRC.legal_identity(session, tenant, scope=TENANT) is None
        assert (
            SRC.legal_identity(session, tenant, scope=TENANT, as_of=mark).legal_name
            == "Old Ltd"
        )


def test_one_statement_per_read_however_long_the_chain() -> None:
    with online() as (session, tenant, _o, _d, engine):
        save(session, tenant, "t", "tenant", activate=True)
        save(session, tenant, "r1", "reseller", R1, activate=True)
        save(session, tenant, "o", "organisation", ORG, activate=True)
        chain = [
            BrandScope("organisation", str(ORG)),
            BrandScope("reseller", str(R1)),
            TENANT,
        ]
        with counting(engine) as seen:
            SRC.resolve(session, tenant, chain)
        assert len(seen) == 1, seen
        with counting(engine) as seen:
            SRC.resolve(session, tenant, chain, as_of=datetime.now(UTC))
        assert len(seen) == 1
        with counting(engine) as seen:
            SRC.legal_identity(session, tenant, scope=TENANT)
        assert len(seen) == 1
        with counting(engine) as seen:
            SRC.resolve(session, tenant, [TENANT])  # no brand rows needed: still one
        assert len(seen) == 1


def test_another_tenants_brand_is_never_seen() -> None:
    with online() as (session, tenant, other, db, _e):
        save(session, tenant, "t", "tenant", activate=True, display_name="Alpha Co")
        with db["setup"].begin() as conn:
            head = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO mod_brand.brand_profiles (id, tenant_id, scope_type, profile_code, status, record_version) VALUES (:i, :t, 'tenant', 'b', 'active', 1)"
                ),
                {"i": head, "t": other},
            )
            conn.execute(
                text(
                    "INSERT INTO mod_brand.brand_profile_versions (id, tenant_id, profile_id, version, started_at, saved_by, status, display_name) VALUES (:i, :t, :p, 1, now(), 'x', 'active', 'Bravo Co')"
                ),
                {"i": uuid.uuid4(), "t": other, "p": head},
            )
        assert SRC.resolve(session, tenant, [TENANT]).display_name == "Alpha Co"
        # asking for the other tenant's id while bound to ours finds nothing
        assert SRC.resolve(session, other, [TENANT]).display_name == "Product Co"
