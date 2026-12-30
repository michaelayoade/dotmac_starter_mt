"""Tenant-aware rate limiting middleware (store contract + bounded memory).

Control-plane security Task 5 hardened two unbounded growth vectors:

1. **Unbounded key cardinality** — the key used the RAW request path, so a
   scanner walking random URLs minted a new bucket per URL. The key now
   uses the MATCHED ROUTE TEMPLATE (`/parties/{party_id}`, resolved against
   `app.routes` the same way Starlette routing does) when one matches, and
   an unmatched path collapses into one of a fixed number of hash buckets.
2. **Unbounded memory** — `MemoryStore` is LRU-capped (`rate_limit_max_keys`
   knob, default 10_000): the oldest-touched key is evicted at the cap, so
   worst-case memory is bounded regardless of client behavior.

The store is a CONTRACT (`RateLimitStore` protocol), not a Redis ship
(contracts-not-implementations): a multi-process deployment swaps
`MemoryStore` for a Redis-backed implementation with the same `hit()`
shape and the same key model — the `RATE_LIMIT_REDIS_URL` settings knob is
reserved for that swap; no redis dependency ships with the starter. See
docs/SECURITY.md.

**Anonymous routes get a second, stricter limit** (`AnonymousRateLimitPolicy`).
The product declares which route templates accept anonymous callers; each is
counted per `(tenant, client address, route)` against its own, lower budget, in
addition to the global one. Two properties are the point:

* *The client address is the trusted one.* It is read from the request-evidence
  context, which believes `X-Forwarded-For` only from a peer inside the declared
  trusted-proxy set (`TrustedProxyPolicy`). Without evidence the transport peer
  is used. A forwarded header from an untrusted peer can therefore neither evade
  the limit by rotating nor frame another address.
* *The store is shared, and production insists on it.* `PostgresRateLimitStore`
  counts in the kernel `rate_limit_buckets` table (migration 0031), so N workers
  enforce one limit. Production REFUSES a store that does not declare itself
  shared (the `MemoryStore`), at construction, with a message naming the fix.
  The store failing closes the route (503), it never silently stops limiting.

Four properties keep the limiter from becoming the outage it is meant to stop:

* *Its own pool.* The shared store counts through `DedicatedLimiterSessions`, a
  small engine of its own with a short pool-acquire timeout and a per-statement
  timeout, so an attack on a declared route can exhaust only the limiter's
  connections -- never the platform pool that serves the control plane.
* *Blocked keys cost nothing.* A key refused for the rest of its window is
  remembered in-process (`_BlockedKeys`, bounded) and refused without touching
  the database again.
* *Cheap check first.* The global in-memory limiter runs BEFORE the anonymous
  check, so a flood is shed by the cheap limiter before it reaches Postgres.
* *The stored key is keyed.* Only an HMAC-SHA256 of the key, under a deployment
  secret, is stored (`ANONYMOUS_RATE_LIMIT_KEY_SECRET`), so a leaked table cannot
  be tested offline against a list of client addresses.

Every declared rule is checked against the application's route table at startup
(`anonymous_rate_limit_route_errors`), because a template that matches no route
silently disables its limit.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar, Protocol

from fastapi.responses import JSONResponse
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql, sqlite
from starlette.requests import Request
from starlette.routing import Match
from starlette.types import ASGIApp, Receive, Scope, Send

from dotmac_kernel.config import ANONYMOUS_RATE_LIMIT_STORES, Settings, settings
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.errors import envelope
from dotmac_kernel.middleware.tenant import is_static_path
from dotmac_kernel.models_platform import RateLimitBucket
from dotmac_kernel.request_evidence import UNSET_EVIDENCE, current_evidence
from dotmac_kernel.security import decode_access_token
from dotmac_kernel.signed_in import person_source

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from sqlalchemy.sql.dml import ReturningInsert

    from dotmac_kernel.session_runtime import DatabaseRuntime

logger = logging.getLogger(__name__)

# Unmatched paths (no route template) collapse into this many hash buckets —
# scanners can't mint per-URL keys, real 404 traffic still gets limited.
_UNMATCHED_BUCKETS = 64
# The audience of a platform-operator token (`platform_auth.PLATFORM_AUDIENCE`;
# restated here because the limiter must not import the platform surface).
_PLATFORM_AUDIENCE = "platform"


class RateLimitStore(Protocol):
    """The swap seam for a shared (e.g. Redis) backend."""

    def hit(
        self, key: str, now: float, *, window_seconds: int, limit: int
    ) -> tuple[int, int]:
        """Record one hit for `key` at `now`. Returns `(count, retry_after)`:
        `count` is the hits inside the current window INCLUDING this one when
        admitted; a `count` > `limit` means the hit was rejected (not
        recorded) and `retry_after` is the whole-seconds wait suggestion."""
        ...


class MemoryStore:
    """Process-local sliding-window store, LRU-bounded at `max_keys`.

    `shared = False`: the count is per worker process. Fine for the global
    limiter's blunt abuse bound and for development; refused in production for
    the anonymous-route limiter, whose budget must hold per client.
    """

    shared: ClassVar[bool] = False

    def __init__(self, *, max_keys: int = 10_000) -> None:
        self.max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def hit(
        self, key: str, now: float, *, window_seconds: int, limit: int
    ) -> tuple[int, int]:
        hits = self._hits.get(key)
        if hits is None:
            hits = deque()
            self._hits[key] = hits
        else:
            self._hits.move_to_end(key)
        while hits and hits[0] <= now - window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = max(1, int(window_seconds - (now - hits[0])))
            return len(hits) + 1, retry_after
        hits.append(now)
        self._evict()
        return len(hits), 0

    def forget(self, key: str) -> None:
        self._hits.pop(key, None)

    def _evict(self) -> None:
        while len(self._hits) > self.max_keys:
            self._hits.popitem(last=False)


class WindowCounterStore:
    """Process-local fixed-window counter: two numbers per key, whatever the limit.

    `MemoryStore` remembers the time of every hit, so its memory grows with the
    limit (about 95 KB per key at 3000); this one is for the larger budgets. Like
    the shared store, up to twice the budget fits across a window edge. The count
    is per worker process.
    """

    shared: ClassVar[bool] = False

    def __init__(self, *, max_keys: int = 10_000) -> None:
        self.max_keys = max_keys
        self._windows: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def hit(
        self, key: str, now: float, *, window_seconds: int, limit: int
    ) -> tuple[int, int]:
        start, count = self._windows.get(key, (now, 0))
        if now - start >= window_seconds:
            start, count = now, 0
        count = min(count + 1, limit + 1)
        self._windows[key] = (start, count)
        self._windows.move_to_end(key)
        while len(self._windows) > self.max_keys:
            self._windows.popitem(last=False)
        if count > limit:
            return count, max(1, int(window_seconds - (now - start)))
        return count, 0

    def forget(self, key: str) -> None:
        self._windows.pop(key, None)


class AnonymousRateLimitStoreError(RuntimeError):
    """The anonymous-route limiter was given a store production cannot trust."""


_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}
)


@dataclass(frozen=True, slots=True)
class AnonymousRouteRule:
    """One declared anonymous route: a route TEMPLATE, optionally one method."""

    template: str
    method: str | None = None

    def __post_init__(self) -> None:
        if not self.template.startswith("/"):
            raise ValueError(
                f"anonymous rate-limit route {self.template!r} must be a route "
                "template starting with '/'"
            )
        if self.method is not None and self.method not in _HTTP_METHODS:
            raise ValueError(
                f"anonymous rate-limit route {self.template!r} names an unknown "
                f"HTTP method {self.method!r}"
            )

    @property
    def label(self) -> str:
        return f"{self.method or '*'} {self.template}"

    def matches(self, method: str, template: str) -> bool:
        return template == self.template and self.method in (None, method.upper())


@dataclass(frozen=True, slots=True)
class AnonymousRateLimitPolicy:
    """Which routes are anonymous, and how many hits each client gets on each.

    Policy VALUES come from `Settings` (`anonymous_rate_limit_*`); nothing here
    is a default a product can inherit silently, and an empty rule set is not a
    policy -- build none instead.
    """

    rules: tuple[AnonymousRouteRule, ...]
    requests: int
    window_seconds: int

    def __post_init__(self) -> None:
        if not self.rules:
            raise ValueError("an anonymous rate-limit policy needs at least one route")
        if self.requests < 1 or self.window_seconds < 1:
            raise ValueError(
                "anonymous rate-limit requests and window_seconds must be positive"
            )

    @classmethod
    def from_declaration(
        cls, routes: str, *, requests: int, window_seconds: int
    ) -> AnonymousRateLimitPolicy | None:
        """Parse `"POST /auth/login, /forms/{token}"`; `None` when nothing declared."""
        rules: list[AnonymousRouteRule] = []
        for entry in (part.strip() for part in routes.split(",")):
            if not entry:
                continue
            tokens = entry.split()
            if len(tokens) == 1:
                rules.append(AnonymousRouteRule(template=tokens[0]))
            elif len(tokens) == 2:
                rules.append(
                    AnonymousRouteRule(template=tokens[1], method=tokens[0].upper())
                )
            else:
                raise ValueError(
                    f"anonymous rate-limit route {entry!r} must be "
                    "'<template>' or '<METHOD> <template>'"
                )
        if not rules:
            return None
        return cls(rules=tuple(rules), requests=requests, window_seconds=window_seconds)

    def rule_for(self, method: str, template: str) -> AnonymousRouteRule | None:
        for rule in self.rules:
            if rule.matches(method, template):
                return rule
        return None


SessionProvider = Callable[[], "AbstractContextManager[Session]"]


def _postgresql_upsert(
    key_hash: str, window_start: datetime, expires_at: datetime
) -> ReturningInsert[tuple[int]]:
    return (
        postgresql.insert(RateLimitBucket)
        .values(
            key_hash=key_hash,
            window_start=window_start,
            hit_count=1,
            expires_at=expires_at,
        )
        .on_conflict_do_update(
            index_elements=["key_hash", "window_start"],
            set_={"hit_count": RateLimitBucket.hit_count + 1},
        )
        .returning(RateLimitBucket.hit_count)
    )


def _sqlite_upsert(
    key_hash: str, window_start: datetime, expires_at: datetime
) -> ReturningInsert[tuple[int]]:
    return (
        sqlite.insert(RateLimitBucket)
        .values(
            key_hash=key_hash,
            window_start=window_start,
            hit_count=1,
            expires_at=expires_at,
        )
        .on_conflict_do_update(
            index_elements=["key_hash", "window_start"],
            set_={"hit_count": RateLimitBucket.hit_count + 1},
        )
        .returning(RateLimitBucket.hit_count)
    )


class AnonymousRateLimitConfigurationError(RuntimeError):
    """The anonymous-route limiter is declared but cannot be made effective."""


#: Pool-acquire and statement bounds for the limiter's own engine. Short on
#: purpose: a request that cannot be counted within a fraction of a second is
#: refused (503), which is cheaper than queueing behind a saturated database.
LIMITER_POOL_SIZE = 4
LIMITER_POOL_TIMEOUT_SECONDS = 0.5
LIMITER_STATEMENT_TIMEOUT_MS = 500


class DedicatedLimiterSessions:
    """Sessions on the limiter's OWN small, bounded pool, never the platform pool.

    A thin provider over `DatabaseRuntime.bounded_platform_session` (the one
    session authority): a dedicated pool with no overflow, a short pool-acquire
    timeout and, on PostgreSQL, a per-transaction statement timeout. A timeout
    surfaces as an exception, which the middleware turns into a 503. The
    platform runtime's own engine is untouched, so a flood that saturates this
    pool leaves the control plane its connections. The runtime is resolved on
    each use, so importing this module never needs a database.
    """

    def __init__(
        self,
        *,
        pool_size: int = LIMITER_POOL_SIZE,
        pool_timeout: float = LIMITER_POOL_TIMEOUT_SECONDS,
        statement_timeout_ms: int = LIMITER_STATEMENT_TIMEOUT_MS,
        runtime_resolver: Callable[[], DatabaseRuntime] | None = None,
    ) -> None:
        if pool_size < 1 or pool_timeout <= 0 or statement_timeout_ms < 1:
            raise ValueError("limiter pool and timeout bounds must be positive")
        self._pool_size = pool_size
        self._pool_timeout = pool_timeout
        self._statement_timeout_ms = statement_timeout_ms
        self._runtime_resolver = runtime_resolver

    def __call__(self) -> AbstractContextManager[Session]:
        resolver = self._runtime_resolver
        if resolver is None:
            from dotmac_kernel.session_runtime import resolve_database_runtime

            resolver = resolve_database_runtime
        return resolver().bounded_platform_session(
            pool_size=self._pool_size,
            pool_timeout=self._pool_timeout,
            statement_timeout_ms=self._statement_timeout_ms,
        )


class PostgresRateLimitStore:
    """Shared fixed-window store in the kernel `rate_limit_buckets` table.

    One atomic `INSERT .. ON CONFLICT DO UPDATE .. RETURNING` per hit, so
    concurrent workers cannot lose an increment. Fixed windows allow up to twice
    the budget across a boundary; that is the price of one statement and no
    locks, and the budget here is a brute-force bound, not a billing meter. A
    rejected hit is still counted, so a client that keeps hammering stays
    rejected for the rest of its window (the window does not slide).

    Only an HMAC-SHA256 of the key, under `key_secret`, is stored (a leaked table
    cannot be tested offline against a list of addresses; rotating the secret
    resets every open window, which is acceptable for a brute-force bound).
    Sessions come from the limiter's own engine (`DedicatedLimiterSessions`) by
    default. Expired rows are pruned
    opportunistically every `prune_every` hits per process. Any database error
    propagates: the middleware turns it into a refusal rather than an unlimited
    route. Written for PostgreSQL; SQLite is accepted so unit tests can run the
    identical statement.
    """

    shared: ClassVar[bool] = True

    def __init__(
        self,
        *,
        key_secret: str | bytes,
        session_provider: SessionProvider | None = None,
        clock: Callable[[], float] = time.time,
        prune_every: int = 256,
    ) -> None:
        if prune_every < 1:
            raise ValueError("prune_every must be positive")
        secret = key_secret.encode() if isinstance(key_secret, str) else key_secret
        if not secret:
            raise ValueError("the rate-limit key secret must not be empty")
        self._key_secret = secret
        self._session_provider = session_provider or DedicatedLimiterSessions()
        self._clock = clock
        self._prune_every = prune_every
        self._calls = 0

    def hit(
        self, key: str, now: float, *, window_seconds: int, limit: int
    ) -> tuple[int, int]:
        # `now` is the caller's monotonic clock, meaningless to another process.
        # A shared window needs wall time, which every worker agrees on to NTP.
        wall = self._clock()
        start = int(wall // window_seconds) * window_seconds
        window_start = datetime.fromtimestamp(start, UTC)
        expires_at = window_start + timedelta(seconds=2 * window_seconds)
        key_hash = hmac.new(self._key_secret, key.encode(), hashlib.sha256).hexdigest()
        with self._session_provider() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "postgresql":
                statement = _postgresql_upsert(key_hash, window_start, expires_at)
            elif dialect == "sqlite":
                statement = _sqlite_upsert(key_hash, window_start, expires_at)
            else:
                raise RuntimeError(
                    f"PostgresRateLimitStore does not support dialect {dialect!r}"
                )
            count = int(db.execute(statement).scalar_one())
            self._calls += 1
            if self._calls % self._prune_every == 0:
                db.execute(
                    delete(RateLimitBucket).where(
                        RateLimitBucket.expires_at < datetime.fromtimestamp(wall, UTC)
                    )
                )
        if count <= limit:
            return count, 0
        return count, max(1, int(start + window_seconds - wall))

    def forget(self, key: str) -> None:
        key_hash = hmac.new(self._key_secret, key.encode(), hashlib.sha256).hexdigest()
        with self._session_provider() as db:
            db.execute(
                delete(RateLimitBucket).where(RateLimitBucket.key_hash == key_hash)
            )


def build_anonymous_rate_limit(
    s: Settings,
) -> tuple[AnonymousRateLimitPolicy, RateLimitStore] | None:
    """Policy and store from `Settings`, or `None` when no route is declared.

    Refuses -- raising `AnonymousRateLimitStoreError` -- an in-memory store in
    production, and any malformed value, at the moment the application is built
    rather than on the first anonymous request.
    """
    from dotmac_kernel.config import anonymous_rate_limit_errors

    errors = anonymous_rate_limit_errors(s)
    if errors:
        raise AnonymousRateLimitStoreError(
            "Anonymous rate-limit configuration error: " + "; ".join(errors)
        )
    policy = AnonymousRateLimitPolicy.from_declaration(
        s.anonymous_rate_limit_routes,
        requests=s.anonymous_rate_limit_requests,
        window_seconds=s.anonymous_rate_limit_window_seconds,
    )
    if policy is None:
        return None
    kind = s.anonymous_rate_limit_store.strip().lower()
    if kind not in ANONYMOUS_RATE_LIMIT_STORES:
        raise AnonymousRateLimitStoreError(
            f"unknown anonymous rate-limit store {kind!r}"
        )
    store: RateLimitStore = (
        PostgresRateLimitStore(key_secret=s.anonymous_rate_limit_key_secret)
        if kind == "postgres"
        else MemoryStore(max_keys=s.rate_limit_max_keys)
    )
    return policy, store


class _BlockedKeys:
    """In-process "blocked until" memory for keys the store already refused.

    A key over its budget stays over it until the window ends, so asking the
    database again cannot change the answer. Bounded (LRU at `max_keys`) so a
    flood of distinct keys cannot grow it; eviction only costs a database hit.
    """

    def __init__(self, *, max_keys: int) -> None:
        self._max_keys = max(1, max_keys)
        self._until: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def remaining(self, key: str, now: float) -> int:
        """Whole seconds still blocked (>= 1), or 0 when not blocked."""
        with self._lock:
            until = self._until.get(key)
            if until is None:
                return 0
            if until <= now:
                del self._until[key]
                return 0
            self._until.move_to_end(key)
            return max(1, int(until - now + 0.999))

    def block(self, key: str, now: float, seconds: int) -> None:
        with self._lock:
            self._until[key] = now + seconds
            self._until.move_to_end(key)
            while len(self._until) > self._max_keys:
                self._until.popitem(last=False)


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        requests: int = 120,
        window_seconds: int = 60,
        store: RateLimitStore | None = None,
        max_keys: int = 10_000,
        anonymous_policy: AnonymousRateLimitPolicy | None = None,
        anonymous_store: RateLimitStore | None = None,
        production: bool = False,
        exempt_paths: frozenset[str] = frozenset(),
        static_requests: int = 3000,
        person_requests: int = 300,
        session_cookie_names: Iterable[str] = (),
    ) -> None:
        self.app = app
        # Paths with their own limiter (`dotmac_kernel.public_routes`): this one
        # sees the proxy's address there, so it would limit every visitor at once.
        self.exempt_paths = frozenset(exempt_paths)
        self.enabled = enabled
        self.static_requests = static_requests
        self.person_requests = person_requests
        self.session_cookie_names = tuple(session_cookie_names)
        # Stores of their own, so one kind of traffic cannot evict another's keys.
        self._static_store = WindowCounterStore(max_keys=max_keys)
        self._person_store = WindowCounterStore(max_keys=max_keys)
        self.requests = requests
        self.window_seconds = window_seconds
        self.store: RateLimitStore = (
            store if store is not None else MemoryStore(max_keys=max_keys)
        )
        self.anonymous_policy = anonymous_policy
        self.anonymous_store: RateLimitStore | None = None
        self._blocked = _BlockedKeys(max_keys=max_keys)
        if anonymous_policy is not None:
            candidate = (
                anonymous_store
                if anonymous_store is not None
                else (None if production else MemoryStore(max_keys=max_keys))
            )
            if candidate is None or (
                production and getattr(candidate, "shared", False) is not True
            ):
                raise AnonymousRateLimitStoreError(
                    "production refuses an in-memory (or undeclared) store for "
                    "the anonymous-route rate limit: the count would be per "
                    "worker process and reset on every restart. Pass a store "
                    "that declares shared = True, such as PostgresRateLimitStore "
                    "(kernel migration 0031_rate_limit_buckets)"
                )
            self.anonymous_store = candidate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        if request.url.path == "/health" or request.url.path in self.exempt_paths:
            await self.app(scope, receive, send)
            return

        # The cheap, in-memory global limiter runs FIRST so a flood is shed
        # before it can reach the shared database store.
        static = is_static_path(request.url.path)
        template = (
            _anonymous_template(request)
            if self._needs_template() and not static
            else None
        )
        rule = (
            self.anonymous_policy.rule_for(request.method, template)
            if self.anonymous_policy is not None and template is not None
            else None
        )
        if self.enabled:
            store, key, limit = self._budget(request, static=static, anonymous=rule)
            _, retry_after = store.hit(
                key,
                time.monotonic(),
                window_seconds=self.window_seconds,
                limit=limit,
            )
            if retry_after:
                response = JSONResponse(
                    status_code=429,
                    content=envelope("rate_limited", "Rate limit exceeded"),
                    headers={"Retry-After": str(retry_after)},
                )
                await response(scope, receive, send)
                return

        if self.anonymous_store is not None and rule is not None:
            refusal = await self._hit_anonymous(request, rule)
            if refusal is not None:
                await refusal(scope, receive, send)
                return

        await self.app(scope, receive, send)

    def _budget(
        self, request: Request, *, static: bool, anonymous: AnonymousRouteRule | None
    ) -> tuple[RateLimitStore, str, int]:
        """Which store, key and limit count this request.

        Files: per address. A route declared anonymous (sign-in): always per
        address, so a valid session buys no extra attempts. Otherwise per signed-in
        person and route, else per address and route.
        """
        if static:
            key = f"static:{trusted_client_address(request)}"
            return self._static_store, key, self.static_requests
        source = person_source(request)
        if anonymous is not None:
            person = None
        elif source is not None:  # kernel tokens mean nothing to this app
            person = _source_person(request, source)
        else:
            person = _signed_in_person(request, self.session_cookie_names)
        if person is not None:
            key = f"rate_limit:{person}:{_path_bucket(request)}"
            return self._person_store, key, self.person_requests
        return self.store, _rate_limit_key(request), self.requests

    def _needs_template(self) -> bool:
        return self.anonymous_policy is not None

    async def _hit_anonymous(
        self, request: Request, rule: AnonymousRouteRule
    ) -> JSONResponse | None:
        """Count one anonymous hit; a response to send instead when refused."""
        policy, store = self.anonymous_policy, self.anonymous_store
        if policy is None or store is None:
            raise AnonymousRateLimitStoreError(
                "anonymous rate limit invoked without a policy and store"
            )
        key = _anonymous_rate_limit_key(request, rule)
        blocked_for = self._blocked.remaining(key, time.monotonic())
        if blocked_for:
            # Already over budget for the rest of this window: answer without a
            # database round trip.
            return JSONResponse(
                status_code=429,
                content=envelope("rate_limited", "Rate limit exceeded"),
                headers={"Retry-After": str(blocked_for)},
            )
        try:
            if getattr(store, "shared", False):
                # A shared store is a database round trip: keep it off the loop.
                count, retry_after = await asyncio.to_thread(
                    store.hit,
                    key,
                    time.monotonic(),
                    window_seconds=policy.window_seconds,
                    limit=policy.requests,
                )
            else:
                count, retry_after = store.hit(
                    key,
                    time.monotonic(),
                    window_seconds=policy.window_seconds,
                    limit=policy.requests,
                )
        except Exception:
            # Fail CLOSED. An anonymous route whose limiter cannot count is an
            # unthrottled credential-guessing surface; refusing is the safe side.
            logger.exception("anonymous rate-limit store failed; refusing request")
            return JSONResponse(
                status_code=503,
                content=envelope(
                    "rate_limit_unavailable", "Rate limiting is unavailable"
                ),
                headers={"Retry-After": "5"},
            )
        if retry_after:
            self._blocked.block(key, time.monotonic(), retry_after)
            return JSONResponse(
                status_code=429,
                content=envelope("rate_limited", "Rate limit exceeded"),
                headers={"Retry-After": str(retry_after)},
            )
        return None


def _matched_template(
    routes: Iterable[object], scope: Scope, prefix: str = ""
) -> str | None:
    """The full template of the route `scope` resolves to, descending into mounts.

    A `Mount` matches on its prefix, so reporting its own path would name every
    route beneath it by that one prefix and a rule for `/api/v1/login` could never
    match. The scope is merged with each match's child scope exactly as Starlette
    does when it dispatches, so nested routes are tried against the remaining
    path.
    """
    for route in iter_effective_routes(routes):
        match, child_scope = route.matches(scope)
        if match != Match.FULL:
            continue
        path = route.path
        inner = route.routes
        if inner is not None:
            nested = _matched_template(
                inner, {**scope, **child_scope}, prefix + (path or "")
            )
            if nested is not None:
                return nested
            # A mount whose children do not claim the path: the mount itself.
            return (prefix + path) if path else None
        if path is not None:
            return prefix + path
    return None


def _path_bucket(request: Request) -> str:
    """Route TEMPLATE when one matches (bounded by the route table), else a
    fixed hash bucket (bounded by `_UNMATCHED_BUCKETS`) — never the raw
    path. This is the GLOBAL limiter's bucketing and is deliberately unchanged:
    a mount is one bucket, never one per route beneath it."""
    app = request.scope.get("app")
    if app is not None:
        for route in iter_effective_routes(app.routes):
            match, _ = route.matches(request.scope)
            if match == Match.FULL:
                path = route.path
                return path if path is not None else request.url.path
    digest = hashlib.sha256(request.url.path.encode()).digest()
    return f"unmatched:{digest[0] % _UNMATCHED_BUCKETS}"


def _anonymous_template(request: Request) -> str | None:
    """The full template (mount descent included) for ANONYMOUS-rule matching
    only, or `None` when no route claims the request."""
    app = request.scope.get("app")
    if app is None:
        return None
    return _matched_template(app.routes, request.scope)


def declared_route_templates(
    routes: Iterable[object], prefix: str = ""
) -> Iterator[tuple[str, frozenset[str] | None]]:
    """Every `(full template, methods)` the route table serves, mounts included.

    `methods` is `None` for a route that is not method-scoped (a websocket route).
    """
    for route in iter_effective_routes(routes):
        path = route.path
        inner = route.routes
        if inner is not None:
            yield from declared_route_templates(inner, prefix + (path or ""))
        elif path is not None:
            methods = route.methods
            yield prefix + path, (frozenset(methods) if methods else None)


def anonymous_rate_limit_route_errors(
    policy: AnonymousRateLimitPolicy, routes: Iterable[object]
) -> list[str]:
    """Rules that match no route in `routes`; empty when every rule is live.

    A template that matches nothing does not fail -- it silently never limits,
    which is how a typo or a moved route turns into an unthrottled login. Run it
    against the finished route table (after every router and mount is in place).
    """
    served = list(declared_route_templates(routes))
    errors: list[str] = []
    for rule in policy.rules:
        live = any(
            template == rule.template
            and (rule.method is None or methods is None or rule.method in methods)
            for template, methods in served
        )
        if not live:
            errors.append(
                f"anonymous rate-limit rule {rule.label!r} matches no route "
                "(templates are compared literally as the router declares "
                "them, including any mount or include prefix); the route would "
                "never be limited"
            )
    return errors


def _rate_limit_key(request: Request) -> str:
    tenant = getattr(request.state, "tenant", None)
    tenant_key = str(tenant.id) if tenant is not None else "platform"
    client_ip = trusted_client_address(request)
    return f"rate_limit:{tenant_key}:{client_ip}:{_path_bucket(request)}"


def _signed_in_person(request: Request, cookie_names: Iterable[str]) -> str | None:
    """Who a request says it is, when a token WE signed says so; else `None`.

    Signature, expiry and tenant only: no database work before the limiter. A
    revoked session still counts as its person until its token expires, which
    spends that person's budget and opens nothing (the route's guard decides). A
    forged, expired or foreign token is counted by address.
    """
    tokens = [request.cookies.get(name) for name in cookie_names]
    scheme, _, bearer = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer":
        tokens.append(bearer.strip())
    tenant = getattr(request.state, "tenant", None)
    for token in tokens:
        payload = decode_access_token(token) if token else None
        if payload is None or not payload.get("sub"):
            continue
        if tenant is not None and payload.get("tenant_id") == str(tenant.id):
            return f"{tenant.id}:person:{payload['sub']}"
        if tenant is None and payload.get("aud") == _PLATFORM_AUDIENCE:
            return f"platform:person:{payload['sub']}"
    return None


def _source_person(request: Request, source: object) -> str | None:
    """The app's own verified subject (`PersonSource.rate_limit_subject`)."""
    subject_of = getattr(source, "rate_limit_subject", None)
    tenant = getattr(request.state, "tenant", None)
    if subject_of is None or tenant is None:
        return None
    try:
        subject = subject_of(request)
    except Exception as error:  # counted by address: the tighter budget
        logger.error("person source rate_limit_subject: %s", type(error).__name__)
        return None
    if not isinstance(subject, str) or not subject:
        return None
    return f"{tenant.id}:source-person:{subject[:200]}"


