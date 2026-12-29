"""Which organisations the runner works for.

By default the kernel's ``tenants`` table says. An application whose
``app_user`` may not read that table supplies the ids itself, in
``providers["outbox.tenant_ids"]`` (the key Starter's relay uses): a callable
returning the organisations to work for. One that is suspended or closed is
simply left out. The table is then never read.

An application whose row security reads a setting of its own beside the kernel's
names it in ``providers["durable_timers.legacy_tenant_settings"]``, as it does
for its own ``DatabaseRuntime``. Every transaction a handler runs in then sets it
too; without it such a table looks empty to a handler. Turning a due job into a
run is this module's own work and does not set it.

One that also keeps something on the session itself (a filter of its own) gives
``providers["durable_timers.prepare_session"]``: called with the session and the
organisation for every session a handler of an organisation is given, before it
gets it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.models import Tenant
from sqlalchemy import select
from sqlalchemy.orm import Session

TENANT_IDS_PROVIDER_KEY: Final[str] = "outbox.tenant_ids"
LEGACY_TENANT_SETTINGS_PROVIDER_KEY: Final[str] = (
    "durable_timers.legacy_tenant_settings"
)
PREPARE_SESSION_PROVIDER_KEY: Final[str] = "durable_timers.prepare_session"
PrepareSession = Callable[[Session, UUID], object]
TenantIds = Callable[[], Iterable[UUID]]


def legacy_tenant_settings(providers: Mapping[str, object]) -> tuple[str, ...]:
    """The application's own names; ``DatabaseRuntime`` checks each of them."""
    names = providers.get(LEGACY_TENANT_SETTINGS_PROVIDER_KEY, ())
    if not isinstance(names, tuple) or not all(isinstance(n, str) for n in names):
        raise TypeError(
            f"providers[{LEGACY_TENANT_SETTINGS_PROVIDER_KEY!r}] must be a tuple of "
            "setting names"
        )
    return names


def session_preparer(providers: Mapping[str, object]) -> PrepareSession | None:
    prepare = providers.get(PREPARE_SESSION_PROVIDER_KEY)
    if prepare is not None and not callable(prepare):
        raise TypeError(f"providers[{PREPARE_SESSION_PROVIDER_KEY!r}] must be callable")
    return prepare  # type: ignore[return-value]


class Resolver(Protocol):
    def resolver_session(self) -> AbstractContextManager[Session]: ...


class Organisations:
    def __init__(self, runtime: Resolver, supplier: TenantIds | None = None) -> None:
        self._runtime = runtime
        self._supplier = supplier

    def _supplied(self, supplier: TenantIds) -> list[UUID]:
        found = list(dict.fromkeys(supplier()))
        if not all(isinstance(value, UUID) for value in found):
            raise TypeError(f"{TENANT_IDS_PROVIDER_KEY} must give organisation ids")
        return found

    def active(self) -> list[UUID]:
        """The organisations that work is done for."""
        if self._supplier is not None:
            return self._supplied(self._supplier)
        with self._runtime.resolver_session() as db:
            return list(
                db.scalars(
                    select(Tenant.id).where(
                        Tenant.is_active.is_(True),
                        Tenant.deleted_at.is_(None),
                        Tenant.suspended_at.is_(None),
                    )
                )
            )

    def kept(self) -> list[UUID]:
        """Also the suspended ones: their lost runs are still put right."""
        if self._supplier is not None:
            return self._supplied(self._supplier)
        with self._runtime.resolver_session() as db:
            return list(
                db.scalars(select(Tenant.id).where(Tenant.deleted_at.is_(None)))
            )

    def is_active(self, db: Session, tenant_id: UUID) -> bool:
        if self._supplier is not None:
            return tenant_id in self._supplied(self._supplier)
        tenant = db.get(Tenant, tenant_id, populate_existing=True)
        return (
            tenant is not None
            and tenant.is_active
            and tenant.suspended_at is None
            and tenant.deleted_at is None
        )


__all__ = [
    "LEGACY_TENANT_SETTINGS_PROVIDER_KEY",
    "PREPARE_SESSION_PROVIDER_KEY",
    "TENANT_IDS_PROVIDER_KEY",
    "Organisations",
    "PrepareSession",
    "TenantIds",
    "legacy_tenant_settings",
    "session_preparer",
]
