"""The relay process an application runs beside itself.

    python -m dotmac_kernel.messaging.relay_process --assembly package.module:attr
    python -m dotmac_kernel.messaging.relay_process --probe

`attr` is the application's `ProductAssemblySpec` (or a zero-argument callable
returning one). The assembly is built exactly as the web process builds it
(`create_app`), so handlers see the same declared vocabularies. The handlers are
the enabled modules' `event_handlers` plus any in
`providers["outbox.event_handlers"]`.

Two database roles, each as a URL or as a `*_FILE` path holding it:
`RELAY_DISPATCHER_DATABASE_URL` (the `outbox_dispatcher` role: claim and settle
only) and `DATABASE_URL` (the RLS-enforced `app_user` role, scoped to each
event's tenant).

The process claims ONLY the registered event types, one event at a time, so
other consumers' events are never leased, SIGTERM stops after the event in hand,
and a crash charges an attempt to that event alone. A handler for a type that an
assembled module claims for its own consumer
(`ModuleManifest.claimed_event_types`) is refused at start. Due events of any
other type stay `pending` and are not claimed ("parked"), and the housekeeping
closes those nobody will ever take (`close_unheard`). Nothing is claimed while
the `app_user` login does not answer.

The tenant role must own no table or schema, directly or through membership.

A second thread does the housekeeping, tenant by tenant, as `app_user`, so it
never delays delivery: it counts parked events, and it removes this relay's
expired completion records unless their event is still `pending` or `claimed`,
and it closes events nobody listens to.
The tenants are read from `public.tenants`; a login that cannot read it is
refused at start. A count that fails later is reported as `parked: null` with
`parked_error` (degraded) and changes nothing else. The application schedules
nothing. Records of a handler that is no longer registered are left in place.

The status file says that the loop is passing (`loop_at`, `busy_since`, `pid`,
`worker_id`), and separately how delivery is going (`last_success_at`,
`consecutive_failures`). `--probe` checks only that the loop is passing and its
process exists. A handler must finish inside the lease, and the container stop
grace must be longer than the longest handler.

Tenant outbox only. Platform events keep `messaging.platform_worker`.

Limits and intervals are `dotmac_kernel.config.RelaySettings`
(`OUTBOX_RELAY_*`).
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import logging
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from typing import cast as typed_as

from sqlalchemy import Uuid, cast, delete, func, or_, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from dotmac_kernel.config import (
    RelaySettings,
    Settings,
    SettingsError,
    load_settings,
    settings,
)
from dotmac_kernel.contributions import EventHandlerSpec
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.given_up import (
    COMPLETION_RETENTION_DAYS,
    NOBODY,
    UNHEARD_WAIT_DAYS,
    keep_removed_until,
    listener_types,
    open_condition,
)
from dotmac_kernel.history_seals import seal_every_company
from dotmac_kernel.idempotency import purge_expired
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.jobs import resolve_declared_handler
from dotmac_kernel.messaging.handlers import (
    EVENT_HANDLERS_PROVIDER_KEY,
    EventHandler,
    EventHandlerFunction,
    EventHandlerRegistrationError,
    EventHandlerRegistry,
    HandlerTransport,
    queues,
)
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.messaging.relay import ClaimedEvent, RelayPolicy
from dotmac_kernel.messaging.worker import DeliveryTransport, run_once_by_type
from dotmac_kernel.middleware.rate_limit import build_anonymous_rate_limit
from dotmac_kernel.middleware.security_headers import (
    _validate_content_security_policy_override,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.module_choice import owing_call
from dotmac_kernel.monitoring import events, setup_monitoring
from dotmac_kernel.monitoring.context import bind_context
from dotmac_kernel.monitoring.metrics import clear_stale_files, failed
from dotmac_kernel.outbox_event_types import (
    KERNEL_EVENT_TYPES,
    active_outbox_event_types,
    unheard_event_types,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.source_applications import (
    InvalidSourceApplicationError,
    validate_source_application,
)

logger = logging.getLogger("dotmac_kernel.messaging.relay_process")

EXIT_REFUSED: Final[int] = 2
SessionFactory = Callable[[], Session]


class RelayStartupError(RuntimeError):
    """The relay refused to start. The message never carries a URL."""


def load_assembly(target: str) -> object:
    module_name, separator, attr = target.partition(":")
    if not separator or not module_name or not attr:
        raise RelayStartupError("--assembly must be 'package.module:attr'")
    try:
        value = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise RelayStartupError(
            f"cannot load assembly {target!r}: {type(exc).__name__}"
        ) from exc
    return value() if callable(value) else value


def handlers_of(
    spec: object,
    declared: Iterable[tuple[str, EventHandlerSpec]] = (),
) -> EventHandlerRegistry:
    """The application's own handlers merged with the modules' declared ones."""
    providers = getattr(spec, "providers", None) or {}
    own = providers.get(EVENT_HANDLERS_PROVIDER_KEY)
    if own is not None and not isinstance(own, EventHandlerRegistry):
        raise RelayStartupError(
            f"providers[{EVENT_HANDLERS_PROVIDER_KEY!r}] must be an "
            "EventHandlerRegistry"
        )
    registry = EventHandlerRegistry()
    try:
        if own is not None:
            for event_type in own.event_types:
                for handler in own.handlers_for(event_type):
                    registry.register(event_type, handler)
        for code, item in declared:
            handle = (
                queues(item.name, item.task)
                if item.task
                else _resolved(item.name, item.handler)
            )
            if item.even_off:
                handle = typed_as(EventHandlerFunction, owing_call(code, handle))
            registry.register(
                item.event_type,
                EventHandler(
                    name=item.name,
                    handle=handle,
                    dead_letter=None
                    if item.dead_letter is None
                    else _resolved(item.name, item.dead_letter),
                    manages_transaction=item.manages_transaction,
                ),
            )
    except EventHandlerRegistrationError as exc:
        raise RelayStartupError(str(exc)) from None
    if not registry.event_types:
        raise RelayStartupError("no event handler is declared or bound")
    return registry


def _resolved(name: str, path: str) -> EventHandlerFunction:
    return typed_as(
        EventHandlerFunction,
        resolve_declared_handler("event", name, path, "(event, tenant_db)"),
    )


def refuse_claimed_handler_types(registry: EventHandlerRegistry) -> None:
    """A type a module claims for its own consumer has no other: two claimers
    would take each other's events."""
    declared = active_outbox_event_types()
    taken = [
        f"{t} (claimed by module {declared.claimant(t)})"
        for t in registry.event_types
        if declared.claimant(t) is not None
    ]
    if taken:
        raise RelayStartupError("handlers for claimed event types: " + ", ".join(taken))


