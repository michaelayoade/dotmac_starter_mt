"""Application configuration.

Read from environment. Fail-closed in production for required values.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsError(ValueError):
    """A process setting is unusable. Names the setting and what is expected,
    never its value."""


def load_settings[S: BaseSettings](cls: type[S]) -> S:
    try:
        return cls()
    except ValidationError as exc:
        prefix = str(cls.model_config.get("env_prefix", ""))
        problems = "; ".join(
            f"{prefix}{'_'.join(str(part) for part in error['loc']).upper()}: "
            f"{error['msg']}"
            for error in exc.errors(
                include_input=False, include_url=False, include_context=False
            )
        )
        # `from None`: the chained pydantic error carries the value.
        raise SettingsError(f"invalid setting {problems}") from None


class RelaySettings(BaseSettings):
    """Process settings of the event relay (`messaging.relay_process`), each
    read from `OUTBOX_RELAY_<NAME>`. The dispatcher role can read no table, so
    these cannot be database settings."""

    model_config = SettingsConfigDict(env_prefix="OUTBOX_RELAY_", extra="ignore")

    max_attempts: int = Field(default=8, ge=1)
    base_backoff_seconds: float = Field(default=2.0, ge=0)
    max_backoff_seconds: float = Field(default=3600.0, ge=0)
    lease_seconds: int = Field(default=300, ge=30)
    max_deferrals: int = Field(default=288, ge=0)
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    parked_interval_seconds: float = Field(default=60.0, gt=0)
    #: How often the relay removes its own expired completion records.
    purge_interval_seconds: float = Field(default=3600.0, gt=0)
    #: Completion records deleted per purge transaction.
    purge_batch_size: int = Field(default=1000, ge=1)
    status_path: str = Field(
        default_factory=lambda: str(
            Path(tempfile.gettempdir()) / "dotmac-outbox-relay.status"
        )
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    #: Unstated is production: only the named development and test spellings
    #: relax anything.
    environment: str = ""
    #: ``yes``: a test installation's own mail reaches nobody. Said by whoever
    #: sets up the server, never in code (`resolve_own_mail`).
    own_mail_reaches_nobody: str = ""
    database_url: str = ""
    platform_database_url: str = ""
    migration_database_url: str = ""
    platform_root_domain: str = "localhost"
    # A deployment fact, per ADR-0013: the module declares the question, the
    # deployment declares the answer. ADR-0003 Stage A ("dedicated one-tenant
    # deployment per ISP") is the safe default topology, and nothing enforced it.
    #
    # "single" or "multi". The deployment declares the MODE only — never WHICH
    # tenant. The tenant already exists as a row; naming it here too would be a
    # second source of truth that can drift or be mistyped, and a typo would
    # take the deployment down for no reason. Under "single" the kernel asserts
    # at startup that exactly one tenant row exists and binds to it.
    #
    # An installation serves one company, so "single" is what a deployment that
    # says nothing gets; one that really serves more says TENANCY=multi. One
    # that says nothing and has no organisation yet still starts, so that its
    # first can be made (`app_factory._tenancy_errors`).
    tenancy: str = "single"
    trusted_hosts: str = ""
    jwt_secret: str = "dev-insecure-change-me"
    session_hash_secret: str = "dev-insecure-change-me"
    jwt_ttl_seconds: int = 3600
    # The secret API keys are hashed with, of its own. Optional: without it one
    # is derived from SESSION_HASH_SECRET. Changing it ends every API key,
    # connections between applications included; so does setting it after keys
    # were made without it.
    machine_credential_hmac_key: str = ""
    csrf_enabled: bool = True
    csrf_secret: str = "dev-insecure-change-me"
    csrf_token_ttl_seconds: int = 7200
    # Emit an outbox event when a setting changes, so a process holding derived
    # state learns of it. OFF by default: an event with no relay running is a
    # row that accumulates forever, and a deployment that runs no relay is
    # better off with no events than with a growing table. Turn it on where the
    # relay runs.
    settings_change_events: bool = False
    # Refuse to enqueue an event type no installed manifest declares. OFF by
    # default: module releases published before the declarations existed emit
    # undeclared types, and refusing would fail their writes. OFF only warns.
    outbox_strict_event_types: bool = False
    rate_limit_enabled: bool = True
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    # A signed-in person has a page budget of their own (`rate_limit_requests` is
    # per client ADDRESS, and an office shares one), per route, in the same window.
    rate_limit_person_requests: int = Field(default=300, ge=1)
    # Files have a budget of their own: they cost no database work, and one page
    # fetches ten or more of them. Per client address, in the same window.
    rate_limit_static_requests: int = Field(default=3000, ge=1)
    # How long a file link WITHOUT a version may be kept (fonts named in CSS). A
    # link whose version matches the bytes sent is kept for a year, not a setting.
    static_unversioned_max_age_seconds: int = Field(default=3600, ge=0)
    # LRU cap on the in-memory rate-limit store (Task 5 — bounds worst-case
    # memory regardless of client behavior).
    rate_limit_max_keys: int = 10_000
    # Public read-only routes (`dotmac_kernel.public_routes`) have their own
    # bounded in-memory counters: per client address, then per tenant and address.
    public_route_limit_per_address: int = Field(default=1200, ge=1)
    public_route_limit_per_tenant_address: int = Field(default=600, ge=1)
    public_route_window_seconds: int = Field(default=60, ge=1)
    public_route_max_keys: int = Field(default=10_000, ge=1)
    # Most tenant lookups (blocking database work, one worker thread each) that
    # may run or wait on the database at once. Keep it below the main engine's
    # pool so waiting lookups cannot hold every connection.
    tenant_lookup_concurrency: int = Field(default=8, ge=1)
    # RESERVED swap seam (contracts-not-implementations): a Redis-backed
    # RateLimitStore for multi-process deployments. No redis dependency
    # ships with the starter; setting this has no effect until a project
    # provides the store implementation. See dotmac_kernel/middleware/rate_limit.py.
    rate_limit_redis_url: str = ""
    # Comma-separated addresses or networks of the reverse proxies in front of
    # the app. The kernel does not apply it by itself: an assembly builds its
    # `request_evidence` from it, so the proxies trusted are the deployment's.
    trusted_proxy_networks: str = ""
    # Stricter per-route limit for routes that accept ANONYMOUS callers (login,
    # token exchange, public forms). Opt-in by declaration: the kernel cannot
    # know which of a product's routes are anonymous, and guessing would either
    # throttle authenticated traffic or miss the route that matters. A
    # comma-separated list of route TEMPLATES as the router declares them
    # (`/auth/login`, `/forms/{token}`), each optionally prefixed by a method
    # (`POST /auth/login`). Empty (the default) disables the limiter and needs no
    # store. Keyed on the trusted-proxy client address when the assembly declares
    # `request_evidence`, otherwise on the transport peer -- never on a forwarded
    # header from an untrusted peer. See dotmac_kernel/middleware/rate_limit.py.
    anonymous_rate_limit_routes: str = ""
    anonymous_rate_limit_requests: int = 10
    anonymous_rate_limit_window_seconds: int = 60
    # One ACCOUNT from one address, counted by `account_attempt_wait` on top of the
    # strict per-address limit above (which stays 10 a minute). The address is part
    # of the key, so nobody elsewhere can lock a person out; the window is fixed,
    # so a lock ends at the window edge at the latest.
    anonymous_rate_limit_account_requests: int = Field(default=10, ge=1)
    anonymous_rate_limit_account_window_seconds: int = Field(default=900, ge=1)
    # One ACCOUNT from ANY address (guessing from many addresses). A browser that
    # has signed in to the account before (`known_browser`) is exempt, so a
    # stranger cannot lock the owner out. A refused stranger gets the ordinary
    # "invalid e-mail or password" answer, so the limit is not visible.
    anonymous_rate_limit_account_wide_requests: int = Field(default=100, ge=1)
    anonymous_rate_limit_account_wide_window_seconds: int = Field(default=3600, ge=1)
    # A known browser is spared the account-wide limit within a budget of its own,
    # so a stolen cookie cannot guess without bound from many places.
    anonymous_rate_limit_browser_requests: int = Field(default=20, ge=1)
    anonymous_rate_limit_browser_window_seconds: int = Field(default=3600, ge=1)
    # How long a known-browser cookie lives (a year).
    known_browser_max_age_seconds: int = Field(default=31_536_000, ge=1)
    # `postgres` (the kernel `rate_limit_buckets` table, migration 0031; shared
    # across workers and nodes) or `memory` (process-local; development only).
    # PRODUCTION REFUSES `memory` when routes are declared: a per-process counter
    # multiplies the limit by the worker count and resets on every deploy.
    anonymous_rate_limit_store: str = "postgres"
    # HMAC key for the stored rate-limit key (the Postgres store keeps only an
    # HMAC-SHA256 of `tenant:client:route`, never the address or an unkeyed hash
    # an attacker could test offline). Resolved by NAME through Settings like the
    # other secrets; no default is accepted in production (see
    # `anonymous_rate_limit_errors`). Rotating it resets every open window.
    anonymous_rate_limit_key_secret: str = "dev-insecure-change-me"
    # Security response headers (Task 5). Disable only when a fronting
    # proxy owns these headers. Empty CSP = the computed strict default in
    # dotmac_kernel/middleware/security_headers.py. A non-empty compatibility
    # value may only tighten that baseline; weakening or partial policies fail
    # application construction.
    security_headers_enabled: bool = True
    content_security_policy: str = ""
    trust_inbound_request_id: bool = False
    disabled_features: str = ""  # comma-separated feature names
    # WHICH APPLICATION this deployment is, for attribution on commands and
    # audit rows (`dotmac_kernel.source_applications`). Empty means "derive it
    # from the assembly spec's own name", which is right for every assembly
    # whose name is already a well-formed code — the reference one is
    # `dotmac_starter_mt`. There is deliberately NO literal fallback such as
    # "app" or "system": a default identity that every deployment shares is an
    # anonymous principal with a name on it, and the whole point of the column
    # is to stop those existing. When neither the env nor the spec name yields
    # a usable code, no host identity is installed and anything this process
    # originates fails loudly at the audit write rather than recording a guess.
    source_application: str = ""
    # Comma-separated peer applications this deployment accepts attribution
    # from — the OTHER apps whose machine credentials and commands it will
    # honour. The host's own code is always accepted and does not need listing.
    # Empty is a real answer: "no peer application may call this deployment".
    accepted_source_applications: str = ""
    seed_on_startup: bool = True  # seed platform setting defaults in lifespan
    # Surface switch (F1): False mounts NO feature's web_routers (zero
    # /admin routes, no /static mount) — pure JSON API. Independent of
    # DISABLED_FEATURES, which turns off one named feature entirely, JSON
    # and web together. See dotmac_kernel.features's module docstring.
    web_enabled: bool = True
    # Where uploaded files are kept (FILES_STORAGE_DIR). The web process and
    # the job runner must see the same directory.
    files_storage_dir: str = "var/files"
    # A restored copy of it, mounted read only, to put lost files back from
    # (FILES_RESTORED_COPY_DIR). Empty except while that is being done.
    files_restored_copy_dir: str = ""

    @property
    def is_production(self) -> bool:
        from dotmac_kernel.api_documentation import PRODUCTION, classify_environment

        return classify_environment(self.environment) == PRODUCTION

    @property
    def disabled_feature_set(self) -> set[str]:
        return {f.strip() for f in self.disabled_features.split(",") if f.strip()}

    @property
    def accepted_source_application_set(self) -> set[str]:
        return {
            code.strip()
            for code in self.accepted_source_applications.split(",")
            if code.strip()
        }


settings = load_settings(Settings)


def resolve_production(stated: str | None, *, attached: bool) -> bool:
    """Whether a composition is production. The kernel never guesses.

    `stated` is `ProductAssemblySpec.environment`. A whole app may state it with
    `ENVIRONMENT` instead; an attached one may not, because that variable
    belongs to the app around it. Nothing stated, or an unknown value, is
    production. A statement of production that `ENVIRONMENT` contradicts is
    refused; `ENVIRONMENT` saying production always counts."""
    from dotmac_kernel.api_documentation import PRODUCTION, classify_environment

    declared = settings.environment or None
    says = None if stated is None else classify_environment(stated) == PRODUCTION
    env = None if declared is None else classify_environment(declared) == PRODUCTION
    if says and env is False:
        raise ValueError(
            f"ProductAssemblySpec.environment {stated!r} is production but "
            f"ENVIRONMENT is {declared!r}: state one environment"
        )
    if env:
        return True
    if says is not None:
        return says
    return True if attached or env is None else env


def resolve_own_mail(stated: bool | None, *, attached: bool, production: bool) -> bool:
    """Whether this part's own mail reaches nobody.

    A whole app: only where the installation's OWN_MAIL_REACHES_NOBODY says yes
    and `ProductAssemblySpec.own_mail_reaches_nobody` doesn't say False; True in
    the assembly opens nothing by itself, because code goes everywhere. Any word
    but yes and no stops the start, and so does yes in production. An attached
    part: only what its assembly says, since the setting belongs to the app
    around it."""
    if attached:
        return stated is True
    word = settings.own_mail_reaches_nobody.strip().lower()
    if word not in ("", "yes", "no"):
        raise ValueError("OWN_MAIL_REACHES_NOBODY must be yes or no")
    if word != "yes":
        return False
    if production:
        raise ValueError("OWN_MAIL_REACHES_NOBODY can't be said in production")
    return stated is not False


#: What this process's composition resolved at start: empty until one was built.
_production: list[bool] = []
_mail: list[bool] = []
#: Whether anything said that this is not production.
_not_production: list[bool] = []


def keep_production(production: bool, *, mail_reaches_nobody: bool = False) -> None:
    """``create_app`` keeps its answers here, the same in the web process and in
    every worker, which build the application as it does. Of several parts the
    strictest wins: one that says production makes the process production, and
    one that doesn't say its own mail reaches nobody makes it reach. It is also
    kept whether a part, or a stated ``ENVIRONMENT``, said it is not
    production (`parts_disagree`)."""
    from dotmac_kernel.api_documentation import PRODUCTION, classify_environment

    word = settings.environment
    said_not = not production or bool(word and classify_environment(word) != PRODUCTION)
    _not_production[:] = [said_not or (bool(_not_production) and _not_production[0])]
    _production[:] = [production or (bool(_production) and _production[0])]
    _mail[:] = [mail_reaches_nobody and (not _mail or _mail[0])]


def in_production() -> bool:
    """Whether this process is production: the answer kept at start, never the
    raw ``ENVIRONMENT`` word. A process that kept none is production."""
    return not _production or _production[0]


def parts_disagree() -> bool:
    """The process counts as production though something said it is not: what
    must stay shut outside production isn't asked there, so it stays shut."""
    return in_production() and bool(_not_production) and _not_production[0]


