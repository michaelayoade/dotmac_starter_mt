"""The suppliers as a list another application reads through the integrator.

Only name, e-mail and phone, each under an id of this application. Bank details,
terms and accounts are never in it. E-mail and phone need a scope of their own.
A job keeps the list up to date from the supplier records.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any, Final

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_party import primary_contacts
from sqlalchemy import and_, func, select, true, update

from dotmac_payables import supplier_port
from dotmac_payables.models import SupplierShare
from dotmac_payables.records import SupplierOffer, SupplierTerms

RESOURCE: Final = "suppliers"
READ_SCOPE: Final = "payables.supplier_share.read"
CONTACT_SCOPE: Final = "payables.supplier_share.contacts"
_CONTACTS: Final = frozenset({"email", "phone"})
_FIELDS: Final = frozenset({"name"}) | _CONTACTS
#: What the job may change on a row that is there.
_KEPT: Final = ("name", "email", "phone")
_UNTOLD: Final = (
    "The supplier list can't be given just now: a supplier is matched to another "
    "application, and the connections between them aren't here"
)


def _said(row: Any) -> Mapping[str, Any]:
    return {"name": row.name, "email": row.email, "phone": row.phone}


def _theirs(db: Any, principal: Any) -> Any:
    """The suppliers matched to the application that asks, or ``None``."""
    matched = db.scalar(
        select(SupplierOffer.id)
        .where(
            SupplierOffer.tenant_id == principal.tenant_id,
            SupplierOffer.supplier.is_not(None),
        )
        .limit(1)
    )
    if matched is None:  # nothing to leave out: the integrator need not be there
        return None
    integrator = supplier_port.integrator()
    if integrator is None:
        # who must be left out can't be told: nothing is given, and why is said
        raise ConflictError(_UNTOLD, code="supplier_list_unavailable")
    theirs = integrator.reading_from(db, principal.tenant_id, principal.application)
    return (
        select(SupplierTerms.id)
        .join(
            SupplierOffer,
            and_(
                SupplierOffer.tenant_id == SupplierTerms.tenant_id,
                SupplierOffer.supplier == SupplierTerms.supplier,
            ),
        )
        .where(
            SupplierTerms.tenant_id == principal.tenant_id,
            SupplierOffer.installation_id.in_(theirs),
        )
    )


def _rows_for(db: Any, principal: Any) -> Any:
    """Everybody but the application a supplier was matched to: it has its own,
    and would take ours as new."""
    theirs = _theirs(db, principal)
    return true() if theirs is None else SupplierShare.id.not_in(theirs)


def touch(db: Any, tenant_id: Any, terms_id: Any) -> None:
    """A match ended: stamp the row anew, so that its application hears of it."""
    db.execute(
        update(SupplierShare)
        .where(SupplierShare.tenant_id == tenant_id, SupplierShare.id == terms_id)
        # a changed value, so that the database stamps its own time and version
        .values(updated_at=func.now())
    )


# The list another application reads. A job keeps it, and no page shows it.
existing(
    SupplierShare,
    kind(
        "supplier_share",
        "Supplier told to another application",
        read=READ_SCOPE,
        change=READ_SCOPE,
        lifecycle=none("kept by a job from the suppliers"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("A supplier is kept."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("payables.supplier_share",),
    ),
    private=("email", "phone"),
    name=text("Name", 200, uses=Use.LIST),
)

DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=SupplierShare,
    scopes=ResourceScopes(read=READ_SCOPE, contact_read=CONTACT_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a supplier is kept
    contact_fields=_CONTACTS,
    rows_for=_rows_for,
    left_out=_theirs,
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def refresh(db: Any, tenant_id: Any) -> int:
    """Bring the list up to the supplier records; how many there are."""
    found = db.execute(
        select(SupplierTerms.id, SupplierTerms.supplier, Party.display_name)
        .join(Party, Party.id == SupplierTerms.supplier)
        .where(SupplierTerms.tenant_id == tenant_id)
    ).all()
    contacts = primary_contacts(db, tenant_id, [row[1] for row in found])
    for terms_id, party_id, name in found:
        reach = contacts.get(party_id, {})
        now = SupplierShare(
            id=terms_id,
            tenant_id=tenant_id,
            name=name,
            email=reach.get("email"),
            phone=reach.get("phone"),
        )
        row = db.get(SupplierShare, terms_id)
        if row is None:
            db.add(now)
        # an unchanged row is not written, so the version stays
        elif any(getattr(row, n) != getattr(now, n) for n in _KEPT):
            db.merge(now)
    db.flush()
    return len(found)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"suppliers": refresh(db, scope.tenant_id)})


__all__ = ["CONTACT_SCOPE", "DECLARATION", "READ_SCOPE", "RESOURCE", "router"]