def undeclared_handler_types(registry: EventHandlerRegistry) -> list[str]:
    declared = active_outbox_event_types()
    return [
        t
        for t in registry.event_types
        if t not in KERNEL_EVENT_TYPES and declared.owner(t) is None
    ]


def database_url(name: str) -> str:
    path = os.environ.get(f"{name}_FILE", "").strip()
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise RelayStartupError(
                f"cannot read the file named by {name}_FILE: {type(exc).__name__}"
            ) from None
    else:
        value = os.environ.get(name, "").strip()
    if not value:
        raise RelayStartupError(f"set {name} or {name}_FILE")
    return value


_ROLE_FACTS = text(
    "SELECT current_user::text, r.rolsuper, r.rolbypassrls, current_database() "
    "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
)
_DISPATCHER_FACTS = text(
    "SELECT pg_catalog.has_table_privilege("
    "current_user, 'public.outbox_events', 'SELECT')"
)
# Read from the function body: refuses a database whose claim does not charge a
# reclaimed lease (kernel 0038 not applied).
_CHARGES_RECLAIM = text(
    "SELECT pg_catalog.strpos(p.prosrc, :marker) > 0 FROM pg_catalog.pg_proc p "
    "WHERE p.oid = pg_catalog.to_regprocedure(:signature)"
)
_CHARGE_MARKER: Final[str] = "CASE WHEN status = 'claimed' THEN 1"
_CAN_EXECUTE = text(
    "SELECT pg_catalog.has_function_privilege(current_user, :signature, 'EXECUTE')"
)
_TYPED_CLAIM: Final[str] = (
    "public.claim_outbox_batch_by_type(text, integer, integer, text[])"
)
_REQUIRED_FUNCTIONS: Final[tuple[str, ...]] = (
    _TYPED_CLAIM,
    "public.settle_outbox_event(uuid, text, text, timestamptz, integer, text)",
)


# A tenant login runs the handlers, so it must be bound by row security: no role
# that owns a table or schema, and none of the privileged kernel roles.
_TENANT_FORBIDDEN: Final[tuple[str, ...]] = ("app_admin", "outbox_dispatcher")
_IS_MEMBER = text(
    "SELECT COALESCE((SELECT pg_catalog.pg_has_role(current_user, r.oid, 'MEMBER') "
    "FROM pg_catalog.pg_roles r WHERE r.rolname = :role), false)"
)
# Counted through membership too: an owner reached that way is still an owner.
_OWNED = text(
    "SELECT count(*) FROM ("
    "SELECT c.relowner AS owner FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_' "
    "UNION ALL "
    "SELECT n.nspowner FROM pg_catalog.pg_namespace n "
    "WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
    ") AS owned WHERE pg_catalog.pg_has_role(current_user, owned.owner, 'MEMBER')"
)


