"""D-1549: an order from a lead without a person can get its customer. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_sales import definitions, service


def test_an_order_is_waiting_also_without_a_person() -> None:
    assert "party_id" not in str(definitions._waiting(None, uuid4()))


@pytest.mark.parametrize(
    ("party", "chosen", "opened"),
    [(None, None, None), (None, uuid4(), 0), (uuid4(), None, 1)],
)
def test_say_who(
    monkeypatch: pytest.MonkeyPatch, party: Any, chosen: Any, opened: int | None
) -> None:
    order = SimpleNamespace(
        lead_id=uuid4(),
        quote_id=uuid4(),
        customer_ref=None,
        currency="NGN",
        status="confirmed",
    )
    lead = SimpleNamespace(party_id=party)
    made, sent = uuid4(), []
    accounts: list[Any] = []
    monkeypatch.setattr(
        definitions,
        "_own",
        lambda ctx, model, key: lead,
    )
    monkeypatch.setattr(definitions, "_own_account", lambda ctx, key: key)
    monkeypatch.setattr(
        service,
        "KernelCustomers",
        lambda: SimpleNamespace(
            customer_for=lambda *a, **k: accounts.append(k["party_id"]) or made
        ),
    )
    monkeypatch.setattr(service, "keep_source", lambda *a: None)
    monkeypatch.setattr(service, "carry_address", lambda *a: None)
    monkeypatch.setattr(service, "deliver", lambda *a, **k: sent.append(a[1]))
    for name in ("OPEN_ACCOUNT", "CUSTOMER_NAMED"):
        monkeypatch.setattr(definitions, name, [])
    monkeypatch.setattr(definitions, "_sold_to", lambda: [])
    db = SimpleNamespace(scalar=lambda _q: order, flush=lambda: None)
    ctx: Any = SimpleNamespace(
        db=db, tenant_id=uuid4(), actor=SimpleNamespace(id=uuid4()), now=None
    )
    values = {"customer": str(chosen) if chosen else ""}
    if opened is None:
        with pytest.raises(definitions.ActionRefused) as refused:
            definitions._say_who(ctx, uuid4(), values)
        assert refused.value.word == definitions._CHOOSE
        assert order.customer_ref is None and not sent
        return
    definitions._say_who(ctx, uuid4(), values)
    assert len(accounts) == opened
    assert order.customer_ref == (chosen or made)
    assert sent == [order]  # a confirmed order's lines go on
