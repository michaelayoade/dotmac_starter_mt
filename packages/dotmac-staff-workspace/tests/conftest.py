"""Test fixtures for dotmac-staff-workspace.

Needs a real PostgreSQL migrated with the kernel lineage and the roles
`app_admin` (owner), `app_user` and `platform_api`. Set, before running:

    TEST_DATABASE_URL            runtime role (app_user)
    TEST_PLATFORM_DATABASE_URL   platform role (platform_api)
    TEST_MIGRATION_DATABASE_URL  owner role (app_admin); used only to create
                                 and delete the test's own tenants and people

Nothing here is a real credential: every password is generated per test run.
No password is ever printed, logged, put in an argument or an environment
variable of a child process.
"""

from __future__ import annotations

import os
import re
import secrets
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

_REQUIRED = (
    "TEST_DATABASE_URL",
    "TEST_PLATFORM_DATABASE_URL",
    "TEST_MIGRATION_DATABASE_URL",
)
HAVE_DATABASE = all(os.getenv(name) for name in _REQUIRED)

if HAVE_DATABASE:
    # Kernel settings are read once at import: pin them before any import of it.
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    os.environ["PLATFORM_DATABASE_URL"] = os.environ["TEST_PLATFORM_DATABASE_URL"]
    #: What these tests run under. The kernel reads settings once, so they are
    #: also applied to the settings object around each module below.
    _SETTINGS = {
        "PLATFORM_ROOT_DOMAIN": "localhost",
        "ENVIRONMENT": "dev",
        "SEED_ON_STARTUP": "false",
        "WEB_ENABLED": "true",
        "JWT_SECRET": secrets.token_urlsafe(48),
        "SESSION_HASH_SECRET": secrets.token_urlsafe(48),
        "CSRF_SECRET": secrets.token_urlsafe(48),
        "ANONYMOUS_RATE_LIMIT_ROUTES": "POST /admin/login, POST /auth/login, "
        "POST /auth/register",
        "ANONYMOUS_RATE_LIMIT_REQUESTS": "1000",
        "ANONYMOUS_RATE_LIMIT_WINDOW_SECONDS": "60",
        "ANONYMOUS_RATE_LIMIT_STORE": "memory",
        "ANONYMOUS_RATE_LIMIT_KEY_SECRET": secrets.token_urlsafe(48),
        "RATE_LIMIT_REQUESTS": "100000",
        "TRUSTED_HOSTS": "*.localhost,localhost,testserver",
    }
    os.environ.update(_SETTINGS)

needs_database = pytest.mark.skipif(
    not HAVE_DATABASE, reason="TEST_*_DATABASE_URL not set; needs a real PostgreSQL"
)


# ---------------------------------------------------------------------------
# Fixtures (imports of the kernel happen lazily, after the env above is set)
# ---------------------------------------------------------------------------


@dataclass
class Tenant:
    id: uuid.UUID
    slug: str

    @property
    def host(self) -> str:
        return f"{self.slug}.localhost"


@pytest.fixture(scope="session")
def admin_engine():
    if not HAVE_DATABASE:
        pytest.skip("TEST_*_DATABASE_URL not set; needs a real PostgreSQL")
    from sqlalchemy import create_engine

    engine = create_engine(
        os.environ["TEST_MIGRATION_DATABASE_URL"], hide_parameters=True, echo=False
    )
    yield engine
    engine.dispose()


@pytest.fixture(scope="module", autouse=True)
def _own_process_state() -> Iterator[None]:
    """These tests compose their own application. Each module starts without
    another composition's catalogues and bindings, and puts them back after."""
    if not HAVE_DATABASE:
        yield
        return
    import staff_auth_harness  # noqa: F401  import-time registrations stay
    from dotmac_kernel.config import Settings, settings
    from dotmac_kernel.prerequisites import install_prerequisite_bindings

    from tests.process_catalogues import restored_process_catalogues

    with restored_process_catalogues(), pytest.MonkeyPatch.context() as patch:
        for name, value in _SETTINGS.items():
            patch.setenv(name, value)
        own = Settings()
        for name in _SETTINGS:
            if hasattr(settings, name.lower()):
                patch.setattr(settings, name.lower(), getattr(own, name.lower()))
        install_prerequisite_bindings(())
        yield


