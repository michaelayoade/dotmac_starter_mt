"""Startup check: production does not start with an unlimited sign-in, or an
unlimited making of accounts.

The kernel's anonymous limiter is opt-in by route template
(`ANONYMOUS_RATE_LIMIT_ROUTES`), and the per-account count exists only when that
limiter is on. A product that forgets such a route, or leaves the list empty,
would serve an unthrottled password form, or let a stranger try addresses one
after the other where registration is open, so the assembly lists this check in
`ProductAssemblySpec.startup_checks`.

The environment is what the app states in `ENVIRONMENT`. Only a stated
development or test spelling relaxes the check to a warning; anything else,
including nothing stated, is production.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from dotmac_kernel.api_documentation import classify_environment
from dotmac_kernel.config import settings

_MODULE_CODE = "staff_workspace"
_API_SIGN_IN = "/auth/login"
#: Open to a stranger where the company lets people register; that setting can be
#: changed while the app runs, so the limit is there before.
_API_REGISTER = "/auth/register"


class SignInLimitMissing(RuntimeError):
    """A production process whose sign-in or registration has no attempt limit."""


def _is_production() -> bool:
    stated = "environment" in settings.model_fields_set
    return classify_environment(settings.environment if stated else None) == (
        "production"
    )


def _declared(template: str) -> bool:
    for entry in settings.anonymous_rate_limit_routes.split(","):
        parts = entry.split()
        if parts and parts[-1] == template and parts[:-1] in ([], ["POST"]):
            return True
    return False


def rate_limit_startup_check(
    *, url_prefix: str = "/admin"
) -> Callable[[], Sequence[str]]:
    """Build a `StartupCheck` for a facet mounted at `url_prefix`."""
    page = f"{url_prefix.rstrip('/')}/login"

    def check() -> Sequence[str]:
        if _MODULE_CODE in settings.disabled_feature_set:
            return []
        routes = [_API_SIGN_IN, _API_REGISTER]
        if settings.web_enabled:
            routes.insert(0, page)
        errors = [
            f"the open route 'POST {route}' has no declared attempt limit; "
            "add it to ANONYMOUS_RATE_LIMIT_ROUTES"
            for route in routes
            if not _declared(route)
        ]
        # The kernel refuses on returned errors only when it knows it is in
        # production; a process that states nothing is refused here.
        if errors and _is_production() and not settings.is_production:
            raise SignInLimitMissing("; ".join(errors))
        return errors

    return check


__all__ = ["SignInLimitMissing", "rate_limit_startup_check"]
