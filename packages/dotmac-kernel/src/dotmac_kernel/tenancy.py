"""Which tenant, if any, this deployment is bound to.

ADR-0003 makes "dedicated one-tenant deployment per ISP" the safe default
topology, and until now nothing enforced it. A deployment that acquired rows for
a second tenant — a restored backup, a migration rehearsal, a shared database
someone meant to split — would serve them to anyone who knew the host, with no
error state, because from the resolver's point of view the host resolved fine.

Two decisions worth stating, because both are easy to get backwards:

**The deployment declares the mode, not the identity.** `TENANCY=single` says
"exactly one tenant lives here"; it does not name which. The tenant already
exists as a row, and naming it in configuration too would be a second source of
truth that can drift from the first — with a typo taking the deployment down for
no reason at all. The binding below is discovered from the database at startup,
so it cannot disagree with it.

**The assertion belongs at startup, not per request.** Refusing a wrong host is
a symptom-level control that only fires if somebody tries. Refusing to *boot*
with two tenant rows catches the hazard itself, at deploy time, whether or not
anyone probes for it. The per-request check in `TenantResolverMiddleware` is the
second half only — it covers a tenant created after startup, which no assertion
would see until the next restart.

Processes without `create_app` (workers, relays, scripts, a product's own
factory) call :func:`resolve_single_tenant` at start, and the factory calls the
same function.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

__all__ = [
    "SingleTenant",
    "SingleTenantError",
    "bind_single_tenant",
    "bound_single_tenant",
    "clear_single_tenant_binding",
    "resolve_single_tenant",
    "single_tenant_binding",
]

_lock = threading.Lock()
_bound_slug: str | None = None
_bound_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SingleTenant:
    id: UUID
    slug: str


class SingleTenantError(RuntimeError):
    """This database does not hold exactly one readable tenant."""


class NoTenant(SingleTenantError):
    """This database holds no organisation yet."""


class SecondOrganisation(SingleTenantError):
    """This installation serves one company and already has it."""


def refuse_second_organisation(db: Session) -> None:
    """Before an organisation is made. Unless the deployment says
    ``TENANCY=multi``, an installation has one: the making itself is refused,
    not only the next start."""
    from dotmac_kernel.config import settings
    from dotmac_kernel.models import Tenant

    if settings.tenancy != "single":
        return
    if db.get_bind().dialect.name == "postgresql":
        # two making at once wait for each other
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('dotmac.company'))"))
    if db.scalar(select(func.count()).select_from(Tenant)):
        raise SecondOrganisation(
            "this installation already has its organisation; one that serves "
            "more says TENANCY=multi"
        )


def resolve_single_tenant(db: Session | None = None) -> SingleTenant:
    """Return the deployment's one tenant and bind to it, or refuse.

    Every tenant row counts, including inactive and deleted ones: their data is
    still another organisation's. Raises :class:`SingleTenantError` on none, on
    more than one, and when the table cannot be read; a failed call changes no
    binding. A web process may retry; a worker or script must not carry on.

    Pass `db` to read through the caller's own session. Without it the bound
    (or reference) database runtime's resolver session is used. Only call this
    in a deployment declared `TENANCY=single`.
    """
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    def read(session: Session) -> list[SingleTenant | str]:
        rows = session.query(Tenant).order_by(Tenant.slug).all()
        if len(rows) == 1:
            return [SingleTenant(rows[0].id, rows[0].slug)]
        return [row.slug for row in rows]

    try:
        if db is not None:
            found = read(db)
        else:
            with resolve_database_runtime().resolver_session() as session:
                found = read(session)
    except Exception as exc:
        # The class only: a driver message can carry the connection target.
        raise SingleTenantError(
            "TENANCY=single but the tenant table could not be read "
            f"({type(exc).__name__})"
        ) from exc

    if not found:
        raise NoTenant(
            "TENANCY=single but no tenant exists; the deployment has nothing to serve"
        )
    only = found[0]
    if not isinstance(only, SingleTenant):
        raise SingleTenantError(
            "TENANCY=single but this database holds "
            f"{len(found)} tenants ({', '.join(str(slug) for slug in found)}); "
            "a single-tenant deployment must not carry another tenant's rows"
        )
    bind_single_tenant(only.slug, only.id)
    return only


def bound_single_tenant() -> SingleTenant | None:
    """The bound tenant's id and slug; None until `resolve_single_tenant`."""
    with _lock:
        if _bound_id is None or _bound_slug is None:
            return None
        return SingleTenant(_bound_id, _bound_slug)


def bind_single_tenant(slug: str, tenant_id: UUID | None = None) -> None:
    """Record the one tenant this deployment serves. Called by the startup check.

    Lowercased on the way in: hosts are case-insensitive, so a binding compared
    against one must be too, or the control fails open on a capitalised slug.
    """
    global _bound_slug, _bound_id
    with _lock:
        _bound_slug = slug.strip().lower()
        _bound_id = tenant_id


def single_tenant_binding() -> str | None:
    """The bound slug, or None when this deployment is multi-tenant.

    None is the historical behaviour and the default: nothing is bound unless a
    deployment declared `TENANCY=single` and the startup check passed.
    """
    return _bound_slug


def clear_single_tenant_binding() -> None:
    """Drop the binding. For tests, and for an app rebuilt in one process."""
    global _bound_slug, _bound_id
    with _lock:
        _bound_slug = None
        _bound_id = None
