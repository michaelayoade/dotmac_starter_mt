"""Job runner entrypoint: a second process from the same image.

    python -m dotmac_durable_timers.run --assembly package.module:attr

``attr`` is a ``ProductAssemblySpec`` or a zero-argument callable returning
one.  The runner reads that assembly's ``ModuleRegistry.jobs()``, so it runs
exactly the jobs the web process declares, from the same pins.

Two database credentials, each read from a FILE (a tmpfs secret mount).  The
path is an argument or a ``*_FILE`` variable; the value is never an argument,
never in the environment and never logged.  A file must be a regular file (not a
symlink), mode 0400, owned by the running user or root:

* ``--dispatcher-dsn-file`` / ``RELAY_DISPATCHER_DATABASE_URL_FILE`` - the
  least-privilege ``outbox_dispatcher`` role: claim and settle outbox rows only,
  never a tenant read;
* for platform jobs only, ``--platform-dispatcher-dsn-file``
  (``platform_outbox_dispatcher``) and ``--platform-database-dsn-file``
  (``platform_api``);
* ``--database-dsn-file`` (alias ``--app-dsn-file``) / ``DATABASE_URL_FILE`` -
  the RLS-enforced ``app_user`` role, scoped per event to that event's tenant
  for every handler and every tenant read.

Health: a heartbeat file (``--heartbeat-file``, default under /tmp) is refreshed
by a background thread and stamped after each reconcile pass; the deploy probe
runs ``python -m dotmac_durable_timers.probe ping`` (process alive) and
``... probe tick`` (scheduler still reconciling).

Refuses to start (exit 2, nothing claimed) when: the assembly cannot be
loaded; ``durable_timers`` is absent, disabled or lacks the tenant plane; a
declared job uses the platform plane and ``durable_timers`` lacks it; the
assembly binds no health sink under ``durable_timers.health_sink``; no source
application is named; either DSN is missing; or the database read-back of the
two roles fails (same role, a superuser or BYPASSRLS tenant role, or a
dispatcher that can read tenant data).

Job wake-ups are claimed one at a time; a due job becomes a run. Runs of tasks
and jobs execute in child processes (``worker``), watched by ``supervisor``,
under lane settings from ``providers["durable_timers.lanes"]``. On SIGTERM or
SIGINT nothing more is claimed; running work has ``grace_seconds`` (20) to
finish, then is asked to stop, then killed after ``stop_seconds`` (5), and every
repeatable run is handed back at once. The container's ``stop_grace_period`` must
exceed the total: at least 40 s.

This file is the composition root: it is the only place that builds engines and
reads the ambient clock.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import signal
import socket
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.modules import AnyManifest, ModuleManifest

from dotmac_durable_timers.dispatch import JobDispatchTransport
from dotmac_durable_timers.dsnfile import DsnFileError, resolve_dsn
from dotmac_durable_timers.execution import install_job_specs
from dotmac_durable_timers.health import HEALTH_SINK_PROVIDER_KEY
from dotmac_durable_timers.heartbeat import DEFAULT_PATH, Heartbeat
from dotmac_durable_timers.jobs import JobCatalogue
from dotmac_durable_timers.limits import (
    LANES_PROVIDER_KEY,
    RunnerSettings,
    SettingsError,
    SettingsProvider,
)
from dotmac_durable_timers.organisations import (
    TENANT_IDS_PROVIDER_KEY,
    Organisations,
    legacy_tenant_settings,
    session_preparer,
)
from dotmac_durable_timers.rolecheck import (
    RoleSplitError,
    verify_platform_split,
    verify_role_split,
)
from dotmac_durable_timers.runner import JobRunner
from dotmac_durable_timers.supervisor import Supervisor

logger = logging.getLogger("dotmac_durable_timers.run")

MODULE_CODE: Final[str] = "durable_timers"
RUNNABLE_MODES: Final[tuple[str, ...]] = ("transaction", "own_session")
EXIT_REFUSED: Final[int] = 2
RIGHTS_PROVIDER_KEY: Final[str] = "durable_timers.runner_rights"


class RunnerConfigError(RuntimeError):
    """The runner refused to start; the message names what is missing."""


def _clock() -> datetime:
    return datetime.now(UTC)


def load_assembly(target: str) -> object:
    module_name, sep, attr = target.partition(":")
    if not sep or not module_name or not attr:
        raise RunnerConfigError("--assembly must be 'package.module:attr'")
    try:
        value = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise RunnerConfigError(f"cannot load assembly {target!r}: {exc}") from exc
    return value() if callable(value) else value


def prepare(
    spec: object, *, source_application: str | None
) -> tuple[JobCatalogue, object]:
    """Validate the assembly and install the process vocabularies.

    Returns the job catalogue and the bound health sink.  Pure of any database.
    """
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
    from dotmac_kernel.contributions import (
        ContributionRegistry,
        install_contributions,
    )
    from dotmac_kernel.modules import ModuleRegistry
    from dotmac_kernel.outbox_event_types import (
        OutboxEventTypeRegistry,
        install_outbox_event_types,
    )
    from dotmac_kernel.planes import ModulePlane
    from dotmac_kernel.source_applications import install_host_application

    if not isinstance(spec, ProductAssemblySpec):
        raise RunnerConfigError("the assembly must be a ProductAssemblySpec")
    registry = ModuleRegistry(spec.modules)
    disabled = set(spec.disabled_modules)
    if MODULE_CODE not in registry.enabled_codes(disabled):
        raise RunnerConfigError(f"module {MODULE_CODE!r} is absent or disabled")
    selected = {
        ModulePlane(p)
        for selection in spec.module_planes
        if selection.module == MODULE_CODE
        for p in selection.planes
    }
    if ModulePlane.TENANT not in selected:
        raise RunnerConfigError(
            f"module {MODULE_CODE!r} must select the tenant plane in the assembly"
        )
    platform_jobs = sorted(
        f"{code}.{job.code}"
        for code, job in registry.jobs(disabled, module_planes=spec.module_planes)
        if ModulePlane(job.plane) == ModulePlane.PLATFORM
    )
    if platform_jobs and ModulePlane.PLATFORM not in selected:
        raise RunnerConfigError(
            f"module {MODULE_CODE!r} must select the platform plane to run the "
            f"platform jobs {', '.join(platform_jobs)}"
        )
    sink = spec.providers.get(HEALTH_SINK_PROVIDER_KEY)
    if sink is None or not hasattr(sink, "job_dead_lettered"):
        raise RunnerConfigError(
            f"no health sink bound: set providers[{HEALTH_SINK_PROVIDER_KEY!r}] "
            "(LoggingHealthSink is an explicit log-only choice)"
        )
    supplier = spec.providers.get(TENANT_IDS_PROVIDER_KEY)
    if supplier is not None and not callable(supplier):
        raise RunnerConfigError(
            f"providers[{TENANT_IDS_PROVIDER_KEY!r}] must be callable"
        )
    try:
        legacy_tenant_settings(spec.providers)
        session_preparer(spec.providers)
    except TypeError as exc:
        raise RunnerConfigError(str(exc)) from exc
    if not source_application:
        raise RunnerConfigError(
            "name this application with --source-application or "
            "DOTMAC_SOURCE_APPLICATION (audit attribution)"
        )
    manifests = list(registry.startup_order())
    install_audit_actions(AuditActionRegistry.from_manifests(manifests))
    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests(manifests))
    install_host_application(source_application)
    # A job may act on what other modules contributed (the recycle bin's record
    # types), exactly as the web process does.
    install_contributions(ContributionRegistry(manifests), disabled)
    catalogue = JobCatalogue.from_registry(
        registry, disabled, module_planes=spec.module_planes
    )
    return catalogue, sink


def task_plan(
    spec: object, catalogue: JobCatalogue
) -> tuple[SettingsProvider, frozenset[str]]:
    """The lanes to run and where their settings come from. Refuses a declared
    task this runner cannot run, and settings that contradict each other."""
    from dotmac_kernel.modules import ModuleRegistry

    registry = ModuleRegistry(spec.modules)  # type: ignore[attr-defined]
    tasks = [
        (manifest.code, task)
        for manifest in registry.startup_order()
        for task in getattr(manifest, "tasks", ())
    ]
    unsupported = sorted(
        f"{code}:{task.code} (mode {task.mode!r})"
        for code, task in tasks
        if task.mode not in RUNNABLE_MODES
    )
    if unsupported:
        raise RunnerConfigError(
            "these tasks use a mode this runner does not support yet: "
            + ", ".join(unsupported)
        )
    lanes = frozenset(
        {task.lane for _, task in tasks}
        | {entry.spec.lane for entry in catalogue.entries()}
    )
    provider = spec.providers.get(LANES_PROVIDER_KEY, RunnerSettings)  # type: ignore[attr-defined]
    if not callable(provider):
        raise RunnerConfigError(
            f"providers[{LANES_PROVIDER_KEY!r}] must be a callable returning "
            "RunnerSettings"
        )
    try:
        settings = provider()
        if not isinstance(settings, RunnerSettings):
            raise RunnerConfigError(f"{LANES_PROVIDER_KEY} must give RunnerSettings")
        settings.with_declared(lanes | {"default"})
    except SettingsError as exc:
        raise RunnerConfigError(str(exc)) from exc
    return provider, lanes


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """This process's environment without the dispatcher's settings. Not a
    security wall: a child runs as the same system user."""
    return {
        k: v
        for k, v in environ.items()
        if "DISPATCHER" not in k.upper()
        and not k.upper().startswith("PLATFORM_DATABASE_URL")
    }


def parent_url(dsn: str) -> str:
    """The parent's own statements are short and must not hang its loop."""
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    if not url.drivername.startswith("postgresql"):
        return dsn
    query = dict(url.query)
    for key, value in (
        ("connect_timeout", "5"),
        ("keepalives", "1"),
        ("keepalives_idle", "10"),
        ("keepalives_interval", "5"),
        ("keepalives_count", "3"),
        ("tcp_user_timeout", "10000"),
    ):
        query.setdefault(key, value)
    options = query.get("options", "")
    query["options"] = (
        f"{options} -c statement_timeout=5000 -c lock_timeout=4000".strip()
    )
    return url.set(query=query).render_as_string(hide_password=False)