def verify_database_roles(
    *, dispatcher_factory: SessionFactory, tenant_factory: SessionFactory
) -> None:
    """Refuse unless the two URLs really are the dispatcher and a tenant role."""
    problems: list[str] = []
    with tenant_factory() as db:
        tenant = db.execute(_ROLE_FACTS).one()
        problems += [
            f"the tenant role is a member of {role}"
            for role in _TENANT_FORBIDDEN
            if db.scalar(_IS_MEMBER, {"role": role})
        ]
        owned = db.scalar(_OWNED)
        if owned:
            problems.append(
                f"the tenant role owns {owned} table(s) or schema(s), directly or "
                "through membership (is this the application's own login?)"
            )
    with dispatcher_factory() as db:
        dispatcher = db.execute(_ROLE_FACTS).one()
        can_read = db.scalar(_DISPATCHER_FACTS)
        if not db.scalar(
            _CHARGES_RECLAIM, {"marker": _CHARGE_MARKER, "signature": _TYPED_CLAIM}
        ):
            problems.append(
                "the typed claim does not charge a reclaimed lease (kernel "
                "migration 0038_outbox_relay_process, or its port, is not applied)"
            )
        else:
            problems += [
                f"the dispatcher role cannot EXECUTE {signature}"
                for signature in _REQUIRED_FUNCTIONS
                if not db.scalar(_CAN_EXECUTE, {"signature": signature})
            ]
    if tenant[0] == dispatcher[0]:
        problems.append("both URLs log in as the same role")
    for label, facts in (("tenant", tenant), ("dispatcher", dispatcher)):
        if facts[1] or facts[2]:
            problems.append(f"the {label} role is superuser or BYPASSRLS")
    if tenant[3] != dispatcher[3]:
        problems.append("the two URLs name different databases")
    if can_read:
        problems.append("the dispatcher role can read public.outbox_events")
    if problems:
        raise RelayStartupError("; ".join(problems))


def policy_from(config: RelaySettings) -> RelayPolicy:
    return RelayPolicy(
        batch_size=1,
        max_attempts=config.max_attempts,
        base_backoff_seconds=config.base_backoff_seconds,
        max_backoff_seconds=config.max_backoff_seconds,
        stale_lease_seconds=config.lease_seconds,
        max_deferrals=config.max_deferrals,
    )


#: Once the process variable for the days a record is kept.
_GONE_VARIABLE: Final = "OUTBOX_RELAY_COMPLETION_RETENTION_DAYS"


def check_settings(config: RelaySettings) -> None:
    """Refused rather than ignored: a longer value than the setting's would
    otherwise be dropped without a word."""
    if os.environ.get(_GONE_VARIABLE):
        raise RelayStartupError(
            f"{_GONE_VARIABLE} is now the setting relay.completion_retention_days: "
            "set it there and remove the variable"
        )


def completion_retention(config: RelaySettings) -> Callable[[Session], timedelta]:
    """The setting's days, and never less than the longest a held event can
    wait: one hour for each permitted deferral."""

    def kept(db: Session) -> timedelta:
        days = resolve(db, COMPLETION_RETENTION_DAYS, tenant_id=None)
        return max(timedelta(days=days), timedelta(hours=config.max_deferrals))

    return kept


_SOURCE_APPLICATION_SHAPE: Final[str] = (
    "lowercase letters, digits and underscores, starting with a letter, 2-64 characters"
)


def check_environment(config: RelaySettings, app_settings: Settings) -> None:
    """Refuse a bad setting by name before anything would echo its value."""
    check_settings(config)
    declared = app_settings.source_application.strip()
    for name, codes in (
        ("SOURCE_APPLICATION", [declared] if declared else []),
        (
            "ACCEPTED_SOURCE_APPLICATIONS",
            app_settings.accepted_source_application_set,
        ),
    ):
        try:
            for code in codes:
                validate_source_application(code)
        except InvalidSourceApplicationError:
            raise RelayStartupError(
                f"{name}: expected {_SOURCE_APPLICATION_SHAPE}"
            ) from None
    if app_settings.tenancy not in {"single", "multi"}:
        raise RelayStartupError("TENANCY: expected 'single' or 'multi'")
    try:
        _validate_content_security_policy_override(app_settings.content_security_policy)
    except ValueError:
        raise RelayStartupError(
            "CONTENT_SECURITY_POLICY: expected empty, or a policy that only "
            "tightens the kernel default"
        ) from None
    try:
        build_anonymous_rate_limit(app_settings)
    except Exception:
        raise RelayStartupError(
            "ANONYMOUS_RATE_LIMIT_ROUTES, _REQUESTS, _WINDOW_SECONDS, _STORE or "
            "_KEY_SECRET: expected a valid anonymous rate-limit declaration"
        ) from None
    directory = Path(config.status_path).parent
    if not directory.is_dir() or not os.access(directory, os.W_OK):
        raise RelayStartupError(
            "OUTBOX_RELAY_STATUS_PATH: expected a file in an existing, "
            "writable directory"
        )


