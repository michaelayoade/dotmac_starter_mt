"""A small application: app/staff and the modules named, nothing else; or an
application of ``app/`` as it is.

For the examples of one journey in the smallest set (impact note erp-people).
``with_modules`` makes the set, to be named by an Alembic ini beside it. A walk
is a program of its own (``walk``, ``walk_application``), one process for each
phase, for what an application declares is global to a process; ``installed``
gives the case its database and starts the phases. This file loads no
application by itself: whichever a walk names is alone in its process.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    supported_plane_sets,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from app.frame.application import application_of
from app.frame.web import web_program
from tests.scenarios.said_steps import STEP, say
from tests.small_applications.alone import strangers

if TYPE_CHECKING:
    from dotmac_durable_timers.jobs import JobRunContext
    from fastapi import FastAPI
    from httpx import Response

    from tests.scenarios.staff_road import Installation

_ROOT = Path(__file__).resolve().parents[2]


# -- the set ----------------------------------------------------------------


def with_modules(
    name: str,
    added: Sequence[ModuleManifest],
    open_paths: frozenset[str] = frozenset(),
) -> ProductAssemblySpec:
    """app/staff with ``added``, links included, on ``<name>.ini`` beside this
    file. The database promises are the reference application's answers for the
    modules here; of a module that offers the choice, the company's tables."""
    from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS
    from app.staff.assembly import assembly as staff

    ini = Path(__file__).with_name(f"{name}.ini")
    modules = [*staff.modules, *added]
    _all_are_migrated(ini, added)
    codes = {one.code for one in modules if isinstance(one, ModuleManifest)}
    return replace(
        staff,
        name=f"dotmac_{name}",
        modules=modules,
        public_route_paths=staff.public_route_paths | open_paths,
        module_planes=(
            *staff.module_planes,
            *(
                ModulePlaneSelection(module=one.code, planes=(ModulePlane.TENANT,))
                for one in added
                if len(supported_plane_sets(one)) > 1
            ),
        ),
        prerequisite_bindings=tuple(
            binding
            for binding in ASSEMBLY_PREREQUISITE_BINDINGS
            if binding.provider_owner in codes | {"kernel"}
        ),
        migration_config=ini,
    )


def _all_are_migrated(ini: Path, added: Sequence[ModuleManifest]) -> None:
    scripts = ScriptDirectory.from_config(Config(str(ini)))
    known = {label for one in scripts.walk_revisions() for label in one.branch_labels}
    missing = sorted(
        one.code
        for one in added
        if one.migration_branch and one.migration_branch not in known
    )
    if missing:
        raise LookupError(f"{ini.name} names no migrations of {', '.join(missing)}")


def serve(assembly: ProductAssemblySpec) -> FastAPI:
    """The application, built as `app.staff.main` builds its own."""
    from dotmac_kernel import create_app
    from dotmac_kernel.module_choice import compose
    from dotmac_staff_workspace.install import install_workspace

    app = compose(assembly, create_app)
    install_workspace(app)
    return app


# -- the walk's own process --------------------------------------------------

Phase = Callable[["Installation"], None]


def walk(
    module: str,
    assembly: ProductAssemblySpec,
    phases: Mapping[str, Phase],
    platform: frozenset[str] = frozenset(),
) -> None:
    """The program of a walk: ``<phase> <state.json>``. ``make`` is the server's
    command on the empty database; ``module`` is where ``assembly`` stands. The
    ``platform`` phases have the platform's pages beside the company's: app/staff
    leaves them out, and Modules is one of them."""

    def served(phase: str) -> FastAPI:
        shown = phase in platform
        return serve(
            replace(assembly, platform_surface_enabled=True) if shown else assembly
        )

    _walked(f"{module}:assembly", served, phases)


def walk_application(
    package: str, phases: Mapping[str, Phase], packages: frozenset[str]
) -> None:
    """The same for an application of ``app/``, by its own web program. In every
    phase, ``make`` too, nothing is loaded but it, the frame and ``packages``,
    from the start to the last page: what another module brings along would hide
    what this application misses. The start asks for a ledger behind every
    command that books."""

    def served(_phase: str) -> FastAPI:
        from unittest.mock import patch

        from dotmac_kernel import booking

        with patch.object(
            booking, "require_ledger", wraps=booking.require_ledger
        ) as asked:
            app = web_program(package)
        asked.assert_called_once()
        assert asked.call_args.args[0], "asked of no command at all"
        assert app.state.assembly_spec.name == application_of(package).name
        _alone(package, packages)
        return app

    _walked(application_of(package).assembly, served, phases)
    _alone(package, packages)


