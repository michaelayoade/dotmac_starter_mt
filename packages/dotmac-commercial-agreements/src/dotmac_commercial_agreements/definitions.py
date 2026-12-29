"""Signed agreements as a definition: the staff list, record page and API.

Signing is the only way one is made, and withdrawing the only change. Both
rights are declared by the module's manifest and held by nobody.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel import record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.dataset_query import among
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

# `signature` loads `signature_record`, which describes the record
from dotmac_commercial_agreements import contract_rules, signature
from dotmac_commercial_agreements.signature_models import SignedAgreement

__all__ = ["SIGNED", "wire"]

_NOT_NOW: Final = LocalizedText(
    "commercial_agreements.not_now", "This is not possible now"
)


def _of_customer(scope: Any, customer: str) -> Any:
    return select(SignedAgreement.id).where(
        SignedAgreement.tenant_id == scope.tenant_id,
        SignedAgreement.customer_ref == str(UUID(customer)),
    )


SIGNED: Final = resource(
    cast(Any, SignedAgreement),
    changes=False,
    refusals=(_NOT_NOW,),
    saved_filters=(among("customer", _of_customer),),
    filter_words=(
        FilterSpec(
            "customer",
            LocalizedText("commercial_agreements.filter.customer", "Customer"),
            common=False,
            record="customer",
        ),
    ),
)


def _withdraw(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    signed = ctx.db.get(SignedAgreement, record_id)
    if signed is not None and contract_rules.is_version(
        ctx.db, ctx.tenant_id, signed.order_ref
    ):
        # a signed contract ends by notice, never by taking the signature away
        raise ActionRefused(_NOT_NOW)
    try:
        signature.withdraw(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            agreement_id=record_id,
            reason=reason,
        )
    except signature.SignatureRefused:
        raise ActionRefused(_NOT_NOW) from None
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="commercial_agreement.signature_withdrawn",
        entity_type="signed_agreement",
        entity_id=str(record_id),
        details={"reason": reason},
    )
    return Answer(DONE, record_id, ctx.actor_id, datetime.now(UTC), "withdrawn")


def wire() -> None:
    """Called once the manifest that owns the list is made."""
    record_actions.carried_by(
        SignedAgreement, "withdraw", _withdraw, moves_value=False, inside=True
    )
