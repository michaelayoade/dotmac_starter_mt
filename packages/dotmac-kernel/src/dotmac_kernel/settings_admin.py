"""Narrow settings ADMIN / registry surface (kernel-boundary Task 2).

The settings write-path and registry-introspection functions are DEFINED in
`dotmac_kernel.settings_resolver` — they have to live in the kernel so the
`settings` feature can reach them without importing another feature (features
never import each other). But they are NOT general kernel API: only the
`settings` feature package consumes them. This module re-exports them under a
deliberately narrow, separately-documented surface, kept distinct from the
READ/DECLARE contract that every feature may use
(`settings_resolver.{resolve_value, register_specs, SettingSpec}` +
`settings_models.{SettingDomain, SettingValueType}`).

A consumer therefore imports:
- `dotmac_kernel.settings_resolver` / `settings_models` for reading a value or
  declaring a spec (the common case); and
- `dotmac_kernel.settings_admin` ONLY when implementing a settings-admin
  surface (editing/seeding rows, introspecting the registry).

See `packages/dotmac-kernel/COMPATIBILITY.md`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from dotmac_kernel import settings_resolver as _resolver
from dotmac_kernel.settings_models import PERSONAL_DOMAIN, SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    validate_spec_value,
)

F = TypeVar("F", bound=Callable[..., Any])


class PersonalSettingError(PermissionError):
    """A tenant settings surface reached for the `personal` area.

    Personal choices belong to one person, are written through their own path
    and never appear in, or can be restored from, a tenant's settings.
    """


def _refuse_personal(domain: object) -> None:
    if SettingDomain(str(domain)) == PERSONAL_DOMAIN:
        raise PersonalSettingError(
            "the personal area is not a tenant setting; it is read and written "
            "only by the person's own choice path"
        )


def _guarded(fn: F) -> F:
    """The facade's version of a resolver function: same behaviour, but refuses
    the `personal` area (its `domain` argument)."""

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        domain = args[1] if len(args) > 1 else kwargs.get("domain")
        _refuse_personal(domain)
        return fn(*args, **kwargs)

    wrapper.__name__ = fn.__name__
    wrapper.__qualname__ = fn.__qualname__
    wrapper.__doc__ = fn.__doc__
    return wrapper  # type: ignore[return-value]


def all_specs() -> list[SettingSpec[Any]]:
    """Every spec a tenant settings surface may show: the registry without the
    `personal` area."""
    return _resolver.tenant_visible_specs()


def get_spec(domain: SettingDomain, key: str) -> SettingSpec[Any]:
    _refuse_personal(domain)
    return _resolver.get_spec(domain, key)


ensure_by_key = _guarded(_resolver.ensure_by_key)
resolve_with_source = _guarded(_resolver.resolve_with_source)
upsert_by_key = _guarded(_resolver.upsert_by_key)

__all__ = [
    "PersonalSettingError",
    "all_specs",
    "ensure_by_key",
    "get_spec",
    "resolve_with_source",
    "upsert_by_key",
    "validate_spec_value",
]