def _alone(package: str, packages: frozenset[str]) -> None:
    others = strangers(sys.modules, package, packages)
    assert not others, f"loaded beside {package}: {others}"
    absent = sorted(packages - set(sys.modules))
    assert not absent, f"{package} did not load {absent}"


def _walked(
    assembly: str,
    served: Callable[[str], FastAPI],
    phases: Mapping[str, Phase],
) -> None:
    from tests.scenarios.staff_road import Installation, first_administrator

    phase, path = sys.argv[1:]
    file = Path(path)
    if phase == "make":
        link = first_administrator(assembly)
        file.write_text(json.dumps({"seconds": {}, "recovery": {}, "link": link}))
        return
    state = json.loads(file.read_text())
    say(f"{phase}: the application is built")
    app = served(phase)
    say(f"{phase}: the application starts")
    here = Installation(state, app)
    say(f"{phase}: started")
    try:
        phases[phase](here)
        say(f"{phase}: walked to its end")
    except Exception:
        # the application's own hook leaves the words of an exception out
        traceback.print_exc()
        raise
    finally:
        here.running.__exit__(None, None, None)
    file.write_text(json.dumps(state))


def modules_page(here: Installation, off: frozenset[str]) -> Response:
    """The Modules page sent with exactly ``off`` unticked, and confirmed where
    it first says what that leaves. In a ``platform`` phase, by a platform
    administrator made as the server's command makes one; only their sign-in is
    left out. A choice counts from the next start."""
    from dotmac_kernel.config import settings
    from dotmac_kernel.platform_auth import require_platform_web_auth
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from scripts.create_platform_admin import upsert_admin
    from tests.scenarios.browser_forms import forms_of

    engine = create_engine(os.environ["PLATFORM_DATABASE_URL"])
    with Session(engine, expire_on_commit=False) as db:
        admin = upsert_admin(
            db, email="operator@example.test", password="made-up operator password 1"
        )
        db.commit()
    engine.dispose()
    page = "/platform/modules"
    overrides = here.app.dependency_overrides
    overrides[require_platform_web_auth] = lambda: admin
    try:
        client = TestClient(
            here.app,
            base_url=f"https://{settings.platform_root_domain}",
            follow_redirects=False,
            raise_server_exceptions=False,
        )
        drawn = here.open(client, page)
        offered = {
            box.value
            for form in forms_of(drawn.text)
            for box in form.boxes
            if box.name == "on"
        }
        assert off <= offered, f"not offered: {sorted(off - offered)}"
        answer: Response = here.send(client, drawn, page, on=sorted(offered - off))
        if answer.status_code == 200:  # what it leaves, shown before it is saved
            answer = here.send(client, answer, page)
        return answer
    finally:
        del overrides[require_platform_web_auth]


def day_job(here: Installation, module: str, code: str, at: datetime) -> str:
    """A job of a composed module as its runner starts it, at a moment the walk
    names; what it says it did."""
    from dotmac_kernel.audit_record import job_run
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.jobs import resolve_job_handler
    from dotmac_kernel.testing.commands import tenant_session

    manifests: Sequence[ModuleManifest] = here.app.state.assembly_spec.modules
    (job,) = (
        one
        for manifest in manifests
        if manifest.code == module
        for one in manifest.jobs
        if one.code == code
    )
    if job.mode == "own_session":
        raise LookupError(f"{module}.{code} opens its own sessions: not run here")
    organisation = here.organisation()
    with job_run(f"{module}.{code}"):
        with tenant_session(here.engine, organisation) as db:
            outcome = resolve_job_handler(job)(
                db, TenantScope(organisation), _run_of(here, module, code, at)
            )
    return str(getattr(outcome, "detail", ""))


def _run_of(here: Installation, module: str, code: str, at: datetime) -> JobRunContext:
    from dotmac_durable_timers.jobs import JobRunContext

    return JobRunContext(
        tenant_id=here.organisation(),
        module_code=module,
        job_code=code,
        generation=1,
        timer_id=uuid4(),
        idempotency_key=f"walk:{uuid4().hex}",
        attempt=1,
        scheduled_for=at,
        started_at=at,
    )


# -- the case's process ------------------------------------------------------


