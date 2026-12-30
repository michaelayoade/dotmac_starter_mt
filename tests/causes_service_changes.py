"""The causes of a change request's steps. What the services and plans modules
answer is answered here; each has its own test."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

from dotmac_customers.models import CustomerAccount
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World, arranged
from dotmac_service_changes import ports, requests
from dotmac_service_changes.models import (
    ServiceChangeRequest,
    ServiceChangeStatus,
    ServiceChangeType,
)

from tests.causes_kit import Recipe


def _customer(ctx: ListContext) -> UUID:
    row = CustomerAccount(
        tenant_id=ctx.tenant_id,
        account_number=f"KIT-{uuid.uuid4().hex[:8]}".upper(),
        display_name="Kit",
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def _request(
    ctx: ListContext,
    status: ServiceChangeStatus,
    kind: ServiceChangeType,
    **more: Any,
) -> ServiceChangeRequest:
    service = uuid.uuid4()
    record_id = uuid.uuid4()
    row = ServiceChangeRequest(
        id=record_id,
        tenant_id=ctx.tenant_id,
        subject_reference=str(service),
        confirmation_key=f"request:{record_id}",
        change_type=kind,
        status=status,
        customer_id=_customer(ctx),
        service_id=service,
        label="Kit",
        requested_at=datetime.now(UTC),
        **more,
    )
    with arranged(ServiceChangeRequest):
        ctx.db.add(row)
        ctx.db.flush()
    return row


@contextmanager
def _sides(services: Any, plans: Any = None) -> Iterator[None]:
    with (
        patch.object(ports, "services_side", lambda: services),
        patch.object(ports, "plans_side", lambda: plans),
    ):
        yield


def _replaced(world: World) -> str:
    """A customer's typed street waits for staff, who ask the request anew."""
    with world.context(world.organisation, frozenset()) as ctx:
        waiting = _request(
            ctx,
            ServiceChangeStatus.PENDING,
            ServiceChangeType.RELOCATION,
            price_said=requests.AWAITS.default,
        )
        services = SimpleNamespace(label_of=lambda *a: "Kit")
        with _sides(services):
            requests.ask(
                ctx,
                uuid.uuid4(),
                {
                    "customer_id": str(waiting.customer_id),
                    "service_id": str(waiting.service_id),
                    "proposed_address": "Kit",
                },
            )
        return str(waiting.id)


def _carried(cause: str) -> Callable[[World], str]:
    """An agreed change of plan whose day has come: carried out, or withdrawn
    because the service changed hands or the difference was not paid."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            row = _request(
                ctx,
                ServiceChangeStatus.APPROVED,
                ServiceChangeType.PLAN_CHANGE,
                requested_offer_reference="kit-plan",
                decided_at=datetime.now(UTC),
            )
            owner = uuid.uuid4() if cause == "holder_changed" else row.customer_id
            services = SimpleNamespace(
                owner_of=lambda *a: owner,
                held_because=lambda *a: "",
                free=lambda *a: None,
                subscription_of=lambda *a: uuid.uuid4(),
                label_of=lambda *a: "Kit",
            )
            plans = SimpleNamespace(
                lapsed=lambda *a: cause == "payment_lapsed",
                change=lambda *a, **k: "",
            )
            with _sides(services, plans):
                requests.carry(ctx.db, row, actor_ref=ctx.actor_id, now=ctx.now)
            ctx.db.flush()
            return str(row.id)

    return make


RECIPES: tuple[Recipe, ...] = (
    ("change_request", "cancel", "replaced", _replaced),
    ("change_request", "cancel", "holder_changed", _carried("holder_changed")),
    ("change_request", "cancel", "payment_lapsed", _carried("payment_lapsed")),
    ("change_request", "apply", "day_came", _carried("day_came")),
)
