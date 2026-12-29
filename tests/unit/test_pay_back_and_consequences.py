"""The consequence road's gate, and the pay-back request's own rules. No
database."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import commands as road
from dotmac_kernel import settings_resolver
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import pay_back

NOW = datetime(2026, 6, 1, tzinfo=UTC)


def _command(consequence=lambda *_: True):
    return SimpleNamespace(name="billing.pay_back.ask", consequence=consequence)


def test_a_command_follows_only_inside_a_then_that_names_it() -> None:
    assert road._follows(_command(), "user") is None
    outer = road.Because("sales", "sales.order_payment.give_back", uuid4())
    token = road._because.set((outer, ("billing.pay_back.ask",)))
    try:
        assert road._follows(_command(), "user") is outer
        assert road._follows(_command(), "api_key") is None
        assert road._follows(_command(consequence=None), "user") is None
        other = SimpleNamespace(name="billing.pay_back.paid", consequence=lambda: True)
        assert road._follows(other, "user") is None
    finally:
        road._because.reset(token)


@pytest.mark.parametrize(
    "consequences",
    [
        {"sales.not_mine": ("billing.pay_back.ask",)},
        {"sales.go": ("banking.payment.make",)},
    ],
)
def test_a_module_names_only_its_own_command_and_reached_ones(consequences) -> None:
    with pytest.raises(ModuleRegistryError):
        ModuleManifest(
            code="sales",
            version="0.1.0",
            dependencies=("billing",),
            commands=("sales.go",),
            consequences=consequences,
        )


def _ctx(actor="typist"):
    return SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None),
        tenant_id=uuid4(),
        actor_id=actor,
        now=NOW,
    )


def _row(**over):
    return SimpleNamespace(
        asked_by="asker",
        account_set_by="typist",
        approved_by=None,
        approved_at=None,
        **over,
    )


class _PastTheSwitch(Exception):
    pass


@pytest.mark.parametrize("on", [False, True])
def test_order_money_is_asked_back_only_while_the_switch_is_on(
    monkeypatch, on
) -> None:
    # offered, as the variant with its page does; else it is refused unread
    monkeypatch.setitem(
        settings_resolver._REGISTRY,
        (pay_back.ON.domain, pay_back.ON.key),
        pay_back.ON,
    )
    read = []

    def switch(_db, _tenant_id, spec):
        read.append(spec)
        return on

    def looks_for_the_request(*_):
        raise _PastTheSwitch

    monkeypatch.setattr(
        pay_back, "_setting_of", stand_in(pay_back._setting_of, switch)
    )
    ctx = _ctx()
    ctx.db.get = looks_for_the_request
    with pytest.raises(_PastTheSwitch if on else ActionRefused) as caught:
        pay_back.ask_for_order(
            ctx, uuid4(), None, "why", "key", of_order=("sales", "order", "1")
        )
    assert read == [pay_back.ON]
    if not on:
        assert caught.value.reason == pay_back._OFF.message_id


@pytest.mark.parametrize("may_not", [False, True])
def test_whoever_typed_the_account_approves_unless_the_setting_says_no(
    monkeypatch, may_not
) -> None:
    row = _row()
    monkeypatch.setattr(pay_back, "_open", stand_in(pay_back._open, lambda *_: row))
    monkeypatch.setattr(
        pay_back, "_setting_of", stand_in(pay_back._setting_of, lambda *_: may_not)
    )
    if may_not:
        with pytest.raises(ActionRefused):
            pay_back._approve(_ctx(), uuid4(), {})
        assert row.approved_at is None
    else:
        pay_back._approve(_ctx(), uuid4(), {})
        assert row.approved_by == "typist"


def test_a_returned_payment_needs_its_account_and_approval_again() -> None:
    row = SimpleNamespace(
        number_secret_sealed="x",
        bank_code="000",
        number_end="0000",
        account_set_by="a",
        approved_by="b",
        approved_at=NOW,
        name_confirmed_by="c",
        name_confirmed_why="d",
    )
    pay_back._forget_account(row)
    assert row.number_secret_sealed is None and row.number_end == ""
    assert row.approved_at is None and row.account_set_by is None


@pytest.mark.parametrize(
    ("bounced", "sent", "said"),
    [
        (None, None, "To be paid back"),
        (NOW, None, "stop"),
        (NOW, NOW, "the customer owes"),
    ],
)
def test_what_still_stands_says_who_owes(bounced, sent, said) -> None:
    row = SimpleNamespace(
        bounced_at=bounced,
        sent_on=sent,
        amount=30,
        currency="NGN",
    )
    assert said in pay_back._stands(row, Decimal(30))