def trusted_client_address(request: Request) -> str:
    """The client address the request-evidence context resolved, else the peer.

    The evidence context believes `X-Forwarded-For` / `X-Real-IP` only from a
    peer inside the declared trusted-proxy set, so this is the "existing
    trusted-proxy client IP". When the assembly declares no request evidence the
    transport peer is the only address that can be believed, and is used.
    """
    evidence = current_evidence()
    if evidence is not UNSET_EVIDENCE and evidence.client_address:
        return _rate_limit_subject(evidence.client_address)
    return _rate_limit_subject(request.client.host if request.client else "unknown")


def _rate_limit_subject(address: str) -> str:
    """The identity a client is limited as: an IPv4 address, or an IPv6 /64.

    A single IPv6 subscriber is routinely handed a whole /64, so keying on the
    full address would let one client mint 2**64 fresh budgets. Anything that is
    not an IP literal (`unknown`) is kept verbatim.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


@dataclass(frozen=True, slots=True)
class AccountAttemptLimit:
    """The store and numbers behind `account_attempt_wait`."""

    store: RateLimitStore
    requests: int
    window_seconds: int
    wide_requests: int = 100
    wide_window_seconds: int = 3600
    browser_requests: int = 20
    browser_window_seconds: int = 3600


class AccountAttemptUnavailable(RuntimeError):
    """The account-attempt store could not count. Callers answer 503, never let
    the attempt through: an uncounted sign-in is an unthrottled guessing surface."""


def _account_key(request: Request, account: str) -> str:
    tenant = getattr(request.state, "tenant", None)
    return (
        f"anonymous_account:{tenant.id if tenant else 'platform'}:"
        f"{trusted_client_address(request)}:{account}"
    )


def account_attempt_succeeded(request: Request, account: str) -> None:
    """The password was right: the account's tries from this address start
    again, so only wrong ones add up to a wait. The budget from all addresses
    stays. A count that can't be cleared stays and the sign-in goes on."""
    bound: AccountAttemptLimit | None = getattr(
        request.app.state, "account_attempts", None
    )
    forget = None if bound is None else getattr(bound.store, "forget", None)
    if forget is None:
        return
    try:
        forget(_account_key(request, account))
    except Exception:
        logger.exception("account-attempt store failed to clear a count")


