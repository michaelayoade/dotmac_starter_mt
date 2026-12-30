"""A database of the reference transaction put back from its backup, and the key
its applications check a confirmation against.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dotmac_kernel import app_keys, settings_crypto
from sqlalchemy import create_engine, text

from tests.scenarios.reference_run import Application, database_of
from tests.test_durable_timers_isolation import _superuser_url, _url_for


def copy_database(source: str, target: str) -> None:
    """``target`` made again as ``source`` stands: a backup put back."""
    server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
    try:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{target}" (FORCE)'))
            connection.execute(
                text(f'CREATE DATABASE "{target}" TEMPLATE "{source}" OWNER app_admin')
            )
            for role in ("app_user", "platform_api", "outbox_dispatcher"):
                connection.execute(
                    text(f'GRANT CONNECT ON DATABASE "{target}" TO {role}')
                )
    finally:
        server.dispose()


def with_its_own_key(
    application: Application, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """A first key made as a server's operator makes it, in place of the
    fixture's own, and given to the application's processes, which check it at
    their start and read the restore mark beside it: what a confirmation after a
    restore checks itself against. Returns what the operator's commands are run
    with."""
    name = database_of(application.database["DATABASE_URL"])
    command = {
        app_keys.DATABASE_ENV_VAR: _url_for(_superuser_url(), name, user="app_admin"),
        app_keys.DIR_ENV_VAR: str(folder),
        app_keys.NAME_ENV_VAR: "reference-erp",
    }
    for variable in (app_keys.DIR_ENV_VAR, app_keys.NAME_ENV_VAR):
        application.database[variable] = command[variable]
    server = create_engine(_url_for(_superuser_url(), name))
    try:
        with server.begin() as connection:
            connection.execute(text("DELETE FROM app_key_checks"))
    finally:
        server.dispose()
    with monkeypatch.context() as patched:
        for variable in (
            settings_crypto.KEYRING_ENV_VAR,
            settings_crypto.KEY_ENV_VAR,
            settings_crypto.KEY_FILE_ENV_VAR,
            app_keys.WEB_FILE_ENV_VAR,
            app_keys.WORKER_FILE_ENV_VAR,
        ):
            patched.delenv(variable, raising=False)
        for variable, value in command.items():
            patched.setenv(variable, value)
        app_keys.create()
    (web,) = json.loads((folder / "web" / "web.keys").read_text())["keys"]
    (worker,) = json.loads((folder / "worker" / "worker.keys").read_text())["keys"]
    application.database["STAFF_ROAD_KEY"] = json.dumps(
        {
            "key_id": web["key_id"],
            "settings_key": web["settings_key"],
            "outside_public": web["outside_public"],
            "outside_private": worker["outside_private"],
        }
    )
    return command