def open_runtime(name: str, pool_size: int) -> DatabaseRuntime:
    """The runtime for the URL named `name`, proven to connect."""
    url = database_url(name)
    try:
        make_url(url)
        runtime = DatabaseRuntime.from_urls(
            database_url=url,
            hide_parameters=True,
            pool_size=pool_size,
            max_overflow=0,
        )
    except Exception:
        raise RelayStartupError(
            f"{name}: expected a database URL, "
            "postgresql+psycopg://role@host:port/database"
        ) from None
    try:
        with runtime.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        runtime.engine.dispose()
        runtime.platform_engine.dispose()
        raise RelayStartupError(
            f"{name}: cannot connect ({type(exc).__name__}); check the role, "
            "password, host and database"
        ) from None
    return runtime


def write_status(path: Path, payload: Mapping[str, object]) -> None:
    """Atomically replace the status file the probe and health checks read."""
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(dict(payload), stream)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def read_status(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def status_is_fresh(path: Path, *, max_age_seconds: float, now: float) -> bool:
    """True when the writing process exists and its loop passed, or took an
    event in hand, within `max_age_seconds`."""
    status = read_status(path) or {}
    pid = status.get("pid")
    marks = [
        value
        for value in (status.get("loop_at"), status.get("busy_since"))
        if isinstance(value, int | float)
    ]
    if not isinstance(pid, int) or pid <= 0 or not marks or not _pid_alive(pid):
        return False
    return 0 <= now - max(marks) <= max_age_seconds


class _Status:
    def __init__(self, path: Path, worker_id: str) -> None:
        self.path = path
        self.worker_id = worker_id
        self.loop_at: float | None = None
        self.busy_since: float | None = None
        self.last_success_at: float | None = None
        self.consecutive_failures = 0
        # (counts, error), replaced whole by the housekeeping thread.
        self.parked: tuple[dict[str, int] | None, str | None] = (None, None)

    def write(self) -> None:
        counts, error = self.parked
        try:
            write_status(
                self.path,
                {
                    "pid": os.getpid(),
                    "worker_id": self.worker_id,
                    "loop_at": self.loop_at,
                    "busy_since": self.busy_since,
                    "last_success_at": self.last_success_at,
                    "consecutive_failures": self.consecutive_failures,
                    "parked_total": None if counts is None else sum(counts.values()),
                    "parked": counts,
                    "parked_error": error,
                },
            )
        except OSError as exc:
            logger.error("cannot write the status file: %s", type(exc).__name__)


class _ObservedTransport:
    """Records in the status what the relay is doing with the event in hand."""

    def __init__(self, inner: DeliveryTransport, status: _Status) -> None:
        self._inner = inner
        self._status = status

    def __getattr__(self, name: str) -> object:
        # `dead_letter` and `completion_state` exist only if the transport has them.
        return getattr(self._inner, name)

    def deliver(
        self, event: ClaimedEvent, tenant_db: Session, **held: Set[str]
    ) -> None:
        self._status.busy_since = time.time()
        self._status.write()
        try:
            with bind_context(
                correlation_id=event.correlation_id,
                tenant_id=str(event.tenant_id),
                event_id=str(event.id),
                event_type=event.event_type,
            ):
                self._inner.deliver(event, tenant_db, **held)
        except DeliveryDeferred:
            raise
        except Exception:
            self._status.consecutive_failures += 1
            raise
        else:
            self._status.consecutive_failures = 0
            self._status.last_success_at = time.time()
        finally:
            self._status.busy_since = None


def _tenant_ids(runtime: DatabaseRuntime) -> list[uuid.UUID]:
    with runtime.resolver_session() as db:
        return list(db.scalars(select(Tenant.id)))


def verify_tenant_list(runtime: DatabaseRuntime) -> None:
    """Refuse to run when the housekeeping could never learn the tenants: the
    parked count would stay null and completion records would never be purged."""
    try:
        _tenant_ids(runtime)
    except Exception as exc:
        raise RelayStartupError(
            f"the tenant role cannot read public.tenants: {type(exc).__name__}"
        ) from None


def count_parked(
    runtime: DatabaseRuntime,
    *,
    excluded: Sequence[str],
    stop: threading.Event,
    excluded_prefixes: Sequence[str] = (),
) -> dict[str, int]:
    """Due, pending events whose type is neither in `excluded` nor under one of
    `excluded_prefixes`, by type, summed over
    tenants. Each tenant is read under RLS; any failure fails the whole count."""
    totals: Counter[str] = Counter()
    for tenant_id in _tenant_ids(runtime):
        if stop.is_set():
            break
        with runtime.tenant_session(tenant_id) as db:
            rows = db.execute(
                select(OutboxEvent.event_type, func.count())
                .where(
                    OutboxEvent.tenant_id == tenant_id,
                    OutboxEvent.status == "pending",
                    OutboxEvent.available_at <= func.now(),
                    OutboxEvent.event_type.not_in(list(excluded)),
                    *(
                        ~OutboxEvent.event_type.startswith(prefix, autoescape=True)
                        for prefix in excluded_prefixes
                    ),
                )
                .group_by(OutboxEvent.event_type)
            ).all()
        for event_type, count in rows:
            totals[event_type] += count
    return dict(totals)


def _purge_batch(
    db: Session, tenant_id: uuid.UUID, scopes: Sequence[str], batch_size: int
) -> int:
    unsettled = (
        select(OutboxEvent.id)
        .where(
            OutboxEvent.id == cast(IdempotencyRecord.key, Uuid()),
            # one given up and not decided may be tried again
            or_(OutboxEvent.status.in_(("pending", "claimed")), open_condition()),
        )
        .exists()
    )
    found = list(
        db.execute(
            select(IdempotencyRecord.id, IdempotencyRecord.created_at)
            .where(
                IdempotencyRecord.tenant_id == tenant_id,
                IdempotencyRecord.scope.in_(list(scopes)),
                IdempotencyRecord.expires_at.is_not(None),
                IdempotencyRecord.expires_at < func.now(),
                ~unsettled,
            )
            .limit(batch_size)
        )
    )
    if found:
        ids = [row.id for row in found]
        db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id.in_(ids)))
        # in the same save: how far records are gone, for "Try again"
        keep_removed_until(db, tenant_id, max(row.created_at for row in found))
    return len(found)