def account_attempt_wait(
    request: Request,
    account: str,
    *,
    tries: int | None = None,
    seconds: int | None = None,
) -> int:
    """Seconds to wait before trying this account again from this address; 0 = go on.

    The limiter cannot see the form, so the sign-in route asks, once per attempt
    and before it looks the account up. It counts every attempt whether or not the
    account exists, so the answer reveals nothing. The key holds the tenant, the
    trusted client address and the account, so a person elsewhere is never locked
    out; the store keeps only an HMAC of it. `0` also when no limit is configured.
    Raises `AccountAttemptUnavailable` if the store cannot count.

    ``tries`` and ``seconds`` are a company's own numbers: they only ever make
    the installation's limit stricter.
    """
    bound: AccountAttemptLimit | None = getattr(
        request.app.state, "account_attempts", None
    )
    if bound is None:
        return 0
    window = max(bound.window_seconds, seconds or 0)
    limit = bound.requests if tries is None else min(bound.requests, tries)
    try:
        _, wait = bound.store.hit(
            _account_key(request, account),
            time.monotonic(),
            window_seconds=window,
            limit=limit,
        )
    except Exception as error:
        logger.exception("account-attempt store failed; refusing attempt")
        raise AccountAttemptUnavailable("account attempts cannot be counted") from error
    return wait


