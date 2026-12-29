"""A device of ours that does not come back is charged to a customer who pays
ahead: refused while no price is said, one invoice out of their money, never two,
and nothing when the press breaks off (D-2453). A customer who pays after use gets
a draft instead (test_device_charge_taken_back). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument, RatedObligation
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import NO_LINE_VERSION
from dotmac_pon_access.models import Ont
from dotmac_services import settings
from sqlalchemy import func, select

from app.example.device_charge import SOURCE_KIND
from tests.scenarios import journey
from tests.scenarios.first_device import ends_the_service
from tests.scenarios.journey import Held, broken_off
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHARGE, FINANCE, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _pay
from tests.scenarios.test_moves_house import _a_lent_device

_OPERATOR = ("network operator", "network_operator")
_CHARGER = of(CHARGE) | {
    "pon_access.customer_device.read",
    "pon_access.customer_device.charge",
}
_PRICE = Decimal("215.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _says(cast: Cast, held: Held, price: str) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        for spec, value in (
            (settings.DEVICE_CHARGED, "true"),
            (settings.DEVICE_CHARGE, price),
            (settings.DEVICE_CHARGE_CURRENCY, "NGN"),
            (settings.DEVICE_CHARGE_TAX, held.ids.get("tax_category", "none")),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)


def _billed(cast: Cast, device: UUID) -> list[tuple[str, str, Decimal]]:
    """(name, version, invoice total) of what billing holds for the device."""
    with cast.staff("finance", FINANCE) as ctx:
        rows = ctx.db.scalars(
            select(RatedObligation).where(
                RatedObligation.source_kind == SOURCE_KIND,
                RatedObligation.source_fact_id == str(device),
            )
        ).all()
        total = ctx.db.scalar(
            select(func.count())
            .select_from(BillingDocument)
            .where(BillingDocument.grand_total == _PRICE)
        )
        assert total == len(rows), "an invoice for each charge, and no other"
        return [(r.contract_line_ref, r.contract_version, _PRICE) for r in rows]


@pytest.mark.journey("J51")
def test_a_device_kept_is_charged_once_to_who_pays_ahead(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key, by_run=True)
    _a_lent_device(cast, held, f"{key}:device", service)
    held.ids["pay_amount"] = str(_PRICE)
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:device-money")
    _says(cast, held, "")
    ends_the_service(cast, held, key, service)
    device = UUID(held.ids["device"])

    def press(action: str, step: str, **values: str) -> None:
        said = _OPERATOR if action != "charge" else None
        with cast.acting(*said) if said else cast.staff("desk", _CHARGER) as ctx:
            journey.carry_out(
                ctx, Ont, action, device, key=f"{key}:{step}", values=values
            )

    press("take_off", "off", why="The customer left")
    press("not_coming_back", "lost", why="They kept it")
    # refused: no price is said and stock holds no cost
    with pytest.raises(ActionRefused):
        press("charge", "no-price")
    assert _billed(cast, device) == []

    def credit() -> Decimal:
        with cast.staff("finance", FINANCE) as ctx:
            return balance(ctx, held.ids["account:customer_credit"])

    _says(cast, held, str(_PRICE))
    before = credit()
    with broken_off(
        journey,
        "carry_out",
        lambda args, kwargs: args[2] == "charge",
        refused=(ActionRefused,),
    ):
        press("charge", "charge")
    ((name, version, _),) = _billed(cast, device)
    assert credit() == before + _PRICE, "not paid out of their money, once"
    assert name.startswith("money_flows.charge:") and str(device) in name
    assert version == NO_LINE_VERSION
    # the same form again, then a new press
    press("charge", "charge")
    with pytest.raises(ActionRefused):
        press("charge", "another")
    assert len(_billed(cast, device)) == 1, "charged twice"
    assert credit() == before + _PRICE
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "a prepaid debt"