def how_it_ended(said: str, run: subprocess.CompletedProcess[str]) -> str:
    """All a walk leaves. The application writes its log to stderr only until it
    is built, then to stdout: a page's fault is there."""
    code = run.returncode
    ended = f"exit {code}"
    if code < 0:
        ended = f"stopped by {signal.Signals(-code).name}"
    steps = [x for x in run.stdout.splitlines() if x.startswith(STEP)]
    return "\n".join(
        (
            f"{said}: {ended}",
            "-- its last steps",
            *steps[-25:],
            "-- the end of stdout",
            run.stdout[-16000:],
            "-- the end of stderr",
            run.stderr[-16000:],
        )
    )


@dataclass(frozen=True)
class Application:
    """One installation: its database, and the phases walked on it."""

    environment: Mapping[str, str]
    state: Path
    files: Path

    def walk(self, program: str, *phases: str) -> None:
        for phase in phases:
            self._run(["-m", program, phase, str(self.state)], self.environment, phase)

    def _run(
        self, words: Sequence[str], environment: Mapping[str, str], said: str
    ) -> None:
        run = subprocess.run(  # noqa: S603 - a program of this repository
            [sys.executable, *words],
            cwd=_ROOT,
            env={
                **os.environ,
                **environment,
                "TENANCY": "single",
                "ENVIRONMENT": "test",
                "BRAND_APP_URL": "http://testserver",
                "FILES_STORAGE_DIR": str(self.files),
                # a hard stop leaves its place
                "PYTHONFAULTHANDLER": "1",
            },
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        assert run.returncode == 0, how_it_ended(said, run)

    @contextmanager
    def copied(self) -> Iterator[Application]:
        """The same installation beside this one: a database made from its own
        while nobody is connected, and what the walk keeps. What is done there
        never happens here."""
        from tests.servers import superuser_url, url_for

        superuser = superuser_url()
        was = self.environment["DATABASE_URL"].rpartition("/")[2]
        name = f"restored_{uuid4().hex[:12]}"
        server = create_engine(superuser, isolation_level="AUTOCOMMIT")
        try:
            with server.connect() as connection:
                connection.execute(
                    text(f'CREATE DATABASE "{name}" TEMPLATE "{was}" OWNER app_admin')
                )
                for role in ("app_user", "platform_api", "outbox_dispatcher"):
                    connection.execute(
                        text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}')
                    )
            state = self.state.with_name(f"{name}.json")
            state.write_text(self.state.read_text())
            yield replace(
                self,
                state=state,
                environment={
                    **self.environment,
                    "DATABASE_URL": url_for(superuser, name, user="app_user"),
                    "PLATFORM_DATABASE_URL": url_for(
                        superuser, name, user="platform_api"
                    ),
                },
            )
        finally:
            with server.connect() as connection:
                connection.execute(
                    text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                )
            server.dispose()

    @contextmanager
    def restored(self, backup_at: datetime) -> Iterator[Application]:
        """A copy put back from a backup: the restore tool's own command run on
        it, with the installation's own key. Nothing is confirmed: that is the
        server's next step."""
        from tests.servers import superuser_url, url_for

        with self.copied() as put_back:
            name = put_back.environment["DATABASE_URL"].rpartition("/")[2]
            put_back._run(
                [
                    "-c",
                    "from dotmac_kernel.app_keys import main; raise SystemExit(main())",
                    "pause",
                    "--backup-time",
                    backup_at.isoformat(timespec="seconds"),
                ],
                {
                    **put_back.environment,
                    "MIGRATION_DATABASE_URL": url_for(superuser_url(), name),
                },
                "pause",
            )
            yield put_back


@contextmanager
def installed(ini: Path, folder: Path) -> Iterator[Application]:
    """An empty database brought to what ``ini`` names, with a key of its own."""
    from dotmac_kernel.testing.template_database import TemplateDatabases, TemplateSpec

    from tests.servers import superuser_url
    from tests.small_applications.installation import installation, upgrade

    def migrate(url: URL, target: str) -> None:
        upgrade(ini, url, target)

    state = TemplateSpec(
        build=migrate, inputs=(ini, _ROOT / "alembic"), owner="app_admin"
    )
    templates = TemplateDatabases(superuser_url())
    try:
        with installation(templates, state) as environment:
            yield Application(
                {**environment, "SESSION_HASH_SECRET": f"made-up-{uuid4().hex * 2}"},
                folder / "walk.json",
                folder / "files",
            )
    finally:
        templates.close()