def purge_completions(
    runtime: DatabaseRuntime,
    registry: EventHandlerRegistry,
    *,
    stop: threading.Event,
    batch_size: int = 1000,
) -> int:
    """Remove this relay's expired completion records, keeping any whose event
    can still be delivered. Each batch is its own tenant-scoped transaction, so
    RLS applies; one tenant's failure does not stop the others."""
    scopes = registry.completion_scopes
    if not scopes:
        return 0
    removed = 0
    for tenant_id in _tenant_ids(runtime):
        try:
            while not stop.is_set():
                with runtime.tenant_session(tenant_id) as db:
                    batch = _purge_batch(db, tenant_id, scopes, batch_size)
                removed += batch
                if batch < batch_size:
                    break
        except Exception as exc:
            logger.error(
                "purge failed for tenant %s: %s", tenant_id, type(exc).__name__
            )
    return removed


#: The repeat protection of list actions, single and bulk.
_LIST_KEY_SCOPES = ("list.action", "list.bulk")


def purge_list_keys(
    runtime: DatabaseRuntime, *, stop: threading.Event | None = None
) -> int:
    """Remove expired repeat-protection rows of list actions. Each tenant is its
    own transaction, so RLS applies; one failure does not stop the others.

    The relay calls it. An app that runs no relay calls it once a day from its
    own schedule."""
    removed = 0
    for tenant_id in _tenant_ids(runtime):
        if stop is not None and stop.is_set():
            break
        try:
            with runtime.tenant_session(tenant_id) as db:
                for scope in _LIST_KEY_SCOPES:
                    removed += purge_expired(db, scope=scope)
        except Exception as exc:
            logger.error(
                "purge failed for tenant %s: %s", tenant_id, type(exc).__name__
            )
    return removed


def purge_expired_records(
    runtime: DatabaseRuntime,
    registry: EventHandlerRegistry,
    *,
    stop: threading.Event,
    batch_size: int = 1000,
) -> int:
    """The relay's own housekeeping: what no person is asked to run."""
    return purge_completions(
        runtime, registry, stop=stop, batch_size=batch_size
    ) + purge_list_keys(runtime, stop=stop)