def account_wide_over_limit(request: Request, name: str) -> bool:
    """Count one attempt on this account from ANY address; True once over budget.

    Counted whether or not the account exists (`name` is a pseudonym of what was
    typed), so the count says nothing about the account. The caller refuses a
    stranger with the ordinary failed-sign-in answer, but lets a known browser
    (`known_browser.recognised`) through. False when no limit is configured.
    Raises `AccountAttemptUnavailable` if the store cannot count.
    """
    bound: AccountAttemptLimit | None = getattr(
        request.app.state, "account_attempts", None
    )
    if bound is None:
        return False
    tenant = getattr(request.state, "tenant", None)
    key = f"anonymous_account_wide:{tenant.id if tenant else 'platform'}:{name}"
    try:
        _, wait = bound.store.hit(
            key,
            time.monotonic(),
            window_seconds=bound.wide_window_seconds,
            limit=bound.wide_requests,
        )
    except Exception as error:
        logger.exception("account-wide store failed; refusing attempt")
        raise AccountAttemptUnavailable("account attempts cannot be counted") from error
    return wait > 0


def browser_over_limit(request: Request, name: str, browser: str) -> bool:
    """Count one attempt by this known browser; True once over its own budget.

    A browser spared the account-wide limit still has a budget of its own, so a
    stolen cookie cannot guess without bound from many places.
    """
    bound: AccountAttemptLimit | None = getattr(
        request.app.state, "account_attempts", None
    )
    if bound is None:
        return False
    tenant = getattr(request.state, "tenant", None)
    key = f"anonymous_browser:{tenant.id if tenant else 'platform'}:{name}:{browser}"
    try:
        _, wait = bound.store.hit(
            key,
            time.monotonic(),
            window_seconds=bound.browser_window_seconds,
            limit=bound.browser_requests,
        )
    except Exception as error:
        logger.exception("known-browser store failed; refusing attempt")
        raise AccountAttemptUnavailable("account attempts cannot be counted") from error
    return wait > 0


