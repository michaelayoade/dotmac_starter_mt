"""The public plan sheet answers nothing while switched off."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import public_sheet, sold


def test_off_and_unknown_answer_the_same(monkeypatch) -> None:
    request = SimpleNamespace(state=SimpleNamespace(tenant=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(public_sheet, "resolve_value", lambda *a, **k: False)
    off = public_sheet.plan_sheet(request, "any", None)
    monkeypatch.setattr(public_sheet, "resolve_value", lambda *a, **k: True)
    monkeypatch.setattr(
        public_sheet,
        "open_plans",
        stand_in(public_sheet.open_plans, lambda *a, **k: []),
    )
    unknown = public_sheet.plan_sheet(request, "any", None)
    assert off.status_code == unknown.status_code == 404
    assert off.body == unknown.body


def _page(mode: str) -> str:
    """The sheet of a plan on sale, its rows as kept."""
    version = SimpleNamespace(
        id=uuid4(),
        pricing_mode=mode,
        setup_price=Decimal(5000),
        down_kbps=None,
        up_kbps=None,
    )
    price = SimpleNamespace(price_key="base", currency="NGN", amount=Decimal(20000))
    db = SimpleNamespace(
        scalar=lambda statement: version,
        scalars=lambda statement: SimpleNamespace(all=lambda: [price]),
    )
    plan = SimpleNamespace(tenant_id=uuid4(), id=uuid4(), name="Home", description="")
    page = public_sheet.sheet(db, plan, datetime.now(UTC))
    assert page is not None
    return page


@pytest.mark.parametrize(
    ("setting", "said"),
    [
        ("month:1", "NGN 20,000 a month<"),
        ("month:3", "NGN 20,000 every 3 months<"),
    ],
)
def test_the_price_says_how_often_it_is_paid(
    monkeypatch: pytest.MonkeyPatch, setting: str, said: str
) -> None:
    monkeypatch.setattr(sold, "_setting", stand_in(sold._setting, lambda *a: setting))
    page = _page("catalog_price")
    assert said in page and "Set-up, once" in page


def test_an_agreed_price_says_no_amount() -> None:
    page = _page("contract_price")
    assert "agreed with each customer" in page and "20,000" not in page