def own_mail_reaches_nobody() -> bool:
    """Whether every part of this application said so at start. Silence, and a
    process that kept nothing, is no."""
    return bool(_mail) and _mail[0]


def validate_attached_settings(s: Settings) -> list[str]:
    """`validate_settings` for a part attached without the operators' console.

    Two values an attached part never reads are not asked for: the operators'
    database address (the app hands over its own runtime) and, for one
    organisation, the host name organisations are told apart by. Every secret is
    still required."""
    unread: tuple[str, ...] = ("PLATFORM_DATABASE_URL is",)
    if s.tenancy == "single":
        unread += ("PLATFORM_ROOT_DOMAIN must",)
    return [error for error in validate_settings(s) if not error.startswith(unread)]


def validate_settings(s: Settings) -> list[str]:
    """Return list of fatal errors (empty if OK). Caller raises if non-empty in prod."""
    errors: list[str] = []
    if not s.database_url:
        errors.append("DATABASE_URL is required")
    if s.is_production and not s.platform_database_url:
        errors.append("PLATFORM_DATABASE_URL is required in production")
    if s.is_production and not s.trusted_hosts:
        errors.append("TRUSTED_HOSTS is required in production")
    if s.tenancy not in {"single", "multi"}:
        errors.append(f"TENANCY must be 'single' or 'multi', not {s.tenancy!r}")
    if s.is_production and s.platform_root_domain in {"localhost", ""}:
        errors.append("PLATFORM_ROOT_DOMAIN must be a real domain in production")
    # Sentinel comparisons to fail closed in prod; not real secrets.
    jwt_is_dev_default = s.jwt_secret == "dev-insecure-change-me"  # noqa: S105 # nosec B105
    session_is_unset = s.session_hash_secret.strip() in {
        "",
        "dev-insecure-change-me",
    }
    if s.is_production and jwt_is_dev_default:
        errors.append("JWT_SECRET must be set in production")
    if s.is_production and session_is_unset:
        errors.append("SESSION_HASH_SECRET must be set in production")
    csrf_is_dev_default = s.csrf_secret == "dev-insecure-change-me"  # noqa: S105 # nosec B105
    if s.is_production and not s.csrf_enabled:
        errors.append("CSRF_ENABLED cannot be false in production")
    if s.is_production and csrf_is_dev_default:
        errors.append("CSRF_SECRET must be set in production")
    if s.is_production and len(s.csrf_secret.encode("utf-8")) < 32:
        errors.append("CSRF_SECRET must contain at least 32 bytes in production")
    if s.is_production and s.csrf_secret in {s.jwt_secret, s.session_hash_secret}:
        errors.append(
            "CSRF_SECRET must be distinct from JWT_SECRET and "
            "SESSION_HASH_SECRET in production"
        )
    if s.csrf_token_ttl_seconds < 1:
        errors.append("CSRF_TOKEN_TTL_SECONDS must be positive")
    errors.extend(anonymous_rate_limit_errors(s))
    errors.extend(machine_key_errors(s))
    if s.is_production:
        errors.extend(trusted_proxy_errors(s))
    return errors


