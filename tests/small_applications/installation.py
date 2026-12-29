"""One installation of an application, for a walk in processes of its own: its
database, brought up as its image does, and its first key. Names no application:
the ini and the template a walk gives say which."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from dotmac_kernel import app_keys, prerequisites
from dotmac_kernel.testing.template_database import TemplateDatabases, TemplateSpec
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from alembic import command
from alembic.config import Config
from tests.servers import superuser_url, url_for


def upgrade(config: Path, url: URL, target: str) -> None:
    """An empty database, brought to ``target`` as the ini's application is."""
    setup = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    finally:
        setup.dispose()
    before = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = url_for(
        url.render_as_string(hide_password=False),
        str(url.database),
        user="app_admin",
    )
    # env.py installs that application's bindings; this process keeps its own
    installed = prerequisites.installed_bindings()
    try:
        command.upgrade(Config(str(config)), target)
    finally:
        prerequisites.install_prerequisite_bindings(installed)
        if before is None:
            del os.environ["MIGRATION_DATABASE_URL"]
        else:
            os.environ["MIGRATION_DATABASE_URL"] = before


def first_key(admin_url: str, folder: Path) -> dict[str, str]:
    """The installation's first key: recorded in its database, its files in
    ``folder``. ``STAFF_ROAD_KEY`` holds both halves, for a walk that also does
    what the worker does."""
    where = {app_keys.NAME_ENV_VAR: "test", app_keys.DIR_ENV_VAR: str(folder)}
    with pytest.MonkeyPatch.context() as patched:
        for variable, value in where.items():
            patched.setenv(variable, value)
        patched.setenv(app_keys.DATABASE_ENV_VAR, admin_url)
        app_keys.create()
    (web,) = json.loads((folder / "web" / "web.keys").read_text())["keys"]
    (worker,) = json.loads((folder / "worker" / "worker.keys").read_text())["keys"]
    both = {
        "key_id": web["key_id"],
        "settings_key": web["settings_key"],
        "outside_public": web["outside_public"],
        "outside_private": worker["outside_private"],
    }
    return {**where, "STAFF_ROAD_KEY": json.dumps(both)}


@contextmanager
def installation(
    templates: TemplateDatabases, spec: TemplateSpec
) -> Iterator[dict[str, str]]:
    """One installation: a database of its own and a key of its own, made by the
    operator's command: every start checks the key files against the database.
    Gives what its process is started with."""
    superuser = superuser_url()
    with (
        templates.copy(spec) as copy,
        tempfile.TemporaryDirectory(prefix="app-keys-") as keys,
    ):
        name = str(copy.database)
        server = create_engine(superuser, isolation_level="AUTOCOMMIT")
        try:
            with server.connect() as connection:
                for role in ("app_user", "platform_api", "outbox_dispatcher"):
                    connection.execute(
                        text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}')
                    )
        finally:
            server.dispose()
        yield {
            "DATABASE_URL": url_for(superuser, name, user="app_user"),
            "PLATFORM_DATABASE_URL": url_for(superuser, name, user="platform_api"),
            **first_key(url_for(superuser, name, user="app_admin"), Path(keys)),
        }


__all__ = ["first_key", "installation", "upgrade"]
