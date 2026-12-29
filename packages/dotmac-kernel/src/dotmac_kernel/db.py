"""The reference assembly's database runtime — ONE instance of
`dotmac_kernel.session_runtime.DatabaseRuntime`, built from the kernel's own
`Settings` at import.

This module's public names are unchanged and mean exactly what they meant
before. What changed is where the behaviour lives: the boundary, the RLS
priming and the pooled-connection discipline moved to `session_runtime`, where
a product can INSTANTIATE them with its own configuration, credentials and
tenant identity. This module is the reference assembly exercising that seam
first — if the starter cannot be expressed as one instance of the runtime, no
adopting product can be either.

**Two forms, decided once at import (kernel a113).** With no strict binding
sealed this module is exactly what it always was and what the rest of this
docstring describes. If a strict `bind_database_runtime(required=True)` already
claimed the process, importing it builds no engine, claims nothing, and serves
ONLY `conflict_savepoint` (the same object as
`dotmac_kernel.transactions.conflict_savepoint`); every other public name
raises the strict-binding refusal when asked for, by attribute, `from` import
or star import. That weakens one thing, with two consequences: a bare
`import dotmac_kernel.db` in a strict app no longer raises, so a mistaken use
such as `kdb.engine` inside a function is found when it first runs, not when
the file is imported; and `"dotmac_kernel.db" in sys.modules` no longer proves
that no engine exists (check that `engine`/`runtime` are refused). A strict app
still can never build or obtain the kernel's engines. See ADR-0066.

**Still eager, deliberately.** The engines are built at module scope, so
importing this module (with no strict binding) requires a
parseable `DATABASE_URL`. That is the contract
two architecture guards assert on purpose
(`test_kernel_imports_without_a_database.py`,
`test_packages_import_without_a_database.py`): a module reachable from the
package root must not drag engine construction into a bare
`import dotmac_kernel`, and the way that stays detectable is for entering the
OWNER to keep costing a DSN. Laziness here would make both guards pass for the
wrong reason.

## Which boundary to reach for

`get_db` sets the `app.current_tenant` Postgres setting per request so RLS
policies can scope rows to the resolved tenant. `SET LOCAL` is
transaction-scoped — the next request from the connection pool starts with no
setting and must set its own.

Code that runs OUTSIDE a request needs the same scope and has no
`request.state` to take it from. `tenant_session` is that boundary, the
tenant-scoped sibling of `platform_session`. Reaching for `SessionLocal`
directly instead is the one mistake this module cannot catch for you: RLS fails
**closed**, so an unscoped session returns zero rows rather than raising, and
the caller cannot tell an empty tenant from an invisible one. A
`dotmac_academy_app` audit command did exactly this and reported a clean estate
against a database holding 333 banks.

`readonly_session`/`serializable_session` are the same non-request shape as
`tenant_session`/`platform_session`, but each runs its one transaction under a
typed PostgreSQL isolation mode instead of the pool's default — see
`dotmac_kernel.session_runtime.DatabaseRuntime._isolated_session` for the
ordering guarantee (execution options land before the transaction's BEGIN and
before any `after_begin` GUC hook) and for how to compose either with
`tenant_scope` when the caller also needs tenant context.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from dotmac_kernel._transactions import conflict_savepoint
from dotmac_kernel.session_runtime import (
    _claim_reference_runtime_import,
    _refuse_reference_runtime,
)

__all__ = [
    "conflict_savepoint",
    "engine",
    "get_db",
    "get_platform_db",
    "platform_engine",
    "platform_session",
    "readonly_session",
    "resolver_session",
    "runtime",
    "serializable_session",
    "set_tenant",
    "tenant_scope",
    "tenant_session",
    "tenant_session_by_slug",
]

#: Every name the reference form defines that the strict form must NOT serve:
#: the public names except `conflict_savepoint`, plus the two session factories
#: the reference form also binds. `tests/architecture/
#: test_kernel_db_strict_savepoint.py` pins this set against the names the
#: reference branch below really assigns, so a name added there cannot be
#: silently served (or silently missing) in the strict form.
_REFERENCE_ONLY_NAMES = frozenset(
    (set(__all__) - {"conflict_savepoint"}) | {"SessionLocal", "PlatformSessionLocal"}
)

#: The names the reference branch IMPORTS (not refused: they raise
#: `AttributeError` like any unknown name), listed so a reload in the strict
#: form removes them too. `settings` holds the database address.
_REFERENCE_IMPORTED_NAMES = frozenset(
    (
        "Generator",
        "HTTPConnection",
        "Request",
        "Session",
        "settings",
        "DatabaseRuntime",
        "serve_platform_request_session",
        "serve_request_session",
    )
)

# The reference-runtime half of `session_runtime`'s atomic claim
# (`bind_database_runtime` is the other half). A boolean read-then-act here
# would leave a TOCTOU window against a strict bind racing to seal at the
# same moment — see that module's comment for the exact interleaving that
# defeats two independent checks. This call and a strict
# `bind_database_runtime` contend for the SAME lock, so whichever runs first
# atomically wins and the other refuses; there is no gap between deciding
# and recording. Decided BEFORE anything below touches `create_engine`
# (inside `DatabaseRuntime.from_urls`) — a refusal that raised only after
# already opening a connection pool would have already done the thing a
# strict binding exists to rule out.
#
# True: no strict binding was sealed, the slot is now claimed, and the
# reference form below runs exactly as it always did. False: a strict binding
# won, nothing is claimed, the `else` branch runs, and this module can never
# hand out an engine (the decision is made once and is not revisited; strict
# binding is monotonic, and a strict bind after a True claim still refuses).
if _claim_reference_runtime_import():
    from collections.abc import Generator

    from fastapi import Request
    from fastapi.requests import HTTPConnection
    from sqlalchemy.orm import Session

    from dotmac_kernel.config import settings
    from dotmac_kernel.request_sessions import (
        serve_platform_request_session,
        serve_request_session,
    )
    from dotmac_kernel.session_runtime import DatabaseRuntime

    #: The reference assembly's instance. Public so a consumer that already
    #: depends on this module's configuration can pass the runtime where one is
    #: wanted, rather than re-deriving engines from the same environment a
    #: second time.
    #:
    #: `legacy_tenant_settings` is empty here and must stay empty: the starter
    #: has no pre-lineage tables, so it has nothing to be compatible WITH. The
    #: field exists for products mid-migration (see the runtime's module
    #: docstring).
    runtime = DatabaseRuntime.from_urls(
        database_url=settings.database_url,
        platform_database_url=settings.platform_database_url or settings.database_url,
    )

    # Bound once, so each name is a single stable object for the life of the
    # process. FastAPI keys `dependency_overrides` on dependency identity, and
    # three unit tests monkeypatch these very attributes, so re-deriving them
    # per access would quietly break both.
    engine = runtime.engine
    platform_engine = runtime.platform_engine
    SessionLocal = runtime.session_factory
    PlatformSessionLocal = runtime.platform_session_factory

    set_tenant = runtime.set_tenant
    tenant_scope = runtime.tenant_scope
    platform_session = runtime.platform_session
    tenant_session = runtime.tenant_session
    tenant_session_by_slug = runtime.tenant_session_by_slug
    resolver_session = runtime.resolver_session
    readonly_session = runtime.readonly_session
    serializable_session = runtime.serializable_session

    def get_db(request: Request) -> Generator[Session, None, None]:
        """Per-request DB session with tenant context applied for RLS.

        The web adapter over `runtime.request_session`, and the reason the
        runtime itself takes a tenant id rather than a request: reading
        tenancy off request state — and carrying the `Request` annotation
        FastAPI needs in order to inject one — is a framework concern, while
        the transaction boundary is not. A product with its own request
        pipeline writes its own four lines here and inherits everything below
        them.

        If `request.state.tenant` is None (platform-level routes) no tenant
        context is set, and RLS fails closed (zero rows) on any tenant-scoped
        table. Platform code uses `get_platform_db`, which has explicit grants
        rather than the migration/admin role.
        """
        tenant = getattr(request.state, "tenant", None)
        yield from serve_request_session(
            request, runtime, None if tenant is None else tenant.id
        )

    def get_platform_db(
        connection: HTTPConnection = None,  # type: ignore[assignment]
    ) -> Generator[Session, None, None]:
        """Online platform API DB session.

        Uses `PLATFORM_DATABASE_URL` (the `platform_api` role) when set, else
        `DATABASE_URL` for local development. That role must not have
        BYPASSRLS; migrations and offline maintenance use
        `MIGRATION_DATABASE_URL` separately.
        """
        yield from serve_platform_request_session(connection, runtime)

else:
    # STRICT FORM. A strict binding owns this process's database; this module
    # builds no engine, claims nothing and imports no configuration. Fail
    # closed on a reload: `importlib.reload` re-runs this file in the OLD
    # module namespace, so everything an earlier (reference) execution bound
    # there -- the refused names AND the names it imported, `settings` and
    # `DatabaseRuntime` included -- is removed rather than left reachable.
    for _stale in _REFERENCE_ONLY_NAMES | _REFERENCE_IMPORTED_NAMES:
        globals().pop(_stale, None)
    del _stale

    # Hidden from type checkers: a module-level `__getattr__` would make mypy
    # accept ANY name from this module (a typo would type-check as `object`).
    if not TYPE_CHECKING:

        def __getattr__(name: str) -> object:
            """Refuse every reference-runtime name; serve nothing else.

            Only called for names NOT in the module namespace, so
            `conflict_savepoint` (bound above) never reaches it. Dunder names
            raise `AttributeError` -- the import system and `inspect`/`copy`
            probe them (Python itself asks for `__path__`) and expect that.
            Names this module never defined in either form also raise
            `AttributeError`, so `hasattr` on an unrelated name keeps its
            meaning. The message carries only the requested name, never a DSN.
            """
            if name in _REFERENCE_ONLY_NAMES:
                _refuse_reference_runtime(name)
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
