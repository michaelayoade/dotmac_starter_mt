"""M1: the staff application by itself, from an empty database.

The company, its first administrator and the second step, a clerk with a role of
the standard pack and named rights, an allowed and a refused press, the role and
a right revoked under an open session, recovery once, the history; then a
restart, and a second installation that knows nothing of the first one's
sessions or token. With them: an invitation link works once, the last super
administrator can't be ended, and a leaver's session and API key stop at once.
With the second person for setting changes on, nobody approves their own, a
Super administrator included.
The walk is ``staff_road``, each part in a process of its own.

The second case adds invoicing (``staff_invoicing``): the number series of the
composed modules, and what the Receivables clerk needs beyond the standard role.

Not here: a staff file in or out (the users list declares neither), and the
invoice and receipt pressed to the end (``test_small_invoicing``).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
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
from tests.test_durable_timers_isolation import _superuser_url, _url_for

_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = _ROOT / "app" / "staff" / "alembic.ini"
_INVOICING = Path(__file__).with_name("staff_invoicing.ini")
#: The session secret an installer gives: made up for this run, the same for
#: every process, a restart included. The second installation gets it too, so
#: that what it refuses of the first it refuses on its own database.
_SESSION_SECRET = secrets.token_urlsafe(48)


def _upgrade(config: Path, url: URL, target: str) -> None:
    """An empty database, brought to ``target`` as the ini's application is."""
    setup = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    finally:
        setup.dispose()
    before = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = _url_for(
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


def _migrate(url: URL, target: str) -> None:
    _upgrade(_CONFIG, url, target)


def _migrate_invoicing(url: URL, target: str) -> None:
    _upgrade(_INVOICING, url, target)


_STATE = TemplateSpec(
    build=_migrate, inputs=(_CONFIG.parent, _ROOT / "alembic"), owner="app_admin"
)
_STATE_INVOICING = TemplateSpec(
    build=_migrate_invoicing,
    inputs=(_INVOICING, _ROOT / "alembic"),
    owner="app_admin",
)


def _first_key(admin_url: str, folder: Path) -> dict[str, str]:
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
def _installation(
    templates: TemplateDatabases, spec: TemplateSpec = _STATE
) -> Iterator[dict[str, str]]:
    """One installation: a database of its own and a key of its own, made by the
    operator's command: every start checks the key files against the database.
    Gives what its process is started with."""
    superuser = _superuser_url()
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
            "DATABASE_URL": _url_for(superuser, name, user="app_user"),
            "PLATFORM_DATABASE_URL": _url_for(superuser, name, user="platform_api"),
            **_first_key(_url_for(superuser, name, user="app_admin"), Path(keys)),
        }


def _walk(phase: str, installation: dict[str, str], state: Path, files: Path) -> None:
    run = subprocess.run(  # noqa: S603 - this test's own module
        [sys.executable, "-m", "tests.scenarios.staff_road", phase, str(state)],
        cwd=_ROOT,
        env={
            **os.environ,
            **installation,
            "TENANCY": "single",
            "ENVIRONMENT": "test",
            "SESSION_HASH_SECRET": _SESSION_SECRET,
            "BRAND_APP_URL": "http://testserver",
            "FILES_STORAGE_DIR": str(files),
        },
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert run.returncode == 0, run.stderr[-4000:]


@pytest.mark.journey("E78", "E79", "J70", "J71", "J81", also=True)
def test_the_staff_application_from_an_empty_database(tmp_path: Path) -> None:
    templates = TemplateDatabases(_superuser_url())
    state = tmp_path / "road.json"
    try:
        with _installation(templates) as first, _installation(templates) as second:
            _walk("make", first, state, tmp_path / "first")
            _walk("road", first, state, tmp_path / "first")
            _walk("restarted", first, state, tmp_path / "first")
            other = tmp_path / "other.json"
            _walk("make", second, other, tmp_path / "second")
            # its own password link, with the first installation's sessions
            second_state = json.loads(other.read_text())
            of_the_first = json.loads(state.read_text())
            second_state["cookies"] = of_the_first["cookies"]
            second_state["token"] = of_the_first["token"]
            other.write_text(json.dumps(second_state))
            _walk("elsewhere", second, other, tmp_path / "second")
    finally:
        templates.close()


@pytest.mark.journey("J71", also=True)
def test_nobody_approves_their_own_change(tmp_path: Path) -> None:
    templates = TemplateDatabases(_superuser_url())
    state = tmp_path / "road.json"
    try:
        with _installation(templates) as installation:
            _walk("make", installation, state, tmp_path / "files")
            _walk("own_change", installation, state, tmp_path / "files")
    finally:
        templates.close()


@pytest.mark.journey("J70", "J71", also=True)
def test_the_clerk_once_billing_and_customers_are_added(tmp_path: Path) -> None:
    templates = TemplateDatabases(_superuser_url())
    state = tmp_path / "road.json"
    try:
        with _installation(templates, _STATE_INVOICING) as installation:
            _walk("make_invoicing", installation, state, tmp_path / "files")
            _walk("invoicing", installation, state, tmp_path / "files")
    finally:
        templates.close()
