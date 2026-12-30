"""Leads and reviews hold people's names and words. Once one is handled, its
content goes after the days the organisation chooses; the fact that it arrived
stays, so a repeat is still known."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)

from dotmac_integration.copying import SUMMARY_CAPABILITY
from dotmac_integration.operations import record_operation
from dotmac_integration.planes import bindings, receipts
from dotmac_integration.reads import LEAD_EVENT, REVIEW_EVENT
from dotmac_integration.retention import (
    RetentionPolicy,
    RetentionRefused,
    is_redacted,
    purge_expired_payloads,
    redact_receipt,
)

ERASE_RECEIVED_AFTER: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="received.erase_after_days",
    value_type=SettingValueType("integer"),
    default=0,
    label="Erase handled leads and reviews after (days)",
    description="Erases what people wrote in handled ones. 0 keeps it.",
    min_value=0,
    max_value=3650,
)
CLEAR_CONTENT_AFTER: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="content.clear_after_days",
    value_type=SettingValueType("integer"),
    default=0,
    label="Clear the content of finished events after (days)",
    description=(
        "Clears what arrived once it was taken in; copied lists of another "
        "application are left. 0 keeps it."
    ),
    min_value=0,
    max_value=3650,
)
register_specs([ERASE_RECEIVED_AFTER, CLEAR_CONTENT_AFTER])


def clear_old_events(db: Any, tenant_id: UUID) -> int:
    """One batch of old event content. Held receipts stay."""
    days = resolve(db, CLEAR_CONTENT_AFTER, tenant_id=tenant_id)
    if not days:
        return 0
    bound = bindings(tenant_id)
    # a copied list is compared against what was taken in: it keeps its content
    lists = sa.select(bound.installation_id).where(
        bound.tenant_id == tenant_id, bound.capability_id == SUMMARY_CAPABILITY
    )
    return purge_expired_payloads(
        db,
        policy=RetentionPolicy(
            payload_retention_days=days,
            replay_evidence_retention_days=max(days + 1, 3650),
            legal_policy_owner="the organisation's setting",
        ),
        tenant_id=tenant_id,
        only=(receipts(tenant_id).installation_id.not_in(lists),),
    ).redacted


def erase_received(db: Any, tenant_id: UUID) -> int:
    if removal_held(db, tenant_id):  # a legal hold
        return 0
    days = resolve(db, ERASE_RECEIVED_AFTER, tenant_id=tenant_id)
    if not days:
        return 0
    now = datetime.now(UTC)
    inbox = receipts(tenant_id)
    due = db.scalars(
        sa.select(inbox)
        .where(
            inbox.tenant_id == tenant_id,
            inbox.event_type.in_((LEAD_EVENT, REVIEW_EVENT)),
            inbox.state == "processed",
            inbox.received_at < now - timedelta(days=days),
            inbox.payload_json.is_not(None),
            inbox.payload_json["__dotmac_redacted__"].as_string().is_(None),
        )
        .order_by(inbox.received_at)
        .limit(500)
    ).all()
    policy = RetentionPolicy(
        payload_retention_days=days,
        # removing the arrival itself is another sweep's decision
        replay_evidence_retention_days=max(days + 1, 3650),
        legal_policy_owner="the organisation's setting",
    )
    erased = 0
    for receipt in due:
        if is_redacted(receipt):
            continue
        try:
            redact_receipt(db, receipt, policy=policy, now=now)
        except RetentionRefused:  # held, or too young for the database: stays
            continue
        erased += 1
    if erased:
        record_operation(
            db,
            action="retention.payloads.redacted",
            entity_type="inbox_receipt",
            tenant_id=tenant_id,
            details={"redacted": erased, "retention_days": days},
        )
    return erased
