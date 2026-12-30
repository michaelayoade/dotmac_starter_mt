"""Signing an agreement and taking the signature back are written in the change
history by the manifest that has the signing pages: an undeclared name is refused
and the press rolls back."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_commercial_agreements.screens import module
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Tenant
from sqlalchemy.orm import Session


@pytest.mark.parametrize(
    ("action", "word"),
    [
        ("commercial_agreement.signed", "Signed"),
        ("commercial_agreement.signature_withdrawn", "Withdrawn"),
    ],
)
def test_the_history_takes_and_words_it(
    db: Session, tenant_row: Tenant, action: str, word: str
) -> None:
    # this module's own declarations, nobody else's
    install_audit_actions(AuditActionRegistry.from_manifests([module]))

    written = write_audit_event(
        db,
        tenant_id=tenant_row.id,
        actor_type="user",
        actor_id=str(uuid4()),
        action=action,
        entity_type="signed_agreement",
        entity_id=str(uuid4()),
    )

    assert written.action == action
    assert (f"audit.{action}", word) in {
        (text.message_id, text.default) for text in module.words
    }