def machine_key_errors(s: Settings) -> list[str]:
    """Why an own secret for API keys cannot be used; empty when it can, and
    when none is set."""
    own = s.machine_credential_hmac_key
    if not own.strip():
        return []
    others = {
        s.jwt_secret,
        s.session_hash_secret,
        s.csrf_secret,
        s.anonymous_rate_limit_key_secret,
    }
    if len(own.encode("utf-8")) < 32 or own in others:
        return [
            "MACHINE_CREDENTIAL_HMAC_KEY must contain at least 32 bytes and be "
            "distinct from the other secrets"
        ]
    return []


def trusted_proxy_errors(s: Settings) -> list[str]:
    """Why the trusted proxy declaration cannot be used; empty when it can."""
    # Imported here: request evidence reads modules that read these settings.
    from dotmac_kernel.request_evidence import (
        TrustedProxyConfigurationError,
        parse_trusted_proxy_networks,
    )

    try:
        parse_trusted_proxy_networks(s.trusted_proxy_networks)
    except TrustedProxyConfigurationError as exc:
        return [f"TRUSTED_PROXY_NETWORKS: {exc}"]
    return []


ANONYMOUS_RATE_LIMIT_STORES: tuple[str, ...] = ("postgres", "memory")


def anonymous_rate_limit_errors(s: Settings) -> list[str]:
    """Configuration errors of the anonymous-route rate limit; empty when OK.

    Silent when no route is declared: an undeclared limiter needs no store, so a
    deployment that has not opted in is never refused on its account. Once routes
    are declared, production refuses the process-local store -- the limit it
    would enforce is per worker, not per client -- and says so by name.
    """
    if not any(r.strip() for r in s.anonymous_rate_limit_routes.split(",")):
        return []
    errors: list[str] = []
    if s.anonymous_rate_limit_requests < 1:
        errors.append("ANONYMOUS_RATE_LIMIT_REQUESTS must be positive")
    if s.anonymous_rate_limit_window_seconds < 1:
        errors.append("ANONYMOUS_RATE_LIMIT_WINDOW_SECONDS must be positive")
    store = s.anonymous_rate_limit_store.strip().lower()
    if store not in ANONYMOUS_RATE_LIMIT_STORES:
        errors.append(
            "ANONYMOUS_RATE_LIMIT_STORE must be one of "
            f"{list(ANONYMOUS_RATE_LIMIT_STORES)}, not {s.anonymous_rate_limit_store!r}"
        )
    elif s.is_production and store == "memory":
        errors.append(
            "ANONYMOUS_RATE_LIMIT_STORE=memory is refused in production: an "
            "in-memory counter is per worker process, so the anonymous-route "
            "limit would be multiplied by the worker count and reset on every "
            "restart. Use ANONYMOUS_RATE_LIMIT_STORE=postgres (kernel migration "
            "0031_rate_limit_buckets must be applied) or leave "
            "ANONYMOUS_RATE_LIMIT_ROUTES empty"
        )
    if s.is_production and store == "postgres":
        secret = s.anonymous_rate_limit_key_secret
        if secret == "dev-insecure-change-me":  # noqa: S105 # nosec B105
            errors.append(
                "ANONYMOUS_RATE_LIMIT_KEY_SECRET must be set in production when "
                "anonymous rate-limit routes are declared"
            )
        elif len(secret.encode("utf-8")) < 32:
            errors.append(
                "ANONYMOUS_RATE_LIMIT_KEY_SECRET must contain at least 32 bytes "
                "in production"
            )
        elif secret in {s.jwt_secret, s.session_hash_secret, s.csrf_secret}:
            errors.append(
                "ANONYMOUS_RATE_LIMIT_KEY_SECRET must be distinct from "
                "JWT_SECRET, SESSION_HASH_SECRET and CSRF_SECRET in production"
            )
    return errors


__all__ = [
    "ANONYMOUS_RATE_LIMIT_STORES",
    "Settings",
    "anonymous_rate_limit_errors",
    "in_production",
    "keep_production",
    "machine_key_errors",
    "own_mail_reaches_nobody",
    "parts_disagree",
    "resolve_own_mail",
    "resolve_production",
    "settings",
    "validate_attached_settings",
    "validate_settings",
]
