"""The protected `/metrics` route and the public probes.

`/metrics` answers 404 to anyone it refuses. With a token it needs that token;
with none it answers only a direct loopback connection to a loopback host name,
unless `MONITORING_METRICS_OPEN` is on. A request carrying a proxy's header, or
asking for a public name, came through a proxy and is refused.

The probes say ok or failed. Which check failed, since when and with what kind of
error is on the monitoring screen, behind sign-in.
"""

from __future__ import annotations

import hmac
import inspect
import ipaddress
import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.monitoring.health import FAILED, OK, run_check, run_checks
from dotmac_kernel.monitoring.metrics import render
from dotmac_kernel.monitoring.schema import SchemaCheck
from dotmac_kernel.monitoring.settings import MonitoringSettings
from dotmac_kernel.public_probes import (
    PublicProbe,
    ReadinessCheck,
    columns_readable,
)

METRICS_PATH = "/metrics"
LIVE_PATH = "/health/live"
READY_PATH = "/health/ready"

#: Any of these means the request came through a proxy.
_FORWARDED = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
)
_HEADERS = {"cache-control": "no-store", "x-content-type-options": "nosniff"}


def may_scrape(
    headers: Mapping[str, str], client: str | None, settings: MonitoringSettings
) -> bool:
    """The rule for metrics, on the app and on a worker's port. Header names are
    looked up in lower case."""
    if settings.metrics_token is not None:
        scheme, _, given = headers.get("authorization", "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            given.encode(), settings.metrics_token.get_secret_value().encode()
        )
    if settings.metrics_open:
        return True
    if client is None or any(name in headers for name in _FORWARDED):
        return False
    try:
        asked = urlsplit("//" + headers.get("host", "")).hostname or ""
    except ValueError:
        return False
    return _is_loopback(client) and (asked == "localhost" or _is_loopback(asked))


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


class ProbeEndpoint:
    """The only handler a public probe can have."""

    def __init__(self, probe: PublicProbe, limit: float, reuse: float) -> None:
        self.probe = probe
        self.limit = limit
        self.reuse = reuse
        self.__name__ = probe.path.strip("/").split("/", 1)[1].replace("/", "_")

    def __call__(self) -> Response:
        state, _ = run_check(
            self.probe.path, self.probe.check, self.limit, reuse=self.reuse
        )
        return _verdict(state)


class AsyncProbeEndpoint(ProbeEndpoint):
    """For a check that is a coroutine: it never waits for a worker thread."""

    async def answer(self) -> Response:
        try:
            well = await self.probe.check()  # type: ignore[misc]
        except Exception:
            well = False
        return _verdict(OK if well else FAILED)


class ReadyEndpoint(ProbeEndpoint):
    """Readiness also says which module's migrations the database lacks."""

    def __init__(
        self, probe: PublicProbe, limit: float, reuse: float, schema: SchemaCheck
    ) -> None:
        super().__init__(probe, limit, reuse)
        self.schema = schema

    def __call__(self) -> Response:
        state, _ = run_check(
            self.probe.path, self.probe.check, self.limit, reuse=self.reuse
        )
        last = self.schema.last
        if state != OK and last is not None and last.behind:
            return JSONResponse(
                {
                    "status": "database is behind",
                    "modules": sorted({module for module, _ in last.behind}),
                },
                status_code=503,
                headers=_HEADERS,
            )
        return _verdict(state)


def probe_of(endpoint: object) -> PublicProbe | None:
    """The declared probe a route's handler answers, or None."""
    owner = getattr(endpoint, "__self__", endpoint)
    return owner.probe if isinstance(owner, ProbeEndpoint) else None


def _verdict(state: str) -> Response:
    return JSONResponse(
        {"status": state},
        status_code=200 if state == OK else 503,
        headers=_HEADERS,
    )


def _sign_in_checks() -> tuple[ReadinessCheck, ...]:
    """What the kernel's own sign-in reads, for an app built by `create_app`."""
    from dotmac_kernel.models import Tenant, TenantDomain
    from dotmac_kernel.models_platform import PlatformAdmin, PlatformSession

    return (
        ReadinessCheck(
            "kernel.tenant_resolution", columns_readable(Tenant, TenantDomain)
        ),
        ReadinessCheck(
            "kernel.platform_sign_in",
            columns_readable(PlatformAdmin, PlatformSession, on="platform"),
        ),
    )