_public_counter: list[RateLimitStore] = []


def install_public_counter(store: RateLimitStore | None) -> None:
    """Replace the counter of public pages (tests); ``None`` puts it back."""
    _public_counter[:] = [store] if store is not None else []


def public_page_over_limit(
    request: Request, what: str, limits: Sequence[tuple[str, int, int]]
) -> bool:
    """Count one use of a page anybody may open, across every process of the
    application. ``limits`` are ``(name, tries, seconds)``; a name holding
    ``{address}`` is counted per client address. The counter is the shared
    table of the limiter, which keeps only an HMAC of each key. Raises
    `AccountAttemptUnavailable` when it cannot count: an uncounted public page
    is refused, never let through."""
    if not _public_counter:
        _public_counter.append(
            PostgresRateLimitStore(key_secret=settings.anonymous_rate_limit_key_secret)
        )
    tenant = getattr(request.state, "tenant", None)
    prefix = f"public_page:{tenant.id if tenant else 'platform'}:{what}:"
    address = trusted_client_address(request)
    try:
        waits = [
            _public_counter[0].hit(
                prefix + name.replace("{address}", address),
                time.monotonic(),
                window_seconds=seconds,
                limit=tries,
            )[1]
            for name, tries, seconds in limits
        ]
    except Exception as error:
        logger.exception("public-page store failed; refusing the request")
        raise AccountAttemptUnavailable("requests cannot be counted") from error
    return any(waits)


