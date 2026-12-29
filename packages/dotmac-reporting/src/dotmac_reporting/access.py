"""Who may see what: the account, the columns, the filters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_own_fields import with_own_fields
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.signed_in import SignedInPerson
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from dotmac_reporting.contracts import SourceColumn
from dotmac_reporting.datasets import Dataset, Viewer, find_dataset
from dotmac_reporting.errors import ReportingNotFound

SETTINGS_DOMAIN = SettingDomain("reporting")

#: Selects the ids of the tenant's working accounts.
AccountSource = Callable[[TenantScope], Select[tuple[UUID]]]


def _party_accounts(scope: TenantScope) -> Select[tuple[UUID]]:
    return select(Party.id).where(
        Party.tenant_id == scope.tenant_id, Party.is_active.is_(True)
    )


_accounts: AccountSource = _party_accounts


def install_account_source(source: AccountSource | None) -> None:
    """An app whose accounts are not parties says which accounts work. The
    ``person_id`` of a ``Viewer`` is then the signed-in account's id, and views,
    exports and their audit lines hold that. ``None``: accounts are parties."""
    global _accounts
    _accounts = source or _party_accounts


def accounts(scope: TenantScope) -> Select[tuple[UUID]]:
    """The ids of the tenant's working accounts."""
    return _accounts(scope)


def has_account(db: Session, scope: TenantScope, person_id: UUID) -> bool:
    found = accounts(scope).subquery()
    column = next(iter(found.c))
    return db.scalar(select(column).where(column == person_id)) is not None


def require_account(db: Session, scope: TenantScope, viewer: Viewer) -> None:
    """A removed account is refused at once, whatever permissions it still shows."""
    if not has_account(db, scope, viewer.person_id):
        raise ReportingNotFound("this account can no longer use reports")


def viewer_of(
    db: Session,
    tenant: Tenant,
    party: Party | SignedInPerson,
    audience: str = STAFF,
) -> Viewer:
    """A signed-in member of staff. Every right is asked when it is needed, by
    the decision the web's own guards use."""

    def holds(code: str) -> bool:
        try:
            return authorize_party(db, tenant=tenant, party=party, code=code)
        except UndeclaredPermissionError:
            return False

    ours = SimpleNamespace(db=db, tenant_id=tenant.id)
    return Viewer(
        party.id, holds, audience, shape=lambda data: with_own_fields(ours, data)
    )


def signed_in_viewer(
    db: Session, scope: TenantScope, person_id: UUID, audience: str
) -> Viewer | None:
    """Who this person is now as ``audience``, the one the work was asked in (the
    kernel's ``person_now``). ``None``: gone, switched off, held, no account
    there, or nobody can say."""
    tenant = db.get(Tenant, scope.tenant_id, populate_existing=True)
    person = person_now(db, scope.tenant_id, person_id, audience)
    if tenant is None or person is None:
        return None
    return viewer_of(db, tenant, person, audience)


def _may(viewer: Viewer, permission: str | None) -> bool:
    return permission is None or viewer.holds(permission)


def own_columns(dataset: Dataset, viewer: Viewer) -> dict[str, SourceColumn]:
    return {
        column.name: column
        for column in dataset.columns
        if _may(viewer, column.permission)
    }


def related_datasets(dataset: Dataset, viewer: Viewer):
    """The declared related records this person may read, with their columns."""
    own = own_columns(dataset, viewer)
    for link in dataset.related:
        target = find_dataset(link.dataset, viewer)
        if (
            target is None
            or target.key is None
            or link.via not in own
            or not viewer.holds(target.permission)
        ):
            continue
        theirs = own_columns(target, viewer)
        columns = [theirs[name] for name in link.columns if name in theirs]
        if columns:
            yield link, target, columns


def offered_columns(dataset: Dataset, viewer: Viewer) -> dict[str, SourceColumn]:
    """Every column this person may export: the dataset's own and related ones."""
    offered = own_columns(dataset, viewer)
    for link, _, columns in related_datasets(dataset, viewer):
        for column in columns:
            name = f"{link.name}.{column.name}"
            label = column.label or column.name.replace("_", " ")
            offered[name] = replace(
                column, name=name, label=f"{link.label} {label}", label_id=""
            )
    return offered


def may_filter(dataset: Dataset, viewer: Viewer, name: str) -> bool:
    return all(viewer.holds(right) for right in dataset.filter_rights(name))


__all__ = [
    "SETTINGS_DOMAIN",
    "accounts",
    "has_account",
    "signed_in_viewer",
    "viewer_of",
    "install_account_source",
    "may_filter",
    "offered_columns",
    "own_columns",
    "related_datasets",
    "require_account",
]
