# ruff: noqa: F811 - the imported fixture is the argument
"""A move with a fee agreed at the moment its service is handed to another
system (D-1295): whichever is pressed second waits, then sees the first. With a
real database, by what the pages offer. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_customers import points
from dotmac_customers.addresses import AddressValues, add_address
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_service_changes import requests
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.settings import MOVE_CURRENCY, MOVE_FEE, MOVE_TAX
from dotmac_subscriptions import handover
from dotmac_subscriptions.handover import Said, say
from dotmac_subscriptions.settings import HANDOVER_ALLOWED
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    CHANGES,
    OFFICE,
    OPEN_ACCOUNT,
    OPEN_CUSTOMER,
    PLACES,
    SETUP,
    of,
)
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _account, _customer
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)
from tests.test_subscription_handover_walks import (
    SAYS,
    cast,  # noqa: F401  (fixture)
)

_AWAY = Said("elsewhere", "moved to the other system")
#: The take-over calls open requests off under their own right.
_TAKES_OVER = of(OFFICE, ("subscriptions.subscription.take_over",)) | CHANGES


def _asked_move(cast: Cast) -> tuple[UUID, UUID, str]:
    """A paid service, a move fee set, handing over on, and a move asked."""
    held = Held()
    key = f"fee:{held.run}"
    service = paying_customer(cast, held, key)
    with cast.staff("settings", SAYS) as ctx:
        for spec, value in (
            (HANDOVER_ALLOWED, True),
            (MOVE_FEE, "5.00"),
            (MOVE_CURRENCY, "NGN"),
            (MOVE_TAX, held.ids.get("tax_category", "none")),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
    with cast.staff("places", PLACES) as ctx:
        make(
            ctx,
            held,
            f"{key}:area",
            "area",
            "place",
            given={"name": f"Made-up area {held.run[:6]}", "level": "area"},
        )
    with cast.staff("desk", OFFICE | CHANGES) as ctx:
        held.ids["new"] = str(
            add_address(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor=UUID(ctx.actor_id),
                account_id=UUID(held.ids["customer"]),
                use_code=sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
                values=AddressValues(UUID(held.ids["area"]), "2 New Road"),
            ).id
        )
    with cast.staff("desk", CHANGES) as ctx:
        make(
            ctx,
            held,
            f"{key}:change",
            "change",
            "change_request",
            given={
                "customer_id": held.ids["customer"],
                "service_said": str(service),
                "requested_offer_reference": "",
                "new_address": held.ids["new"],
                "served_site": "",
            },
        )
    change = UUID(held.ids["change"])
    with cast.staff("desk", CHANGES) as ctx:
        price = ctx.db.get(ServiceChangeRequest, change).price_said
    assert "NGN 5.00" in price
    return UUID(held.ids["subscription"]), change, price


def _agree(ctx, change: UUID, price: str, key: str) -> None:
    carry_out(
        ctx,
        ServiceChangeRequest,
        "confirm",
        change,
        key=key,
        values={"agreed": price},
    )


def _waited(error: BaseException) -> bool:
    """The refusal of a lock held too long, as the page or the database says it."""
    return getattr(error, "code", "") == "busy" or "lock timeout" in str(error)


def test_a_handover_waits_for_an_agreement(cast: Cast) -> None:
    subscription, change, price = _asked_move(cast)
    with cast.staff("desk", CHANGES) as first:
        _agree(first, change, price, f"agree:{change}")  # not saved yet
        with (
            pytest.raises((ConflictError, OperationalError)) as waited,
            cast.staff("second desk", SAYS) as other,
        ):
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            say(other, subscription, _AWAY)
        assert _waited(waited.value)
    # saved: the agreed move holds the handover
    with cast.staff("second desk", SAYS) as other:
        with pytest.raises(ActionRefused) as refused:
            say(other, subscription, _AWAY)
        assert refused.value.word == handover.UNDER_WAY


def test_an_agreement_waits_for_a_handover(cast: Cast) -> None:
    subscription, change, price = _asked_move(cast)
    with cast.staff("desk", SAYS) as first:
        assert say(first, subscription, _AWAY)  # not saved yet
        with (
            pytest.raises((ConflictError, OperationalError)) as waited,
            cast.staff("second desk", CHANGES) as other,
        ):
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            _agree(other, change, price, f"agree:{change}")
        assert _waited(waited.value)
    # saved: the price with a fee no longer stands, and no fee is kept
    with cast.staff("second desk", CHANGES) as other:
        with pytest.raises(ActionRefused) as refused:
            _agree(other, change, price, f"agree-again:{change}")
        assert refused.value.word == requests.PRICE_MOVED
        assert other.db.get(ServiceChangeRequest, change).move_fee is None


def _take_over_ready(cast: Cast, subscription: UUID) -> Held:
    """Another customer with an account, and taking over switched on."""
    other, held = Held(), Held()
    key = f"over:{other.run}"
    for name, rights, step in (
        ("customer", OPEN_CUSTOMER, _customer),
        ("account", OPEN_ACCOUNT, _account),
    ):
        with cast.staff(f"walk {name}", frozenset(rights)) as ctx:
            step(ctx, other, f"{key}:{name}")
    with cast.staff("settings", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("subscriptions"),
            "take_over.allowed",
            "true",
            tenant_id=ctx.tenant_id,
        )
    held.ids["subscription"] = str(subscription)
    held.ids["new_customer"] = other.ids["customer"]
    return held


def _take_over(ctx, held: Held, key: str) -> None:
    act(
        ctx,
        held,
        key,
        "subscription",
        "subscription",
        "take_over",
        values={"new_customer": held.ids["new_customer"], "why": "Sold the shop"},
    )


def test_an_agreement_waits_for_a_take_over(cast: Cast) -> None:
    """D-1319: one order, so one waits and neither is stopped by the database."""
    subscription, change, price = _asked_move(cast)
    held = _take_over_ready(cast, subscription)
    with cast.staff("desk", _TAKES_OVER) as first:
        _take_over(first, held, f"over:{change}")  # not saved yet
        with (
            pytest.raises((ConflictError, OperationalError)) as waited,
            cast.staff("second desk", CHANGES) as other,
        ):
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            _agree(other, change, price, f"agree:{change}")
        assert _waited(waited.value)
    # saved: the take-over called the request off
    with cast.staff("second desk", CHANGES) as other:
        with pytest.raises(ActionRefused) as refused:
            _agree(other, change, price, f"agree-again:{change}")
        assert refused.value.word == "not_applicable"


def test_a_take_over_waits_for_an_agreement(cast: Cast) -> None:
    subscription, change, price = _asked_move(cast)
    held = _take_over_ready(cast, subscription)
    with cast.staff("desk", CHANGES) as first:
        _agree(first, change, price, f"agree:{change}")  # not saved yet
        with (
            pytest.raises((ConflictError, OperationalError)) as waited,
            cast.staff("second desk", _TAKES_OVER) as other,
        ):
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            _take_over(other, held, f"over:{change}")
        assert _waited(waited.value)
    with cast.staff("second desk", _TAKES_OVER) as other:
        _take_over(other, held, f"over-again:{change}")
    with cast.staff("desk", CHANGES) as ctx:
        row = ctx.db.get(ServiceChangeRequest, change)
        assert row.status.value == "CANCELLED"