def close_unheard(
    runtime: DatabaseRuntime,
    registry: EventHandlerRegistry,
    *,
    stop: threading.Event,
    batch_size: int = 1000,
) -> int:
    """Close what nothing will ever take: a declared type that no installed module
    (running or switched off), nor the application, nor this relay hears and no
    consumer claims, due for more than the days of ``UNHEARD_WAIT_DAYS`` (one
    unless set). The row is kept and says why; a
    listener that comes later does not get it. Where no listener of the
    installation is known, nothing is closed. One tenant's failure does not stop
    the others."""
    installed = listener_types()
    if not installed:
        return 0
    types = sorted(unheard_event_types(installed | set(registry.event_types)))
    if not types:
        return 0
    closed = 0
    for tenant_id in _tenant_ids(runtime):
        try:
            while not stop.is_set():
                with runtime.tenant_session(tenant_id) as db:
                    waits = timedelta(
                        days=resolve(db, UNHEARD_WAIT_DAYS, tenant_id=None)
                    )
                    found = list(
                        db.scalars(
                            select(OutboxEvent.id)
                            .where(
                                OutboxEvent.tenant_id == tenant_id,
                                OutboxEvent.status == "pending",
                                OutboxEvent.event_type.in_(types),
                                OutboxEvent.available_at < datetime.now(UTC) - waits,
                            )
                            .limit(batch_size)
                        )
                    )
                    if found:
                        db.execute(
                            update(OutboxEvent)
                            .where(
                                OutboxEvent.id.in_(found),
                                OutboxEvent.status == "pending",
                            )
                            .values(status="dead", last_error=NOBODY)
                        )
                closed += len(found)
                if len(found) < batch_size:
                    break
        except Exception as exc:
            logger.error(
                "closing failed for tenant %s: %s", tenant_id, type(exc).__name__
            )
    return closed


def oldest_pending_age(
    runtime: DatabaseRuntime,
    *,
    stop: threading.Event,
    handled: Iterable[str] | None = None,
) -> float:
    """Seconds since the oldest waiting event was written, over all tenants.

    A declared type that ``handled`` doesn't cover and nobody claims is left out:
    no relay sends it. Without ``handled``, the listeners the installation
    declares; where none are known, nothing is left out.

    Since it was written, not since it became due: each retry moves the due time,
    and an event that keeps failing would look young."""
    heard = set(listener_types() if handled is None else handled)
    unheard = unheard_event_types(heard) if heard else frozenset()
    oldest = 0.0
    for tenant_id in _tenant_ids(runtime):
        if stop.is_set():
            break
        with runtime.tenant_session(tenant_id) as db:
            waited = db.scalar(
                select(
                    func.extract("epoch", func.now() - func.min(OutboxEvent.created_at))
                ).where(
                    OutboxEvent.tenant_id == tenant_id,
                    OutboxEvent.status == "pending",
                    OutboxEvent.event_type.not_in(sorted(unheard)),
                    # Due, or waiting out a failure: a retry is put off, and
                    # must not drop out of the figure between attempts.
                    or_(
                        OutboxEvent.available_at <= func.now(),
                        OutboxEvent.last_error.is_not(None),
                    ),
                )
            )
        oldest = max(oldest, float(waited or 0))
    return oldest


def report_backlog(runtime: DatabaseRuntime, *, handled: Sequence[str]) -> None:
    """For a relay that runs inside a job worker: the due events no `handled` type
    covers, and how long the oldest has waited. Schedule it beside the relay: each
    run writes both, zero included. It measures, so it never raises."""
    stop = threading.Event()
    try:
        events.oldest_pending(oldest_pending_age(runtime, stop=stop, handled=handled))
        vocabulary = active_outbox_event_types()
        events.parked(
            count_parked(
                runtime,
                # As the relay process does: what another consumer claims is not
                # parked here.
                excluded=tuple({*handled, *vocabulary.claimed_event_types()}),
                excluded_prefixes=tuple(sorted(vocabulary.claimed_prefixes())),
                stop=stop,
            ),
            vocabulary.event_types(),
        )
    except Exception as error:
        failed(error)


