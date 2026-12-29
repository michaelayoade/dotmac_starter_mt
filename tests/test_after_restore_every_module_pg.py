"""`confirm-restore` and `detach-copy` with every module of the example loaded,
on a filled PostgreSQL database, a dry run and `--apply` (records R1.6).

The cases of single hooks cannot show this: the audit's guard and the checks of
the tables are all there only when every module is. Written for the hosted
database; not run.

The rows are planted past SQLAlchemy by the driver's own cursor, as the state a
restore finds, with foreign keys and triggers off for the planting only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dotmac_kernel import app_keys as ak
from dotmac_kernel import config
from dotmac_kernel import settings_crypto as sc
from sqlalchemy import create_engine, text

from tests.test_durable_timers_isolation import _url_for
from tests.test_every_kind import made_database

_NOW = datetime.now(UTC)
_AGO = _NOW - timedelta(hours=1)
_BY_TYPE: dict[str, Any] = {
    "boolean": False,
    "integer": 0,
    "bigint": 0,
    "smallint": 0,
    "numeric": 0,
    "date": date(2026, 12, 1),
    "timestamp with time zone": _NOW,
    "timestamp without time zone": _NOW,
    "json": "{}",
    "jsonb": "{}",
    "bytea": b"",
}


def _plant(cursor: Any, table: str, **said: Any) -> None:
    """One row; every column the database insists on and `said` leaves out gets
    a made-up value of its type."""
    schema, name = table.split(".")
    cursor.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s AND is_nullable = 'NO' "
        "AND column_default IS NULL",
        (schema, name),
    )
    values = dict(said)
    for column, kind in cursor.fetchall():
        if column not in values:
            values[column] = uuid.uuid4() if kind == "uuid" else _BY_TYPE.get(kind, "x")
    names = ", ".join(values)
    marks = ", ".join("%s" for _ in values)
    # the names are this file's own and the catalogue's
    cursor.execute(
        f"INSERT INTO {table} ({names}) VALUES ({marks})",  # noqa: S608
        list(values.values()),
    )


def _first_key(super_url: str) -> None:
    """The fixtures' stand-in goes and `ak.create` records a real key."""
    engine = create_engine(super_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM app_key_checks"))
    finally:
        engine.dispose()
    ak.create()


def _fill(super_url: str) -> None:
    """One organisation with something for the hooks to settle."""
    tenant = uuid.uuid4()
    engine = create_engine(super_url)
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        cursor.execute("SET session_replication_role = replica")
        _plant(cursor, "public.tenants", id=tenant, slug="filled", name="Filled")
        rows: tuple[tuple[str, dict[str, Any]], ...] = (
            (
                "mod_mflows.charging_switches",
                {"status": "on", "database_mark": "x:1:2"},
            ),
            (
                "mod_mflows.service_stop_marks",
                {"service_ref": "s", "told": False, "seen_at": _NOW},
            ),
            (
                "mod_intg.tenant_connector_installations",
                {"state": "enabled", "environment": "test"},
            ),
            ("mod_netctrl.login_moves", {"state": "moving", "started_at": _AGO}),
            (
                "mod_netctrl.wireguard_peers",
                {
                    "state": "rekey",
                    "unsettled_since": _AGO,
                    "preshared_key_secret_sealed": "sealed",
                },
            ),
            (
                "mod_banking.bank_file_lines",
                {
                    "account_secret_sealed": "sealed",
                    "amount": 1,
                    "status": "waiting",
                    "currency_code": "NGN",
                },
            ),
        )
        for table, said in rows:
            _plant(cursor, table, tenant_id=tenant, **said)
        _plant(
            cursor,
            "public.domain_settings",
            id=uuid.uuid4(),
            tenant_id=tenant,
            domain="auth",
            key="k",
            value_type="string",
            value_text="made-up",
            is_secret=True,
            is_active=True,
            scope_kind="tenant",
        )
        raw.commit()
    finally:
        raw.close()
        engine.dispose()


_STATE = {
    "switch": "SELECT database_mark FROM mod_mflows.charging_switches",
    "notice": "SELECT seen_at IS NULL FROM mod_mflows.service_stop_marks",
    "connection": "SELECT state FROM mod_intg.tenant_connector_installations",
    "move": "SELECT state FROM mod_netctrl.login_moves",
    "peer": "SELECT state FROM mod_netctrl.wireguard_peers",
    "peer_key": "SELECT preshared_key_secret_sealed FROM mod_netctrl.wireguard_peers",
    "bank_number": "SELECT account_secret_sealed FROM mod_banking.bank_file_lines",
    "secrets": "SELECT count(*) FROM domain_settings WHERE is_secret",
}


def _state(admin_url: str) -> dict[str, Any]:
    engine = create_engine(admin_url)
    try:
        with engine.connect() as connection:
            return {
                name: connection.execute(text(query)).scalar_one()
                for name, query in _STATE.items()
            }
    finally:
        engine.dispose()


def _paused(admin_url: str) -> bool:
    engine = create_engine(admin_url)
    try:
        with engine.connect() as connection:
            return ak.outside_paused(connection)
    finally:
        engine.dispose()


@contextmanager
def _filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, str]]:
    """(the offline admin's address, the database's name), with a real key."""
    database = made_database()
    urls = next(database)
    try:
        name = urls["super"].rpartition("/")[2]
        admin = _url_for(urls["super"], name, user="app_admin")
        monkeypatch.setenv(ak.DATABASE_ENV_VAR, admin)
        monkeypatch.setenv(ak.DIR_ENV_VAR, str(tmp_path / "keys"))
        monkeypatch.setenv(ak.NAME_ENV_VAR, "testapp")
        for variable in (sc.KEYRING_ENV_VAR, sc.KEY_ENV_VAR, sc.KEY_FILE_ENV_VAR):
            monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(ak.WEB_FILE_ENV_VAR, raising=False)
        monkeypatch.delenv(ak.WORKER_FILE_ENV_VAR, raising=False)
        sc.clear_app_keys()
        _first_key(urls["super"])
        _fill(urls["super"])
        yield admin, name
    finally:
        sc.clear_app_keys()
        database.close()


def test_confirm_restore_settles_a_filled_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _filled(tmp_path, monkeypatch) as (admin, _name):
        ak.pause(_NOW - timedelta(hours=2))
        before = _state(admin)

        dry = ak.confirm_restore()
        assert dry.paused and _state(admin) == before and _paused(admin)

        answers = [(road, True) for road, (_, since) in dry.roads.items() if since]
        ak.confirm_restore(
            pause=dry.pause, answers=answers, access_checked=True, apply=True
        )
        after = _state(admin)
        assert not _paused(admin)
        assert after["switch"] is None and after["notice"] is True
        assert (after["move"], after["peer"]) == ("stopped", "on")


def test_detach_copy_empties_a_filled_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "resolve_production", lambda *a, **k: False)
    with _filled(tmp_path, monkeypatch) as (admin, name):
        monkeypatch.setenv(ak.DIR_ENV_VAR, str(tmp_path / "copy-keys"))
        before = _state(admin)

        dry = ak.detach_copy(name, disk_copy=True)
        assert dry.key_id is None and _state(admin) == before

        done = ak.detach_copy(name, apply=True, disk_copy=True)
        after = _state(admin)
        assert done.key_id is not None and _paused(admin)
        assert after["switch"] is None and after["connection"] == "disabled"
        assert after["peer_key"] is None and after["secrets"] == 0
        assert after["bank_number"] not in (None, "sealed")
