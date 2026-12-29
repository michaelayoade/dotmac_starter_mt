# ruff: noqa: S608 -- fixed table names
"""Two places where a module's database did not hold what its model says."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest
from dotmac_banking.manifest import module as banking
from dotmac_inbox_operations.manifest import module as inbox
from dotmac_kernel.planes import ModulePlaneSelection, declared_planes
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from alembic import command
from alembic.config import Config
from tests.owner_scratch import owner_scratch_database

POLICIES = "mod_banking.match_policies"
DISPOSITIONS = "mod_inbox_ops.inbox_offline_dispositions"


@contextmanager
def lineage(prefix: str, module, start: str) -> Iterator[tuple[Engine, Config]]:
    """One module's database at its revision ``start``."""
    with owner_scratch_database(prefix) as url:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = url
        config = Config("alembic.ini")
        config.set_main_option(
            "version_locations",
            "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions "
            "alembic/versions "
            f"packages/dotmac-{module.code.replace("_", "-")}/src/"
            f"dotmac_{module.code.replace('-', '_')}/migrations/versions",
        )
        config.attributes["module_plane_selections"] = (
            ModulePlaneSelection(
                module=module.code, planes=tuple(declared_planes(module))
            ),
        )
        engine = create_engine(url)
        try:
            command.upgrade(config, start)
            yield engine, config
        finally:
            engine.dispose()
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def _tenant(conn: Connection):
    tenant = uuid4()
    conn.execute(
        text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'Made-up')"),
        {"i": tenant, "s": f"made-up-{tenant.hex[:8]}"},
    )
    return tenant


def _insert(conn: Connection, table: str, values: dict[str, object]) -> None:
    """A row, its other required columns given made-up values of their kind."""
    schema, name = table.split(".")
    made = {
        "character varying": "x",
        "text": "x",
        "integer": 1,
        "numeric": 0,
        "boolean": True,
        "uuid": uuid4(),
    }
    for column, kind in conn.execute(
        text(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = :s AND table_name = :t AND is_nullable = 'NO' "
            "AND column_default IS NULL"
        ),
        {"s": schema, "t": name},
    ):
        if column not in values:
            values[column] = made.get(kind, "2026-01-01T00:00:00+00:00")
    columns = ", ".join(values)
    marks = ", ".join(f":{column}" for column in values)
    conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({marks})"), values)


def _without_parents(conn: Connection) -> None:
    """The row under test needs no conversation or assignment behind it."""
    for name in conn.execute(
        text(
            "SELECT conname FROM pg_constraint WHERE contype = 'f' "
            f"AND conrelid = '{DISPOSITIONS}'::regclass"
        )
    ).scalars():
        conn.execute(text(f"ALTER TABLE {DISPOSITIONS} DROP CONSTRAINT {name}"))


def _type(conn: Connection) -> tuple[str, int | None]:
    row = conn.execute(
        text(
            "SELECT data_type, character_maximum_length FROM "
            "information_schema.columns WHERE table_schema = 'mod_inbox_ops' AND "
            "table_name = 'inbox_offline_dispositions' AND "
            "column_name = 'escalation_severity'"
        )
    ).one()
    return row[0], row[1]


def test_the_escalation_severity_holds_the_word_the_service_writes() -> None:
    with lineage("severity", inbox, "io_0004_availability_transfers") as (engine, cfg):
        with engine.begin() as conn:
            _without_parents(conn)
            tenant = _tenant(conn)
            _insert(conn, DISPOSITIONS, _disposition(tenant, escalation_severity=3))
        command.upgrade(cfg, "heads")
        with engine.begin() as conn:
            assert _type(conn) == ("character varying", 40)
            _insert(
                conn, DISPOSITIONS, _disposition(tenant, escalation_severity="HIGH")
            )
            said = conn.execute(
                text(f"SELECT escalation_severity FROM {DISPOSITIONS}")
            ).scalars()
            assert sorted(said) == ["3", "HIGH"]


def _disposition(tenant: object, **values: object) -> dict[str, object]:
    made = {"disposition": "ESCALATE", "status": "PENDING"}
    return {"tenant_id": tenant, **made, **values}


def _policy(tenant: object, weights: tuple[int, int, int], code: str) -> dict:
    return {
        "tenant_id": tenant,
        "code": code,
        "reference_match_mode": "exact",
        "direction": None,
        "amount_tolerance": 0,
        "date_window_days": 1,
        "minimum_confidence": 50,
        "amount_weight": weights[0],
        "date_weight": weights[1],
        "reference_weight": weights[2],
    }


def _checked(conn: Connection) -> bool:
    return conn.execute(
        text(
            "SELECT convalidated FROM pg_constraint "
            "WHERE conname = 'ck_match_policy_weights'"
        )
    ).scalar_one()


@pytest.mark.parametrize("bad", [True, False], ids=["a bad row", "all rows fine"])
def test_a_negative_weight_is_refused_and_an_old_one_is_reported(
    bad: bool, capfd: pytest.CaptureFixture[str], tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("MIGRATION_REPORT_DIR", str(tmp_path))
    with lineage("weights", banking, "bk_0001_banking") as (engine, cfg):
        with engine.begin() as conn:
            tenant = _tenant(conn)
            _insert(conn, POLICIES, _policy(tenant, (50, 30, 20), "good"))
            if bad:
                _insert(conn, POLICIES, _policy(tenant, (-10, 10, 100), "bad"))
        read = text(f"SELECT * FROM {POLICIES} ORDER BY code")
        with engine.connect() as conn:
            before = conn.execute(read).all()
        command.upgrade(cfg, "heads")
        with engine.connect() as conn:
            assert conn.execute(read).all() == before
            assert _checked(conn) is (not bad)
            ident = [str(row.id) for row in before if row.code == "bad"]
        said = [
            line
            for line in capfd.readouterr().err.splitlines()
            if "ck_match_policy_weights" in line
        ]
        files = list(tmp_path.iterdir())
        if bad:
            (line,), (report,) = said, files
            assert re.search(r"\b1 match polic", line) and str(report) in line
            assert ident[0] not in line  # records go to the file, not the log
            assert ident[0] in report.read_text()
        else:
            assert (said, files) == ([], [])
        with pytest.raises(IntegrityError, match="ck_match_policy_weights"):
            with engine.begin() as conn:
                _insert(conn, POLICIES, _policy(tenant, (-10, 10, 100), "new"))
        with engine.begin() as conn:  # an ordinary row is still changed
            conn.execute(
                text(f"UPDATE {POLICIES} SET minimum_confidence = 60 WHERE code='good'")
            )
