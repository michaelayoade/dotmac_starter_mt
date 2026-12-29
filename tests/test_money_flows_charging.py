"""What ``ask_for_charges`` refuses before anything is read or written."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.money import Currency, Money
from dotmac_money_flows import (
    ChargeV1,
    FundedChargeRefused,
    RatedChargeKeyV1,
    ask_for_charges,
    no_line_ref,
)

_CTX = SimpleNamespace(db=None, tenant_id=uuid4())


def _charge(**changes) -> ChargeV1:
    values = {
        "key": RatedChargeKeyV1("test", "recurring", "line-1:1", "1"),
        "billing_account_id": uuid4(),
        "kind": "service",
        "description": "Example service",
        "price": Money.of("100.00", Currency("NGN", 2)),
        "price_includes_tax": False,
        "tax_category": "standard",
        "due_at": datetime(2026, 6, 1, tzinfo=UTC),
        "starts_at": None,
        "ends_at": None,
        "service_ref": None,
        "contract_line_ref": "line-1",
        "contract_version": "1",
        "price_version_id": "price-1",
    }
    values.update(changes)
    return ChargeV1(**values)


@pytest.mark.parametrize(
    ("charges", "kind", "code"),
    [
        ([_charge(), _charge()], "job", "one_account_per_call"),
        ([_charge(tax_category=" ")], "job", "charge_invalid"),
        ([_charge(contract_line_ref="")], "job", "charge_invalid"),
        ([_charge(contract_line_ref="x" * 256)], "job", "charge_invalid"),
        ([_charge(contract_version="")], "job", "charge_invalid"),
        (
            [_charge(starts_at=datetime(2026, 6, 1, tzinfo=UTC))],
            "job",
            "charge_invalid",
        ),
    ],
)
def test_refused_before_anything_is_touched(charges, kind, code) -> None:
    with pytest.raises(FundedChargeRefused) as refused:
        ask_for_charges(_CTX, charges, Key(kind, "request-1"))
    assert refused.value.code == code


def test_a_form_without_a_signed_in_person_asks_nothing() -> None:
    nobody = SimpleNamespace(info={}, get=lambda *args: None)
    ctx = SimpleNamespace(db=nobody, tenant_id=uuid4(), actor_id=str(uuid4()))
    with pytest.raises(ForbiddenError):
        ask_for_charges(ctx, [_charge()], Key("form", "request-1"))


def test_a_charge_without_a_line_has_one_name_that_is_no_lines() -> None:
    """D-2453: the same each time it is asked, another for another charge, and
    never a contract's line, which is a UUID."""
    fact = str(uuid4())
    key = RatedChargeKeyV1("usage", "bought", fact, "1")
    name = no_line_ref(key)
    assert name == no_line_ref(RatedChargeKeyV1("usage", "bought", fact, "1"))
    assert name != no_line_ref(RatedChargeKeyV1("usage", "bought", fact, "2"))
    assert len(name) <= 255
    with pytest.raises(ValueError):
        UUID(name)
