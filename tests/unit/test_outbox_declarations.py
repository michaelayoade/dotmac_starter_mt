"""Modules declare the outbox types they emit; strict mode refuses the rest."""

from __future__ import annotations

import pytest
from dotmac_kernel.config import settings
from dotmac_kernel.delivery_dispatch import DISPATCH_EVENT_TYPE
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.models import Tenant
from dotmac_kernel.outbox_event_types import (
    KERNEL_EVENT_TYPES,
    OutboxEventTypeRegistry,
    UndeclaredOutboxEventTypeError,
)
from dotmac_kernel.settings_resolver import SETTING_CHANGED_EVENT
from sqlalchemy.orm import Session


def test_manifests_name_the_types_their_modules_emit() -> None:
    # Imported here: at module level these register every module's tables on
    # the shared metadata during collection, which breaks unrelated tests.
    from dotmac_approvals.contracts import EVENT_FOR_STATE
    from dotmac_approvals.manifest import module as approvals
    from dotmac_campaigns import service as campaigns_service
    from dotmac_campaigns.manifest import module as campaigns
    from dotmac_publishing.manifest import module as publishing
    from dotmac_referrals.manifest import module as referrals
    from dotmac_referrals.service import REWARD_REQUESTED_EVENT
    from dotmac_reseller_management.manifest import module as reseller
    from dotmac_reseller_management.service import STATUS_CHANGED_EVENT
    from dotmac_sales.manifest import module as sales
    from dotmac_sales.service import ACCEPTED_QUOTE_EVENT_V2

    assert set(approvals.outbox_event_types) == set(EVENT_FOR_STATE.values())
    assert set(campaigns.outbox_event_types) == {
        campaigns_service.DUE_EVENT_TYPE,
        campaigns_service.DELIVERY_EVENT_TYPE,
        campaigns_service.RESPONSE_EVENT_TYPE,
    }
    assert publishing.outbox_event_types == ("publishing.dispatch.v1",)
    assert referrals.outbox_event_types == (REWARD_REQUESTED_EVENT,)
    assert reseller.outbox_event_types == (STATUS_CHANGED_EVENT,)
    assert sales.outbox_event_types == (ACCEPTED_QUOTE_EVENT_V2,)
    OutboxEventTypeRegistry.from_manifests(
        [approvals, campaigns, publishing, referrals, reseller, sales]
    )


def test_kernel_types_match_their_emitters() -> None:
    assert KERNEL_EVENT_TYPES == {DISPATCH_EVENT_TYPE, SETTING_CHANGED_EVENT}


def test_strict_mode_refuses_an_undeclared_type(
    db: Session, tenant_row: Tenant, monkeypatch
) -> None:
    enqueue_event(db, tenant_id=tenant_row.id, event_type="nobody.declared.v1")
    monkeypatch.setattr(settings, "outbox_strict_event_types", True)
    enqueue_event(db, tenant_id=tenant_row.id, event_type=DISPATCH_EVENT_TYPE)
    with pytest.raises(UndeclaredOutboxEventTypeError):
        enqueue_event(db, tenant_id=tenant_row.id, event_type="nobody.declared.v1")
