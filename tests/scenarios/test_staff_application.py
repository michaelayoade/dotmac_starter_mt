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
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases, TemplateSpec
from sqlalchemy.engine import URL

from tests.scenarios.small_application import how_it_ended
from tests.servers import superuser_url as _superuser_url
from tests.small_applications.installation import installation
from tests.small_applications.installation import upgrade as _upgrade

_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = _ROOT / "app" / "staff" / "alembic.ini"
_INVOICING = Path(__file__).with_name("staff_invoicing.ini")
#: The session secret an installer gives: made up for this run, the same for
#: every process, a restart included. The second installation gets it too, so
#: that what it refuses of the first it refuses on its own database.
_SESSION_SECRET = secrets.token_urlsafe(48)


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


@contextmanager
def _installation(
    templates: TemplateDatabases, spec: TemplateSpec = _STATE
) -> Iterator[dict[str, str]]:
    with installation(templates, spec) as environment:
        yield environment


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
            # a hard stop leaves its place
            "PYTHONFAULTHANDLER": "1",
        },
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert run.returncode == 0, how_it_ended(phase, run)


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