def _housekeep(
    *,
    status: _Status,
    stop: threading.Event,
    config: RelaySettings,
    count: Callable[[], dict[str, int]] | None,
    purge: Callable[[], int] | None,
    age: Callable[[], float] | None = None,
    seal: Callable[[], int] | None = None,
    close: Callable[[], int] | None = None,
) -> None:
    next_count = 0.0
    next_close = 0.0
    next_purge = 0.0
    next_seal = 0.0
    while not stop.is_set():
        if count is not None and time.monotonic() >= next_count:
            next_count = time.monotonic() + config.parked_interval_seconds
            try:
                parked = count()
                status.parked = (parked, None)
                events.parked(parked, active_outbox_event_types().event_types())
                if age is not None and events.relay_metrics_installed():
                    events.oldest_pending(age())
                if parked:
                    logger.warning(
                        "parked events with no handler here: %s",
                        ", ".join(f"{k}={v}" for k, v in sorted(parked.items())),
                    )
            except Exception as exc:
                status.parked = (None, type(exc).__name__)
                logger.error("parked count failed: %s", type(exc).__name__)
        if purge is not None and time.monotonic() >= next_purge:
            next_purge = time.monotonic() + config.purge_interval_seconds
            try:
                removed = purge()
                if removed:
                    logger.info("purged %d expired completion records", removed)
            except Exception as exc:
                logger.error("purge failed: %s", type(exc).__name__)
        if close is not None and time.monotonic() >= next_close:
            next_close = time.monotonic() + config.purge_interval_seconds
            try:
                closed = close()
                if closed:
                    logger.info("closed %d events nobody listens to", closed)
            except Exception as exc:
                logger.error("closing failed: %s", type(exc).__name__)
        if seal is not None and time.monotonic() >= next_seal:
            next_seal = time.monotonic() + config.purge_interval_seconds
            try:
                seal()
            except Exception as exc:
                logger.error("sealing the history failed: %s", type(exc).__name__)
        stop.wait(config.poll_interval_seconds)


def run_relay(
    *,
    dispatcher_session_factory: SessionFactory,
    tenant_session_factory: SessionFactory,
    registry: EventHandlerRegistry,
    transport: DeliveryTransport,
    worker_id: str,
    stop: threading.Event,
    config: RelaySettings,
    count: Callable[[], dict[str, int]] | None = None,
    purge: Callable[[], int] | None = None,
    age: Callable[[], float] | None = None,
    seal: Callable[[], int] | None = None,
    held: Mapping[str, Set[str]] | None = None,
    close: Callable[[], int] | None = None,
) -> None:
    """Deliver until `stop` is set; a ``held`` type goes only to the handlers it
    does not name, and stays waiting. A failed
    pass is logged and tried again; it does not end the process, and it leaves
    the status file to go stale."""
    policy = policy_from(config)
    held = held or {}
    # A held type is claimed only where some handler may have it.
    may_run = getattr(transport, "may_run", None)
    partly = {
        t: frozenset(waiting)
        for t, waiting in held.items()
        if may_run is not None and may_run(t, waiting)
    }
    handled = tuple(t for t in registry.event_types if t not in held or t in partly)
    status = _Status(Path(config.status_path), worker_id)
    observed = _ObservedTransport(transport, status)
    housekeeping = threading.Thread(
        target=_housekeep,
        kwargs={
            "status": status,
            "stop": stop,
            "config": config,
            "count": count,
            "purge": purge,
            "age": age,
            "seal": seal,
            "close": close,
        },
        name="relay-housekeeping",
        daemon=True,
    )
    housekeeping.start()
    logger.info("relay %s starting for %d event types", worker_id, len(handled))
    while not stop.is_set():
        claimed = 0
        try:
            with events.relay_pass():
                # A claim charges the event. Do not claim what cannot be handled.
                with tenant_session_factory() as tenant_db:
                    tenant_db.execute(text("SELECT 1"))
                with dispatcher_session_factory() as dispatcher_db:
                    # Everything held: there is nothing a claim may name.
                    claimed = (
                        run_once_by_type(
                            dispatcher_db=dispatcher_db,
                            tenant_session_factory=tenant_session_factory,
                            transport=observed,
                            worker_id=worker_id,
                            event_types=handled,
                            policy=policy,
                            held=partly,
                        )
                        if handled or not held
                        else 0
                    )
                status.loop_at = time.time()
                status.write()
        except Exception as exc:
            logger.error("relay pass failed: %s", type(exc).__name__)
            claimed = 0
        if claimed == 0:
            stop.wait(config.poll_interval_seconds)
    housekeeping.join(timeout=5)
    logger.info("relay %s stopped", worker_id)


