"""A contract version signed by somebody without a sign-in, by a one-time link.

The code goes to the customer's own confirmed address. The visitor reads the
version's text, which never changes, types their name and presses; the version
keeps the name and the moment. Only the newest version of an open contract
shows, and it is signed once. Nobody is signed in and no right is given.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    make_link,
)
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.record_actions import ShownOnce, give
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_commercial_agreements.contract_models import (
    ContractVersion,
    CustomerContract,
)
from dotmac_commercial_agreements.contract_rules import (
    OPEN,
    NoLongerWaiting,
    mark_signed,
)
from dotmac_commercial_agreements.ports import SIGN_ADDRESS

PURPOSE: Final = "commercial_agreements.contract_sign"
_RIGHT: Final = "commercial_agreements.contract.change"


_SIGNED: Final = T("commercial_agreements.contract_link.signed", "Signed. Thank you.")
_GONE: Final = T(
    "commercial_agreements.contract_link.gone", "This can no longer be signed."
)
_NAME: Final = T("commercial_agreements.contract_link.name", "Type your full name.")
NO_ADDRESS: Final = ADDRESS_NOT_SET
SWITCHED_OFF: Final = T(
    "commercial_agreements.contract_link.switched_off",
    "The signing link is switched off under 'What people outside can do'.",
)
NOT_MADE: Final = T(
    "commercial_agreements.contract_link.not_made",
    "No link can be made: the version must be the newest, unsigned, of an open "
    "contract, and the customer must have confirmed an e-mail address.",
)


def _waiting(
    db: Session, tenant_id: UUID, version_id: UUID
) -> tuple[ContractVersion, CustomerContract] | None:
    version = db.get(ContractVersion, version_id)
    if (
        version is None
        or version.tenant_id != tenant_id
        or version.signed_at is not None
    ):
        return None
    contract = db.get(CustomerContract, version.contract_id)
    if (
        contract is None
        or contract.tenant_id != tenant_id
        or contract.status not in OPEN
    ):
        return None
    newest = db.scalar(
        select(func.max(ContractVersion.version)).where(
            ContractVersion.tenant_id == tenant_id,
            ContractVersion.contract_id == contract.id,
        )
    )
    return (version, contract) if version.version == newest else None


def _show(db: Session, tenant_id: UUID, version_id: UUID) -> Mapping[str, Any] | None:
    found = _waiting(db, tenant_id, version_id)
    if found is None:
        return None
    return {"version": found[0].version, "body": found[0].body}


def _address(db: Session, tenant_id: UUID, version_id: UUID) -> HeldAddress | None:
    found = _waiting(db, tenant_id, version_id)
    if found is None or not SIGN_ADDRESS or found[1].customer_id is None:
        return None
    return SIGN_ADDRESS[0](db, tenant_id, found[1].customer_id)


def _sign(
    db: Session, tenant_id: UUID, version_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    name = given.get("name", "").strip()
    if not name:
        raise LinkRefused(_NAME)
    set_audit_actor(
        db,
        actor_type="system",
        actor_label="Signing link",
        tenant_id=tenant_id,
    )
    try:
        mark_signed(db, tenant_id, version_id, name, datetime.now(UTC))
    except NoLongerWaiting:
        raise LinkRefused(_GONE) from None
    return LinkDone(_SIGNED)


SIGN: Final = LinkPurpose(
    code=PURPOSE,
    title=T("commercial_agreements.contract_link.title", "Contract to sign"),
    right=_RIGHT,
    kind="contract_version",
    fields=("version", "body"),
    show=_show,
    address_of=_address,
    act=LinkAct(
        T("commercial_agreements.contract_link.press", "I agree and sign"),
        _sign,
        fields=(
            (
                "name",
                T("commercial_agreements.contract_link.your_name", "Your full name"),
                "text",
            ),
        ),
    ),
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A signing link for this version, shown once to who made it."""
    base = app_address(ctx.db, ctx.tenant_id)
    if not base:
        raise ActionRefused(NO_ADDRESS)
    if not link_open(ctx.db, ctx.tenant_id, SIGN):
        raise ActionRefused(SWITCHED_OFF)
    if _address(ctx.db, ctx.tenant_id, record_id) is None:
        raise ActionRefused(NOT_MADE)

    def shown() -> ShownOnce:
        try:
            path = make_link(
                ctx.db,
                tenant_id=ctx.tenant_id,
                purpose=PURPOSE,
                record_id=record_id,
                by=ctx.actor.id,
            )
        except LinkError:
            raise ActionRefused(NOT_MADE) from None
        return ShownOnce("Signing link", base + path)

    give("signing_link", shown)


__all__ = [
    "NOT_MADE",
    "NO_ADDRESS",
    "PURPOSE",
    "SIGN",
    "SIGN_ADDRESS",
    "SWITCHED_OFF",
    "make",
]