def _kernel_probes(
    settings: MonitoringSettings, checks: Mapping[str, Callable[[], object]]
) -> tuple[PublicProbe, ...]:
    def ready() -> bool:
        required = settings.required_check_set | set(checks)
        results = run_checks(
            required, settings.check_timeout_seconds, only=required, extra=checks
        )
        return all(result.state == OK for result in results)

    async def alive() -> bool:
        return True

    return (
        PublicProbe(
            LIVE_PATH,
            "a supervisor asks whether the process answers, before anyone signs in",
            alive,
        ),
        PublicProbe(
            READY_PATH,
            "the deploy tool and the load balancer ask whether to send traffic",
            ready,
        ),
    )


def _enabled_modules(app: FastAPI) -> tuple[Any, ...]:
    registry = getattr(app.state, "module_registry", None)
    if registry is None:
        return ()
    enabled = {row.code for row in app.state.module_inventory if row.enabled}
    return tuple(m for m in registry.startup_order() if m.code in enabled)


def _readiness_checks(app: FastAPI) -> dict[str, Callable[[], object]]:
    if getattr(app.state, "module_registry", None) is None:
        return {}
    found = list(_sign_in_checks())
    for manifest in _enabled_modules(app):
        found += getattr(manifest, "readiness_checks", ())
    schema: SchemaCheck | None = getattr(app.state, "schema_check", None)
    if schema is not None:
        found.append(
            ReadinessCheck("kernel.database", lambda: not schema.state().behind)
        )
    checks = {item.name: item.check for item in found}
    if len(checks) != len(found):
        raise RuntimeError("two readiness checks have the same name")
    return checks


def install_routes(app: FastAPI, settings: MonitoringSettings) -> None:
    """Add the routes, refusing at the start if a path is taken."""
    checks = _readiness_checks(app) if settings.health_enabled else {}
    #: For the monitoring screen, which shows each one behind sign-in.
    app.state.monitoring_readiness = checks
    probes: tuple[PublicProbe, ...] = ()
    if settings.health_enabled:
        probes = (
            *_kernel_probes(settings, checks),
            *(p for m in _enabled_modules(app) for p in m.public_probes),
        )
    taken = {getattr(r, "path", None) for r in iter_effective_routes(app.routes)}
    paths = [probe.path for probe in probes]
    if settings.metrics_enabled:
        paths.append(METRICS_PATH)
    for path in paths:
        if path in taken or paths.count(path) > 1:
            switch = "METRICS" if path == METRICS_PATH else "HEALTH"
            raise RuntimeError(
                f"two routes would answer at {path}; remove one or turn "
                f"MONITORING_{switch}_ENABLED off"
            )
    for probe in probes:
        limits = (settings.check_timeout_seconds, settings.health_reuse_seconds)
        endpoint: Any
        if inspect.iscoroutinefunction(probe.check):
            # A bound coroutine method: the framework runs it on the event loop.
            waiting = AsyncProbeEndpoint(probe, *limits)
            endpoint, name = waiting.answer, waiting.__name__
        else:
            schema = getattr(app.state, "schema_check", None)
            if probe.path == READY_PATH and schema is not None:
                endpoint = ReadyEndpoint(probe, *limits, schema)
            else:
                endpoint = ProbeEndpoint(probe, *limits)
            name = endpoint.__name__
        app.add_api_route(
            probe.path,
            endpoint,
            methods=["GET"],
            include_in_schema=False,
            name=name,
            response_model=None,
        )
    if settings.metrics_enabled:

        def metrics(request: Request) -> Response:
            client = request.client.host if request.client else None
            if not may_scrape(request.headers, client, settings):
                return PlainTextResponse("Not Found", status_code=404, headers=_HEADERS)
            body, content_type = render()
            return Response(body, media_type=content_type, headers=_HEADERS)

        app.add_api_route(
            METRICS_PATH, metrics, methods=["GET"], include_in_schema=False
        )
        warn_if_open(settings)
        from dotmac_kernel.app_health_figures import install_health_figures

        install_health_figures(app)
    #: The tenant resolver lets these through: they belong to no organisation.
    app.state.monitoring_paths = frozenset(paths)


def warn_if_open(settings: MonitoringSettings) -> None:
    if settings.metrics_token is None and settings.metrics_open:
        logging.getLogger("dotmac.monitoring").warning(
            "the metrics endpoint is open to anyone who can reach it"
        )


__all__ = [
    "LIVE_PATH",
    "METRICS_PATH",
    "READY_PATH",
    "AsyncProbeEndpoint",
    "ProbeEndpoint",
    "ReadyEndpoint",
    "install_routes",
    "may_scrape",
    "probe_of",
    "warn_if_open",
]