def shared_over_limit(key: str, tries: int, seconds: int) -> bool:
    """Count one use of ``key`` across every process of the application, for a
    limit that is not a page's. Raises `AccountAttemptUnavailable` when it
    cannot count: what can't be counted is refused."""
    if not _public_counter:
        _public_counter.append(
            PostgresRateLimitStore(key_secret=settings.anonymous_rate_limit_key_secret)
        )
    try:
        _, wait = _public_counter[0].hit(
            f"shared:{key}", time.monotonic(), window_seconds=seconds, limit=tries
        )
    except Exception as error:
        logger.exception("shared counter failed; refusing")
        raise AccountAttemptUnavailable("requests cannot be counted") from error
    return wait > 0


def _anonymous_rate_limit_key(request: Request, rule: AnonymousRouteRule) -> str:
    tenant = getattr(request.state, "tenant", None)
    tenant_key = str(tenant.id) if tenant is not None else "platform"
    return (
        f"anonymous_rate_limit:{tenant_key}:{trusted_client_address(request)}:"
        f"{rule.label}"
    )


__all__ = [
    "AccountAttemptLimit",
    "AccountAttemptUnavailable",
    "AnonymousRateLimitConfigurationError",
    "AnonymousRateLimitPolicy",
    "AnonymousRateLimitStoreError",
    "AnonymousRouteRule",
    "DedicatedLimiterSessions",
    "MemoryStore",
    "PostgresRateLimitStore",
    "RateLimitMiddleware",
    "RateLimitStore",
    "account_attempt_succeeded",
    "account_attempt_wait",
    "account_wide_over_limit",
    "anonymous_rate_limit_route_errors",
    "browser_over_limit",
    "build_anonymous_rate_limit",
    "shared_over_limit",
    "trusted_client_address",
]