@pytest.fixture(scope="module")
def app():
    if not HAVE_DATABASE:
        pytest.skip("TEST_*_DATABASE_URL not set; needs a real PostgreSQL")
    import staff_auth_harness
    from dotmac_kernel import create_app

    return create_app(staff_auth_harness.assembly)


@pytest.fixture
def make_tenant(admin_engine) -> Iterator[Callable[[], Tenant]]:
    """Each call creates a tenant with a fresh slug (so a fresh rate-limit key)."""
    from sqlalchemy import text

    created: list[uuid.UUID] = []

    def _make() -> Tenant:
        slug = "t" + secrets.token_hex(5)
        tid = uuid.uuid4()
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tenants (id, slug, name, is_active) "
                    "VALUES (:i, :s, :n, true)"
                ),
                {"i": tid, "s": slug, "n": "Test " + slug},
            )
        created.append(tid)
        # These tests are about the password. The second step for the admin role
        # is switched off here and proved in test_staff_auth_second_step.py.
        with admin_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO second_step_role_rules "
                    "(id, tenant_id, role_slug, rule) "
                    "VALUES (:i, :t, 'admin', 'off')"
                ),
                {"i": uuid.uuid4(), "t": tid},
            )
        return Tenant(tid, slug)

    yield _make
    with admin_engine.begin() as conn:
        for tid in created:
            conn.execute(text("DELETE FROM tenants WHERE id = :i"), {"i": tid})


@pytest.fixture
def make_person(admin_engine):
    """Create a person (and optionally a credential and the admin role grant)."""
    from dotmac_kernel.models import (
        Party,
        PartyPerson,
        PartyRoleGrant,
        PartyType,
        Role,
        UserCredential,
    )
    from dotmac_kernel.security import hash_password
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    def _make(
        tenant: Tenant,
        email: str,
        password: str | None,
        *,
        active: bool = True,
        grant: bool = True,
        password_hash: str | None = None,
        party_type: str = "person",
    ) -> uuid.UUID:
        with Session(admin_engine) as db:
            party = Party(
                tenant_id=tenant.id,
                party_type=PartyType(party_type),
                display_name="Test Person",
                email=email,
                is_active=active,
            )
            db.add(party)
            db.flush()
            if party_type == "person":
                db.add(
                    PartyPerson(
                        party_id=party.id, first_name="Test", last_name="Person"
                    )
                )
            if password is not None or password_hash is not None:
                db.add(
                    UserCredential(
                        tenant_id=tenant.id,
                        party_id=party.id,
                        password_hash=password_hash or hash_password(password or ""),
                    )
                )
            if grant:
                role = db.scalars(
                    select(Role).where(
                        Role.tenant_id == tenant.id, Role.slug == "admin"
                    )
                ).first()
                if role is None:
                    role = Role(tenant_id=tenant.id, slug="admin", name="Admin")
                    db.add(role)
                    db.flush()
                db.add(
                    PartyRoleGrant(
                        tenant_id=tenant.id, party_id=party.id, role_id=role.id
                    )
                )
            db.commit()
            return party.id

    return _make


def generated_password() -> str:
    return "pw-" + secrets.token_urlsafe(18)


_CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture
def client_for(app):
    from fastapi.testclient import TestClient

    def _client(tenant: Tenant) -> TestClient:
        return TestClient(
            app,
            base_url=f"http://{tenant.host}",
            headers={"Host": tenant.host},
            follow_redirects=False,
        )

    return _client


def csrf_token(client) -> str:
    """Fetch the login page (sets the signed CSRF cookie); read the form token."""
    page = client.get("/admin/login")
    assert page.status_code == 200, page.status_code
    found = _CSRF.search(page.text)
    assert found, "login page carries no csrf token"
    return found.group(1)


def sign_in(client, email: str, password: str, *, next_url: str | None = None):
    form = {"username": email, "password": password, "csrf_token": csrf_token(client)}
    if next_url is not None:
        form["next"] = next_url
    return client.post("/admin/login", data=form)