def check_login_rights(spec: object, dsn: str) -> None:
    """An assembly that lists the rights of its runner's login (the provider
    ``durable_timers.runner_rights``) is held to that list: nothing more,
    nothing less, or the runner stays off."""
    listed = spec.providers.get(RIGHTS_PROVIDER_KEY)  # type: ignore[attr-defined]
    if listed is None:
        return
    from dotmac_kernel.runner_rights import (
        other_databases,
        require_runner_rights,
        run_start_checks,
    )
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    rights = listed()
    # No statement timeout: the check reads the whole catalogue.
    engine = create_engine(dsn, poolclass=NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            require_runner_rights(connection, rights)
            others = other_databases(connection)
    finally:
        engine.dispose()
    if others:
        # Printed, not logged: the log keeps no names.
        print(
            f"note: the login {rights.login} may also connect to: {', '.join(others)}",
            file=sys.stderr,
        )
    run_start_checks(rights.login)


def _dsn(path_arg: str | None, env_name: str) -> str:
    try:
        return resolve_dsn(path_arg, env_name)
    except DsnFileError as exc:
        raise RunnerConfigError(str(exc)) from exc


def opens_passwords(modules: Iterable[AnyManifest]) -> bool:
    """Whether the job runner of an application with this list opens stored
    passwords: only the integrator does. By the list, which is what the server
    was given (`app.frame.description`), not by what is switched off now: a key
    file doesn't come and go with a switch."""
    return any(
        isinstance(one, ModuleManifest) and one.code == "integration" for one in modules
    )


def install_app_keys(assembly: Any, db: Any) -> None:
    """The keys this process needs, or `AppKeyError`. The runner and its task
    processes hold the private half where the application has the integrator
    (`opens_passwords`); otherwise the public one, as the web process does, and
    then the private one may not even be there to read. In production a missing
    key refuses the start."""
    from dotmac_kernel import app_keys

    role = "worker" if opens_passwords(assembly.modules) else "web"
    app_keys.start_check(role, db)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dotmac_durable_timers.run")
    parser.add_argument("--assembly", required=True, help="package.module:attr")
    parser.add_argument(
        "--dispatcher-dsn-file",
        help="path of the file holding the outbox_dispatcher DSN "
        "(else the RELAY_DISPATCHER_DATABASE_URL_FILE variable)",
    )
    parser.add_argument(
        "--database-dsn-file",
        "--app-dsn-file",
        help="path of the file holding the app_user DSN "
        "(else the DATABASE_URL_FILE variable)",
    )
    parser.add_argument(
        "--platform-dispatcher-dsn-file",
        help="with platform jobs: the platform_outbox_dispatcher DSN "
        "(else RELAY_PLATFORM_DISPATCHER_DATABASE_URL_FILE)",
    )
    parser.add_argument(
        "--platform-database-dsn-file",
        help="with platform jobs: the platform_api DSN "
        "(else PLATFORM_DATABASE_URL_FILE)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="make the start checks and exit; for the deploy",
    )
    parser.add_argument("--heartbeat-file", default=DEFAULT_PATH)
    parser.add_argument(
        "--batch-size",
        type=int,
        choices=(1,),
        default=1,
        help="reserved: the runner claims one event at a time",
    )
    parser.add_argument(
        "--source-application", default=os.environ.get("DOTMAC_SOURCE_APPLICATION")
    )
    parser.add_argument("--worker-id", default=f"{socket.gethostname()}:{os.getpid()}")
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--reconcile-interval", type=float, default=30.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from dotmac_kernel.logging import setup_logging

    setup_logging()
    args = build_parser().parse_args(argv)
    from dotmac_kernel.module_choice import (
        ChoiceUnreadable,
        ChoiceWaiting,
        for_worker,
        watch,
    )

    try:
        # ``--check`` is made before the web app has started again.
        assembly = for_worker(load_assembly(args.assembly), wait=not args.check)
        catalogue, sink = prepare(assembly, source_application=args.source_application)
        lanes_provider, declared_lanes = task_plan(assembly, catalogue)
        dispatcher_dsn = _dsn(
            args.dispatcher_dsn_file, "RELAY_DISPATCHER_DATABASE_URL_FILE"
        )
        tenant_dsn = _dsn(args.database_dsn_file, "DATABASE_URL_FILE")
        if dispatcher_dsn == tenant_dsn:
            raise RunnerConfigError(
                "the dispatcher and tenant DSNs are identical; they must be two "
                "different database roles"
            )
        # Read only where there is platform work.
        platform_dsns: tuple[str, str] | None = None
        if catalogue.on(platform=True):
            platform_dsns = (
                _dsn(
                    args.platform_dispatcher_dsn_file,
                    "RELAY_PLATFORM_DISPATCHER_DATABASE_URL_FILE",
                ),
                _dsn(args.platform_database_dsn_file, "PLATFORM_DATABASE_URL_FILE"),
            )
    except (RunnerConfigError, ChoiceUnreadable, ChoiceWaiting) as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return EXIT_REFUSED

    from dotmac_kernel.app_keys import AppKeyError
    from dotmac_kernel.messaging.relay import RelayPolicy
    from dotmac_kernel.runner_rights import RunnerRightsError
    from dotmac_kernel.session_runtime import DatabaseRuntime

    runtimes: list[DatabaseRuntime] = []

    def _dispose_all() -> None:
        for runtime in runtimes:
            runtime.engine.dispose()
            runtime.platform_engine.dispose()

    try:
        # Engine construction is inside the refusal path too: a malformed DSN
        # exits 2 with the exception type only (never the DSN text).
        tenant_runtime = DatabaseRuntime.from_urls(
            database_url=parent_url(tenant_dsn),
            platform_database_url=None
            if platform_dsns is None
            else parent_url(platform_dsns[1]),
            hide_parameters=True,
            legacy_tenant_settings=legacy_tenant_settings(
                assembly.providers  # type: ignore[attr-defined]
            ),
        )
        runtimes.append(tenant_runtime)
        dispatcher_runtime = DatabaseRuntime.from_urls(
            database_url=parent_url(dispatcher_dsn),
            hide_parameters=True,
            pool_size=1,
            max_overflow=0,
        )
        runtimes.append(dispatcher_runtime)
        verify_role_split(
            tenant_factory=tenant_runtime.session_factory,
            dispatcher_factory=dispatcher_runtime.session_factory,
        )
        platform_claims = None
        if platform_dsns is not None:
            platform_dispatcher_runtime = DatabaseRuntime.from_urls(
                database_url=parent_url(platform_dsns[0]),
                hide_parameters=True,
                pool_size=1,
                max_overflow=0,
            )
            runtimes.append(platform_dispatcher_runtime)
            platform_claims = platform_dispatcher_runtime.session_factory
            verify_platform_split(
                platform_factory=tenant_runtime.platform_session_factory,
                dispatcher_factory=platform_claims,
                tenant_factory=tenant_runtime.session_factory,
            )
        check_login_rights(assembly, tenant_dsn)
        with tenant_runtime.session_factory() as key_db:
            install_app_keys(assembly, key_db)
    except Exception as exc:
        _dispose_all()
        named = isinstance(exc, RoleSplitError | RunnerRightsError | AppKeyError)
        reason = str(exc) if named else type(exc).__name__
        print(
            f"refusing to start: database role check failed: {reason}", file=sys.stderr
        )
        return EXIT_REFUSED
    if args.check:
        _dispose_all()
        print("the runner may start")
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    watch(stop.set)
    organisations = Organisations(
        tenant_runtime,
        assembly.providers.get(TENANT_IDS_PROVIDER_KEY),  # type: ignore[attr-defined]
    )
    transport = JobDispatchTransport(
        organisations=organisations,
        catalogue=catalogue,
        health=sink,  # type: ignore[arg-type]
        clock=_clock,
        settings=lambda: supervisor.settings,
    )
    install_job_specs({entry.key: entry.spec for entry in catalogue.entries()})
    supervisor = Supervisor(
        organisations=organisations,
        tenant_runtime=tenant_runtime,
        dispatcher_session_factory=dispatcher_runtime.session_factory,
        child_env=child_environment(os.environ),
        child_load={
            "assembly": args.assembly,
            "source_application": args.source_application,
            # Sent over the child's pipe, not in its environment or arguments.
            "database_url": tenant_dsn,
        },
        platform_child_load=None
        if platform_dsns is None
        else {
            "assembly": args.assembly,
            "source_application": args.source_application,
            "database_url": platform_dsns[1],
            "platform_database_url": platform_dsns[1],
        },
        platform_dispatcher_session_factory=platform_claims,
        settings_provider=lanes_provider,
        declared_lanes=declared_lanes,
        health_sink=sink,  # type: ignore[arg-type]
        runner_name=args.worker_id,
    )
    runner = JobRunner(
        organisations=organisations,
        supervisor=supervisor,
        platform_dispatcher_session_factory=platform_claims,
        catalogue=catalogue,
        transport=transport,
        dispatcher_session_factory=dispatcher_runtime.session_factory,
        tenant_runtime=tenant_runtime,
        worker_id=args.worker_id,
        clock=_clock,
        policy=RelayPolicy(batch_size=1),
        reconcile_interval_seconds=args.reconcile_interval,
        poll_interval_seconds=args.poll_interval,
        heartbeat=Heartbeat(
            args.heartbeat_file, worker_id=args.worker_id, clock=_clock
        ),
    )
    try:
        runner.run_forever(stop)
    finally:
        _dispose_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
