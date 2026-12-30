"""0082 on a filled database. Its two uniques are wider than what stood before
(an id, and a grant's id, were each unique alone), so no row of before can be
refused by them; the new key of a push address can refuse one, and does.

Requires real Postgres (`make test-db-up` / `make test-integration`). Not run.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from tests.test_migration_split_rehearsals import (
    _downgrade,
    _kernel_only_locations,
    _upgrade,
    scratch_db,  # noqa: F401  (fixture)
)

BEFORE = "0081_platform_first_link"
REVISION = "0082_keys_name_the_company"
_ROWS = (
    "SELECT tenant_id, session_id::text FROM auth_push_addresses "
    "UNION ALL SELECT tenant_id, grant_id::text FROM party_role_grant_history "
    "ORDER BY 1, 2"
)


def _move(url: str, to: str) -> None:
    step = _upgrade if to == REVISION else _downgrade
    step(url, to, version_locations=_kernel_only_locations())


def _do(url: str, *statements: tuple[str, dict[str, object]]) -> None:
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            for statement, values in statements:
                conn.execute(text(statement), values)
    finally:
        engine.dispose()


def _read(url: str, sql: str) -> list[tuple[object, ...]]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql))]
    finally:
        engine.dispose()


def _ended(tenant: UUID, person: UUID, role: UUID, grant: UUID):
    return (
        "INSERT INTO party_role_grant_history (id, tenant_id, grant_id, party_id, "
        "role_id, role_slug, role_name, given_at, ended_at, job) VALUES "
        "(gen_random_uuid(), :t, :g, :p, :r, 'r', 'R', now(), now(), 'a test')",
        {"t": tenant, "g": grant, "p": person, "r": role},
    )


def _address(tenant: UUID, person: UUID, session: UUID):
    return (
        "INSERT INTO auth_push_addresses (id, tenant_id, party_id, session_id, "
        "address_hash, address_sealed) VALUES "
        "(gen_random_uuid(), :t, :p, :s, :h, 'sealed')",
        {"t": tenant, "p": person, "s": session, "h": uuid4().hex},
    )


def _company(url: str) -> tuple[UUID, UUID, UUID, UUID]:
    """(company, person, role, sign-in), with an address and an ended grant."""
    tenant, person, role, session = (uuid4() for _ in range(4))
    _do(
        url,
        (
            "INSERT INTO tenants (id, slug, name) VALUES (:t, :s, 'C')",
            {"t": tenant, "s": f"c{tenant.hex[:8]}"},
        ),
        (
            "INSERT INTO parties (id, tenant_id, party_type, display_name) "
            "VALUES (:p, :t, 'person', 'P')",
            {"p": person, "t": tenant},
        ),
        (
            "INSERT INTO roles (id, tenant_id, slug, name) VALUES (:r, :t, 'r', 'R')",
            {"r": role, "t": tenant},
        ),
        (
            "INSERT INTO auth_sessions (id, tenant_id, party_id, token_hash, "
            "expires_at) VALUES (:s, :t, :p, :h, now() + interval '1 hour')",
            {"s": session, "t": tenant, "p": person, "h": uuid4().hex},
        ),
        _address(tenant, person, session),
        _ended(tenant, person, role, uuid4()),
    )
    return tenant, person, role, session


def test_a_filled_database_keeps_every_row(scratch_db: str) -> None:  # noqa: F811
    _upgrade(scratch_db, BEFORE, version_locations=_kernel_only_locations())
    first, second = _company(scratch_db), _company(scratch_db)
    before = _read(scratch_db, _ROWS)
    assert len(before) == 4

    _move(scratch_db, REVISION)
    assert _read(scratch_db, _ROWS) == before
    with pytest.raises(IntegrityError, match="fk_auth_push_addresses_tenant_session"):
        _do(scratch_db, _address(first[0], first[1], second[3]))
    # the other company may end a grant of the same id; the same one may not
    grant = uuid4()
    _do(scratch_db, _ended(*first[:3], grant), _ended(*second[:3], grant))
    with pytest.raises(IntegrityError, match="uq_party_role_grant_history_grant"):
        _do(scratch_db, _ended(*first[:3], grant))
    _do(scratch_db, ("DELETE FROM auth_sessions WHERE id = :s", {"s": first[3]}))
    assert _read(scratch_db, "SELECT session_id FROM auth_push_addresses") == [
        (second[3],)
    ]


def test_an_address_on_another_companys_sign_in_stops_the_step(
    scratch_db: str,  # noqa: F811
) -> None:
    _upgrade(scratch_db, BEFORE, version_locations=_kernel_only_locations())
    first, second = _company(scratch_db), _company(scratch_db)
    _do(scratch_db, _address(first[0], first[1], second[3]))
    before = _read(scratch_db, _ROWS)

    with pytest.raises(IntegrityError, match="fk_auth_push_addresses_tenant_session"):
        _move(scratch_db, REVISION)
    # nothing half done
    assert _read(scratch_db, _ROWS) == before
    assert _read(scratch_db, "SELECT version_num FROM alembic_version") == [(BEFORE,)]
    assert _read(
        scratch_db,
        "SELECT count(*) FROM pg_constraint WHERE conname IN "
        "('uq_auth_sessions_tenant_id_id', 'fk_auth_push_addresses_tenant_session')",
    ) == [(0,)]


def test_the_way_back_keeps_the_rows(scratch_db: str) -> None:  # noqa: F811
    _upgrade(scratch_db, REVISION, version_locations=_kernel_only_locations())
    _company(scratch_db)
    before = _read(scratch_db, _ROWS)
    _move(scratch_db, BEFORE)
    assert _read(scratch_db, _ROWS) == before
    _move(scratch_db, REVISION)
    assert _read(scratch_db, _ROWS) == before