def main(argv: Sequence[str] | None = None) -> int:
    setup_monitoring(None, component="relay", default_service_name="relay")
    clear_stale_files()
    parser = argparse.ArgumentParser(
        prog="python -m dotmac_kernel.messaging.relay_process"
    )
    parser.add_argument("--assembly", help="package.module:attr")
    parser.add_argument(
        "--probe", action="store_true", help="exit 0 if the relay loop is passing"
    )
    args = parser.parse_args(argv)
    try:
        config = load_settings(RelaySettings)
    except SettingsError as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    if args.probe:
        path = Path(config.status_path)
        fresh = status_is_fresh(
            path, max_age_seconds=config.lease_seconds + 60, now=time.time()
        )
        error = (read_status(path) or {}).get("parked_error")
        if fresh and error:
            print(f"degraded: parked count failed: {error}", file=sys.stderr)
        return 0 if fresh else 1
    if not args.assembly:
        parser.error("--assembly is required")
    # A file left by an earlier run must not answer the probe for this one.
    # An unusable path is refused by name below.
    with contextlib.suppress(OSError):
        Path(config.status_path).unlink(missing_ok=True)

    from dotmac_kernel.app_factory import create_app
    from dotmac_kernel.app_keys import AppKeyError, start_check
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.module_choice import for_worker, held_events, watch

    runtimes: list[DatabaseRuntime] = []
    try:
        try:
            check_environment(config, settings)
            spec = load_assembly(args.assembly)
            if isinstance(spec, ProductAssemblySpec):
                # A switched-off module's handlers do not run.
                spec = for_worker(spec)
            if not isinstance(spec, ProductAssemblySpec):
                raise RelayStartupError("the assembly must be a ProductAssemblySpec")
            app = create_app(spec)
            disabled = {e.code for e in app.state.module_inventory if not e.enabled}
            registry = handlers_of(
                spec, app.state.module_registry.event_handlers(disabled)
            )
            refuse_claimed_handler_types(registry)
            undeclared = undeclared_handler_types(registry)
            if undeclared and settings.outbox_strict_event_types:
                raise RelayStartupError(
                    "handlers for undeclared event types: " + ", ".join(undeclared)
                )
            if undeclared:
                logger.warning(
                    "handlers for event types no manifest declares: %s",
                    ", ".join(undeclared),
                )
            for name, size in (
                ("RELAY_DISPATCHER_DATABASE_URL", 1),
                ("DATABASE_URL", 3),
            ):
                runtimes.append(open_runtime(name, size))
            dispatcher, tenant = runtimes
            # The relay makes no outside call, so it takes no private key: the
            # "web" files. The worker that opens passwords checks as "worker".
            with tenant.session_factory() as key_db:
                start_check("web", key_db)
            verify_database_roles(
                dispatcher_factory=dispatcher.session_factory,
                tenant_factory=tenant.session_factory,
            )
            verify_tenant_list(tenant)
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, RelayStartupError | AppKeyError)
                else type(exc).__name__
            )
            print(f"refusing to start: {reason}", file=sys.stderr)
            return EXIT_REFUSED

        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        watch(stop.set)
        vocabulary = active_outbox_event_types()
        excluded = tuple(
            sorted({*registry.event_types, *vocabulary.claimed_event_types()})
        )
        excluded_prefixes = tuple(sorted(vocabulary.claimed_prefixes()))
        run_relay(
            dispatcher_session_factory=dispatcher.session_factory,
            tenant_session_factory=tenant.session_factory,
            registry=registry,
            transport=HandlerTransport(
                registry,
                completion_retention=completion_retention(config),
            ),
            worker_id=f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}",
            stop=stop,
            config=config,
            held=held_events(app.state.module_registry.startup_order()),
            count=lambda: count_parked(
                tenant,
                excluded=excluded,
                excluded_prefixes=excluded_prefixes,
                stop=stop,
            ),
            age=lambda: oldest_pending_age(
                tenant, stop=stop, handled=registry.event_types
            ),
            seal=lambda: seal_every_company(tenant, stop=stop),
            close=lambda: close_unheard(
                tenant, registry, stop=stop, batch_size=config.purge_batch_size
            ),
            purge=lambda: purge_expired_records(
                tenant, registry, stop=stop, batch_size=config.purge_batch_size
            ),
        )
    finally:
        for runtime in runtimes:
            runtime.engine.dispose()
            runtime.platform_engine.dispose()
    return 0


__all__ = [
    "EXIT_REFUSED",
    "RelayStartupError",
    "check_environment",
    "check_settings",
    "close_unheard",
    "count_parked",
    "handlers_of",
    "load_assembly",
    "main",
    "policy_from",
    "purge_completions",
    "purge_list_keys",
    "report_backlog",
    "read_status",
    "refuse_claimed_handler_types",
    "run_relay",
    "open_runtime",
    "status_is_fresh",
    "undeclared_handler_types",
    "verify_database_roles",
    "verify_tenant_list",
    "write_status",
]


if __name__ == "__main__":
    raise SystemExit(main())
