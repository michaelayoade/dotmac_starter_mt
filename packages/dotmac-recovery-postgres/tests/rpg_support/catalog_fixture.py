# ruff: noqa: E501
"""Canned catalogue documents shaped exactly like the two SQL files emit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SNAPSHOT = "00000003-0000001B-1"


def role(name: str, *, login: bool = True, superuser: bool = False, **kw: Any) -> dict:
    return {
        "name": name,
        "can_login": login,
        "inherit": kw.get("inherit", True),
        "superuser": superuser,
        "createrole": False,
        "createdb": False,
        "replication": False,
        "bypassrls": kw.get("bypassrls", False),
        "connection_limit": -1,
    }


def facts(*, extra_owner: str | None = None) -> dict[str, Any]:
    ownership = [
        {"kind": "schema", "identity": "public", "owner": "pg_database_owner"},
        {"kind": "table", "identity": "public.tenants", "owner": "app_admin"},
    ]
    if extra_owner:
        ownership.append(
            {"kind": "table", "identity": "public.leak", "owner": extra_owner}
        )
    return {
        "server_version_num": 160002,
        "database_bytes": 1024,
        "tablespace_objects": 0,
        "roles": [
            role("app_admin", bypassrls=True),
            role("app_group", login=False),
            role("app_user"),
            role("other_product_role"),
            role("postgres", superuser=True),
        ],
        "memberships": [
            {
                "member": "app_user",
                "role": "app_group",
                "admin_option": False,
                "inherit_option": True,
                "set_option": True,
            },
            {
                "member": "other_product_role",
                "role": "app_group",
                "admin_option": False,
                "inherit_option": True,
                "set_option": True,
            },
        ],
        "ownership": ownership,
        "privileges": [
            {
                "scope": "table",
                "identity": "public.tenants",
                "grantee": "app_user",
                "privilege": "SELECT",
                "grantor": "app_admin",
                "grantable": False,
            }
        ],
        "functions": [],
        "default_privileges": [],
        "policies": [
            {
                "table": "public.tenants",
                "name": "tenants_p",
                "command": "ALL",
                "roles": ["app_user"],
                "permissive": True,
            }
        ],
        "row_security": [{"table": "public.tenants", "enabled": True, "forced": True}],
        "extensions": [{"name": "plpgsql", "version": "1.0", "schema": "pg_catalog"}],
        "schemas": ["public"],
        "migration_heads": ["head_a"],
    }


def effective() -> dict[str, Any]:
    rows = []
    for who in ("app_admin", "app_group", "app_user"):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            holds = who == "app_admin" or (who == "app_user" and priv == "SELECT")
            rows.append(
                {
                    "role": who,
                    "scope": "table",
                    "identity": "public.tenants",
                    "privilege": priv,
                    "holds": holds,
                }
            )
    return {"effective_tables": rows, "effective_schemas": []}


GLOBALS = """\
--
-- PostgreSQL database cluster dump
--

\\restrict Xk3Pq9ZtLmR2vB7nYc4Dw8HfJs1AeUg6oTi5KaMxN0


SET default_transaction_read_only = off;

SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;

--
-- Roles
--

CREATE ROLE app_admin;
ALTER ROLE app_admin WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB LOGIN NOREPLICATION BYPASSRLS;
CREATE ROLE app_group;
ALTER ROLE app_group WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB NOLOGIN NOREPLICATION NOBYPASSRLS;
CREATE ROLE app_user;
ALTER ROLE app_user WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB LOGIN NOREPLICATION NOBYPASSRLS;
CREATE ROLE other_product_role;
ALTER ROLE other_product_role WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB LOGIN NOREPLICATION NOBYPASSRLS;
CREATE ROLE postgres;
ALTER ROLE postgres WITH SUPERUSER INHERIT CREATEROLE CREATEDB LOGIN REPLICATION BYPASSRLS;
CREATE ROLE unrelated;
ALTER ROLE unrelated WITH NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB LOGIN NOREPLICATION NOBYPASSRLS;
ALTER ROLE app_user IN DATABASE otherdb SET search_path TO 'x';

--
-- Role memberships
--

GRANT app_group TO app_user WITH INHERIT TRUE GRANTED BY postgres;
GRANT app_group TO other_product_role WITH INHERIT TRUE GRANTED BY postgres;
GRANT pg_monitor TO unrelated WITH INHERIT TRUE GRANTED BY postgres;

\\unrestrict Xk3Pq9ZtLmR2vB7nYc4Dw8HfJs1AeUg6oTi5KaMxN0

--
-- PostgreSQL database cluster dump complete
--
"""


def write_fake_dir(directory: Path, *, facts_doc: dict | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "snapshot").write_text(SNAPSHOT)
    (directory / "facts.json").write_text(json.dumps(facts_doc or facts()))
    (directory / "effective.json").write_text(json.dumps(effective()))
    (directory / "globals.sql").write_text(GLOBALS)
    return directory
