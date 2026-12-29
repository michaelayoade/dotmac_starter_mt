"""A customer's first device given to their service by the press on the
device's page, and the end of that service, as the walks of installation and
equipment play them. Written new, not run."""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_kernel.action_preview import PreviewAsked, asking
from dotmac_kernel.list_action import run_action
from dotmac_pon_access.events import service_status
from dotmac_services.events import device_given, subscription_status
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions.models import SubscriptionContract

from tests.scenarios.journey import Held, act, carry_out, kind
from tests.scenarios.people import Cast
from tests.scenarios.relaying import relay

_OPERATOR = ("network operator", "network_operator")
_COMMERCIAL = ("commercial manager", "commercial_manager")


def gives(cast: Cast, held: Held, key: str, service: UUID, serial: str) -> None:
    """The operator presses "Give to a service" on the device (``held`` keeps it
    as "device"): shown whose service it is, then confirmed. The service shows
    the device afterwards."""
    values = {"service": str(service)}
    spec = kind("customer_device").kind.declared.spec
    record = held.ids["device"]
    # asked first, as the page asks: whose service it is
    with (
        pytest.raises(PreviewAsked) as asked,
        asking(""),
        cast.acting(*_OPERATOR) as ctx,
    ):
        seen = spec.version.read(ctx, record)
        run_action(ctx, spec, "give", record, values, seen, key=f"{key}:look")
    shown = asked.value.preview.worked
    assert shown is not None, "nothing is shown before the press"
    assert dict(shown.rows).get("Customer") not in (None, "-"), shown.rows
    # the press: asked and confirmed with its seal
    with cast.acting(*_OPERATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:give",
            "device",
            "customer_device",
            "give",
            values=values,
        )
    relay(cast, "pon_access.customer_device.given.v1", device_given)
    with cast.acting(*_OPERATOR) as ctx:
        row = ctx.db.get(ServiceInstance, service, populate_existing=True)
        assert row.device_ref == serial, "the service does not show its device"


def ends_the_service(cast: Cast, held: Held, key: str, service: UUID) -> None:
    """The subscription is ended; the service and then its device hear of it."""
    with cast.acting(*_COMMERCIAL) as ctx:
        carry_out(
            ctx,
            SubscriptionContract,
            "end",
            UUID(held.ids["subscription"]),
            key=f"{key}:end",
            reason="Leaving",
        )
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    cast.run_job("services", "run_services")
    with cast.acting(*_OPERATOR) as ctx:
        row = ctx.db.get(ServiceInstance, service, populate_existing=True)
        assert row.status.value == "terminated", row.status
    relay(cast, "services.service.status.v1", service_status)
