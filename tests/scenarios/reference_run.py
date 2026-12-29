"""What the two files of the reference transaction share: the processes of one
installation of each small application, and the two of them connected.
Written new, not run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dotmac_kernel.testing import case_results
from dotmac_kernel.testing.template_database import TemplateDatabases, TemplateSpec
from sqlalchemy import URL

from tests.scenarios import test_staff_application as staff
from tests.scenarios.books import closing_day
from tests.start_limit import APPLICATION_START_SECONDS
from tests.test_durable_timers_isolation import _superuser_url

_ROOT = Path(__file__).resolve().parents[2]
_HERE = Path(__file__).parent
_SOURCE = "dotmac_sub"
#: The day of the invoice: one for every process of a run, whatever the clock says
#: later. A small application can't ask ``books`` itself: it loads Accounting.
_DAY = closing_day().isoformat()


def _erp_migrate(url: URL, target: str) -> None:
    staff._upgrade(_HERE / "reference_erp.ini", url, target)


_ERP = TemplateSpec(
    build=_erp_migrate,
    inputs=(_HERE / "reference_erp.ini", _ROOT / "alembic"),
    owner="app_admin",
)


class Application:
    """One installation of one of the two, and its state between processes."""

    def __init__(
        self, module: str, database: dict[str, str], folder: Path, **env: str
    ) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.module, self.database = f"tests.scenarios.{module}", database
        self.state = folder / "state.json"
        self.folder = folder
        self.env = {
            "TENANCY": "single",
            "ENVIRONMENT": "test",
            "BRAND_APP_URL": "http://testserver",
            "FILES_STORAGE_DIR": str(folder / "files"),
            "REFERENCE_DAY": _DAY,
            # the administrator stays signed in from one process to the next
            "SESSION_HASH_SECRET": staff._SESSION_SECRET,
            **env,
        }

    def _environment(self) -> dict[str, str]:
        return {**os.environ, **self.database, **self.env}

    def run(self, phase: str, **env: str) -> None:
        done = subprocess.run(  # noqa: S603 - this test's own modules
            [sys.executable, "-m", self.module, phase, str(self.state)],
            cwd=_ROOT,
            env={**self._environment(), **env},
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        assert done.returncode == 0, f"{phase}: {done.stderr[-4000:]}"

    def said(self) -> dict[str, Any]:
        said: dict[str, Any] = json.loads(self.state.read_text())
        return said

    def tell(self, **values: object) -> None:
        held = self.said() if self.state.exists() else {}
        held = {"seconds": {}, "recovery": {}, "ids": {}, **held, **values}
        self.state.write_text(json.dumps(held))

    @contextmanager
    def serving(self) -> Iterator[int]:
        """Served on this computer, at the address its installer gave it."""
        port_file = self.folder / "port"
        port_file.unlink(missing_ok=True)
        server = subprocess.Popen(  # noqa: S603 - this test's own module
            [
                sys.executable,
                "-m",
                self.module,
                "serve",
                str(self.state),
                str(port_file),
            ],
            cwd=_ROOT,
            env={**self._environment(), "BRAND_APP_URL": "http://127.0.0.1"},
            stdin=subprocess.PIPE,
        )
        try:
            until = time.monotonic() + APPLICATION_START_SECONDS
            while not (port_file.exists() and port_file.read_text()):
                assert server.poll() is None, "the Sub did not start"
                assert time.monotonic() < until, "the Sub did not say its port"
                time.sleep(0.1)
            yield int(port_file.read_text())
        finally:
            assert server.stdin is not None
            server.stdin.close()
            try:
                server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


@contextmanager
def templates_of_a_run() -> Iterator[TemplateDatabases]:
    made = TemplateDatabases(_superuser_url())
    try:
        yield made
    finally:
        made.close()


@contextmanager
def small_sub(
    templates: TemplateDatabases, folder: Path, spec: TemplateSpec | None = None
) -> Iterator[Application]:
    with staff._installation(templates, spec or staff._STATE_INVOICING) as database:
        sub = Application("reference_sub", database, folder, SOURCE_APPLICATION=_SOURCE)
        sub.run("make")
        yield sub


@contextmanager
def small_erp(templates: TemplateDatabases, folder: Path) -> Iterator[Application]:
    with staff._installation(templates, _ERP) as database:
        # development: the connector reads this computer without TLS
        yield Application("reference_erp", database, folder, ENVIRONMENT="development")


def moved_in(
    erp: Application, sub: Application, port: int, vat_account: str = "right"
) -> None:
    """The ERP's installation made, told where the Sub is and its read key, and
    its books opened."""
    erp.tell(
        port=port,
        source=_SOURCE,
        read_key=sub.said()["read_key"],
        drop=str(sub.folder / "port.drop"),
        vat_account=vat_account,
    )
    erp.run("make")
    erp.run("books")


def connect(
    erp: Application, sub: Application, port: int, vat_account: str = "right"
) -> None:
    moved_in(erp, sub, port, vat_account)
    erp.run("connection")


@contextmanager
def pair(
    templates: TemplateDatabases,
    folder: Path,
    story: str = "story",
    before: tuple[str, ...] = (),
    vat_account: str = "right",
) -> Iterator[tuple[Application, Application]]:
    """Both, the Sub's ``story`` told and served, the ERP's books opened and
    connected to it. ``vat_account``: see ``reference_erp.books``."""
    with (
        small_sub(templates, folder / "sub") as sub,
        small_erp(templates, folder / "erp") as erp,
    ):
        for phase in (*before, story):
            sub.run(phase)
        with sub.serving() as port:
            connect(erp, sub, port, vat_account)
            yield sub, erp


@contextmanager
def proves(relationship: str, case: str, property_: str) -> Iterator[None]:
    with case_results.recorded(
        relationship, f"reference_case.{case}", property=property_, kind="own"
    ):
        yield


DAILY = "application:accounting.flows.daily_totals>integration"
FIGURES = "application:accounting.flows.control_figures>integration"
LINES = "child:accounting.journal_line.journal_id>accounting.journal"


def database_of(url: str) -> str:
    return url.rsplit("/", 1)[1].split("?")[0]
