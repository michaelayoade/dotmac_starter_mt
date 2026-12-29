# ruff: noqa: S608
"""Forced row security and rights on every table, checked on a real server."""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    RatingSubject,
    SaveRatingSettings,
    rating_for,
    rating_settings,
    save_rating_settings,
)
from dotmac_surveys.models import TENANT_TABLES
from pg_fixtures import add_tenant, tenant_session
from rating_support import TICKET, ask, enable
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError


def test_every_table_is_row_secured_and_forced(admin_engine: Engine) -> None:
    with admin_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'mod_surveys' AND c.relkind = 'r'"
            )
        ).all()
    assert {r[0] for r in rows} == set(TENANT_TABLES)
    assert all(r[1] and r[2] for r in rows), rows


def test_a_tenant_sees_only_its_own_ratings_and_settings(
    app_engine: Engine, admin_engine: Engine
) -> None:
    one, two = add_tenant(admin_engine, "one"), add_tenant(admin_engine, "two")
    first = tenant_session(app_engine, one)
    enable(first, TenantScope(one))
    ask(first, TenantScope(one), "T-1")
    first.commit()
    second = tenant_session(app_engine, two)
    scope_two = TenantScope(two)
    assert (
        rating_for(second, scope=scope_two, subject=RatingSubject(TICKET, "T-1"))
        is None
    )
    assert rating_settings(second, scope=scope_two).enabled is False
    for table in TENANT_TABLES:
        assert (
            second.execute(text(f"SELECT count(*) FROM mod_surveys.{table}")).scalar()
            == 0
        )
    second.close()
    first.close()


def test_nothing_is_visible_without_a_tenant(
    app_engine: Engine, admin_engine: Engine
) -> None:
    tenant = add_tenant(admin_engine, "bare")
    session = tenant_session(app_engine, tenant)
    enable(session, TenantScope(tenant))
    session.commit()
    session.close()
    with app_engine.connect() as connection:
        for table in TENANT_TABLES:
            assert (
                connection.execute(
                    text(f"SELECT count(*) FROM mod_surveys.{table}")
                ).scalar()
                == 0
            )


def test_a_row_cannot_be_written_for_another_tenant(
    app_engine: Engine, admin_engine: Engine
) -> None:
    mine, other = add_tenant(admin_engine, "mine"), add_tenant(admin_engine, "other")
    session = tenant_session(app_engine, mine)
    with pytest.raises(DBAPIError):
        session.execute(
            text(
                "INSERT INTO mod_surveys.rating_settings (id, tenant_id) "
                "VALUES (:i, :t)"
            ),
            {"i": uuid.uuid4(), "t": other},
        )
    session.rollback()
    session.close()


def test_the_app_role_cannot_delete_settings(
    app_engine: Engine, admin_engine: Engine
) -> None:
    tenant = add_tenant(admin_engine, "keep")
    session = tenant_session(app_engine, tenant)
    save_rating_settings(
        session, scope=TenantScope(tenant), command=SaveRatingSettings(enabled=True)
    )
    with pytest.raises(DBAPIError):
        session.execute(text("DELETE FROM mod_surveys.rating_settings"))
    session.rollback()
    session.close()
