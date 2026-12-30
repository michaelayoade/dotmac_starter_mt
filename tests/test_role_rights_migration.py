"""0067 on a filled database: the copy, who becomes staff, and its refusals.

Requires real Postgres (`make test-db-up` / `make test-integration`).
"""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.permission_provisioning import catalogue_of_assembly
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.test_migration_split_rehearsals import (
    _upgrade,
    scratch_db,  # noqa: F401  (fixture)
)

BEFORE = "0065_address_codes"
REVISION = "0067_role_rights"


def _fill(url: str, roles: tuple[str, ...]) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """One company; one holder for each role, and one person with a sign-in and
    no role (a self-registered stranger)."""
    tenant = uuid.uuid4()
    people: dict[str, uuid.UUID] = {}
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:i, 'r', 'R')"),
            {"i": tenant},
        )
        for slug in (*roles, ""):
            party = uuid.uuid4()
            people[slug] = party
            conn.execute(
                text(
                    "INSERT INTO parties (id, tenant_id, party_type, display_name) "
                    "VALUES (:i, :t, 'person', 'P')"
                ),
                {"i": party, "t": tenant},
            )
            conn.execute(
                text(
                    "INSERT INTO user_credentials (id, tenant_id, party_id, "
                    "password_hash) VALUES (:i, :t, :p, 'x')"
                ),
                {"i": uuid.uuid4(), "t": tenant, "p": party},
            )
            if not slug:
                continue
            role = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO roles (id, tenant_id, slug, name) "
                    "VALUES (:i, :t, :s, :s)"
                ),
                {"i": role, "t": tenant, "s": slug},
            )
            conn.execute(
                text(
                    "INSERT INTO party_role_grants (id, tenant_id, party_id, role_id) "
                    "VALUES (:i, :t, :p, :r)"
                ),
                {"i": uuid.uuid4(), "t": tenant, "p": party, "r": role},
            )
    engine.dispose()
    return tenant, people


def _pairs(url: str, sql: str) -> set[tuple[object, object]]:
    engine = create_engine(url)
    with engine.connect() as conn:
        found = {(row[0], row[1]) for row in conn.execute(text(sql))}
    engine.dispose()
    return found


def test_the_copy_is_todays_rights_and_staff_follows_roles(scratch_db: str) -> None:  # noqa: F811
    from app.assembly import assembly

    catalogue = catalogue_of_assembly(assembly)
    _upgrade(scratch_db, BEFORE)
    _, people = _fill(
        scratch_db, ("admin", "made_up", "customers.reseller", "outside_fitter")
    )
    engine = create_engine(scratch_db)
    with engine.begin() as conn:
        # Has a role of the company's own AND a portal access: not staff by itself.
        conn.execute(
            text(
                "INSERT INTO portal_accesses (id, tenant_id, party_id, audience, "
                "email) SELECT gen_random_uuid(), tenant_id, id, 'installer', "
                "'out@example.com' FROM parties WHERE id = :p"
            ),
            {"p": people["outside_fitter"]},
        )
    engine.dispose()
    _upgrade(scratch_db, REVISION)

    held = _pairs(
        scratch_db,
        "SELECT r.slug, g.code FROM role_rights g JOIN roles r ON r.id = g.role_id",
    )
    for slug in ("admin", "made_up", "customers.reseller", "staff"):
        assert {c for s, c in held if s == slug} == catalogue.start_codes(slug)

    grants = _pairs(
        scratch_db,
        "SELECT g.party_id, r.slug FROM party_role_grants g "
        "JOIN roles r ON r.id = g.role_id",
    )
    staff = {party for party, slug in grants if slug == "staff"}
    assert staff == {people["admin"], people["made_up"]}
    assert not [slug for _, slug in grants if slug == "super_administrator"]


def test_a_role_already_named_like_the_super_role_stops_the_step(
    scratch_db: str,  # noqa: F811
) -> None:
    _upgrade(scratch_db, BEFORE)
    _fill(scratch_db, ("super_administrator",))
    with pytest.raises(ProgrammingError, match="already named super_administrator"):
        _upgrade(scratch_db, REVISION)
