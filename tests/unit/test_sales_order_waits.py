"""An order waits for its payment (not run)."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import paid, service
from dotmac_sales.settings import ORDER_PAY_PERCENT


def test_all_of_it_is_the_start() -> None:
    assert ORDER_PAY_PERCENT.default == 100


def test_a_part_is_rounded_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paid, "resolve", lambda *a, **k: 33)
    monkeypatch.setattr(paid, "PAYS_AFTERWARDS", [])
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal("0")])
    monkeypatch.setattr(paid, "left_total", lambda order: Decimal("10.00"))
    assert paid.required(None, SimpleNamespace(tenant_id=None)) == Decimal("3.30")


def test_a_payment_told_twice_is_kept_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_sales import billed

    added: list[object] = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    monkeypatch.setattr(billed, "_order", lambda *a: SimpleNamespace())
    monkeypatch.setattr(billed, "_deposit_of", lambda *a: bool(added))
    amount = SimpleNamespace(amount=Decimal("5"), currency=SimpleNamespace(code="NGN"))
    for _ in range(2):
        billed._link_paid(db, uuid4(), uuid4(), UUID(int=1), amount)
    assert len(added) == 1


def test_a_customer_billed_afterwards_waits_for_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paid, "resolve", lambda *a, **k: 100)
    monkeypatch.setattr(paid, "left_total", lambda order: Decimal("10.00"))
    monkeypatch.setattr(paid, "PAYS_AFTERWARDS", [lambda *a: True])
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal("0")])
    assert paid.required(None, SimpleNamespace(tenant_id=None)) == Decimal("0.00")


def test_without_billing_nothing_is_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paid, "MONEY_HELD", [])
    assert paid.required(None, SimpleNamespace()) == Decimal("0.00")


def _confirmed(**more: object) -> SimpleNamespace:
    values = {"status": "confirmed", "held_by": None, "unpaid_by_choice": None}
    return SimpleNamespace(tenant_id=None, id=None, **{**values, **more})


@pytest.mark.parametrize(
    ("chosen", "before", "invoiced", "held"),
    [
        (None, True, False, True),
        # confirmed without payment by a person
        (True, True, False, False),
        # confirmed on a part: it never had the amount
        (None, False, False, False),
        (None, True, True, False),
    ],
)
def test_only_an_order_that_had_the_amount_waits_again(
    monkeypatch: pytest.MonkeyPatch,
    chosen: bool | None,
    before: bool,
    invoiced: bool,
    held: bool,
) -> None:
    monkeypatch.setattr(paid, "in_hand", lambda *a: Decimal("40"))
    monkeypatch.setattr(paid, "required", lambda *a: Decimal("100"))
    monkeypatch.setattr(paid, "_reached_before", lambda *a: before)
    monkeypatch.setattr(paid, "INVOICED", [lambda *a: invoiced])
    monkeypatch.setattr(paid, "HELD_TOLD", [])
    monkeypatch.setattr(paid, "TAKEN_BACK_TOLD", [])
    monkeypatch.setattr(paid, "hold_lines", lambda *a: None)
    monkeypatch.setattr(paid, "carry_out", lambda *a, **k: None)
    db = SimpleNamespace(flush=lambda: None)
    order = _confirmed(unpaid_by_choice=chosen)
    assert paid._hold(db, None, order, UUID(int=2)) is held
    assert order.held_by == UUID(int=2)


@pytest.mark.parametrize(
    ("pending", "customer", "told", "released"),
    [(True, 1, 1, 0), (True, None, 0, 0), (False, 1, 0, 1)],
)
def test_lines_never_told_are_told_after_a_hold(
    monkeypatch: pytest.MonkeyPatch,
    pending: bool,
    customer: int | None,
    told: int,
    released: int,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        service, "stage_lines_sold", lambda *a, **k: calls.append("told")
    )
    monkeypatch.setattr(service, "release_lines", lambda *a: calls.append("released"))
    monkeypatch.setattr(service, "NOT_DELIVERABLE", [])
    order = SimpleNamespace(held_by=1, lines_pending=pending, customer_ref=customer)
    service.deliver(None, order, None, now=None)
    assert (calls.count("told"), calls.count("released")) == (told, released)


@pytest.mark.parametrize(
    ("step", "rows", "received", "owing"),
    [
        # an order of 100, all due in advance; "received" is billing's answer
        ("nothing", "0", "0", "100"),
        ("deposit of 40, set aside", "40", "40", "60"),
        ("the 40 put on the invoice", "40", "40", "60"),
        ("the rest paid straight on the invoice", "40", "100", "0"),
        ("all paid straight on the invoice", "0", "100", "0"),
        ("booked and not yet told", "0", "40", "60"),
        ("credited after payment, 30 given back", "70", "70", "30"),
        ("the 40 bounced and was told", "0", "0", "100"),
    ],
)
def test_what_is_owed_at_each_step(
    monkeypatch: pytest.MonkeyPatch, step: str, rows: str, received: str, owing: str
) -> None:
    monkeypatch.setattr(paid, "deposited", lambda *a: Decimal(rows))
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal(received)])
    have = paid.in_hand(None, SimpleNamespace(tenant_id=None))
    assert max(Decimal("100") - have, Decimal("0")) == Decimal(owing), step


def test_a_shared_invoice_is_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paid, "deposited", lambda *a: Decimal("40"))
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: None])
    order = SimpleNamespace(tenant_id=None, held_by=None)
    assert paid.unknown(None, order)
    assert paid.in_hand(None, order) == Decimal("40")
    assert not paid._nothing_in(None, order)


def test_money_is_asked_by_the_order_and_its_lines() -> None:
    from dotmac_sales.billed import sale

    order = SimpleNamespace(id=1, lines=[SimpleNamespace(id=2), SimpleNamespace(id=3)])
    assert sale(order) == ("sales", "1", ["2", "3"])


@pytest.mark.parametrize(("coming", "may_end"), [(True, False), (False, True)])
def test_an_order_with_money_on_its_way_does_not_end(
    monkeypatch: pytest.MonkeyPatch, coming: bool, may_end: bool
) -> None:
    monkeypatch.setattr(paid, "deposited", lambda *a: Decimal("0"))
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal("0")])
    monkeypatch.setattr(paid, "MONEY_COMING", [lambda *a: coming])
    monkeypatch.setattr(paid, "not_served", lambda *a: False)
    monkeypatch.setattr(paid, "CANNOT_BE_PAID", [])
    order = SimpleNamespace(tenant_id=None, held_by=None, customer_ref=1)
    assert paid._nothing_in(None, order) is may_end


@pytest.mark.parametrize(
    ("customer", "served", "accounts_wrong", "may_end"),
    [
        (1, True, False, True),
        (None, True, False, False),
        (1, False, False, False),
        (1, True, True, False),
    ],
)
def test_an_order_nobody_could_pay_does_not_end(
    monkeypatch: pytest.MonkeyPatch,
    customer: int | None,
    served: bool,
    accounts_wrong: bool,
    may_end: bool,
) -> None:
    monkeypatch.setattr(paid, "deposited", lambda *a: Decimal("0"))
    monkeypatch.setattr(paid, "MONEY_HELD", [lambda *a: Decimal("0")])
    monkeypatch.setattr(paid, "MONEY_COMING", [])
    monkeypatch.setattr(paid, "not_served", lambda *a: not served)
    monkeypatch.setattr(paid, "CANNOT_BE_PAID", [lambda *a: accounts_wrong])
    order = SimpleNamespace(tenant_id=None, held_by=None, customer_ref=customer)
    assert paid._nothing_in(None, order) is may_end


def test_lines_are_not_handed_over_where_it_cannot_be_served_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        service, "stage_lines_sold", lambda *a, **k: calls.append("told")
    )
    monkeypatch.setattr(service, "NOT_DELIVERABLE", [lambda *a: True])
    order = SimpleNamespace(held_by=None, lines_pending=True, customer_ref=1)
    service.deliver(None, order, None, now=None)
    assert calls == []


@pytest.mark.parametrize("fails", [True, False])
def test_nothing_is_handed_over_when_paid_was_not_done(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    def step(*a: object, **k: object) -> None:
        if fails:
            raise ValueError("something is missing")

    handed: list[int] = []
    monkeypatch.setattr(paid, "in_hand", lambda *a: Decimal("100"))
    monkeypatch.setattr(paid, "required", lambda *a: Decimal("100"))
    monkeypatch.setattr(paid, "not_served", lambda *a: False)
    monkeypatch.setattr(paid, "coverage_unknown", lambda *a: False)
    monkeypatch.setattr(paid, "carry_out", step)
    monkeypatch.setattr(service, "deliver", lambda *a, **k: handed.append(1))
    order = SimpleNamespace(
        status="waiting_payment", id=UUID(int=1), held_by=None, quote=None
    )
    ctx = SimpleNamespace(now=None)
    if fails:
        with pytest.raises(ValueError):
            paid._move(None, ctx, order, 0)
    else:
        assert paid._move(None, ctx, order, 0) is False
    assert handed == []


def test_the_customers_own_addresses_are_given_with_the_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_sales import pay_link

    monkeypatch.setattr(
        pay_link,
        "money_parties",
        stand_in(pay_link.money_parties, lambda *a: [UUID(int=2)]),
    )
    db = SimpleNamespace(
        scalar=lambda _q: UUID(int=3),
        scalars=lambda _q: [" A@Example.test ", None, "a@example.test"],
    )
    found = pay_link._addresses_of(db, UUID(int=1), UUID(int=4))
    assert found == ("a@example.test",)


@pytest.mark.parametrize(("order", "told"), [(None, 0), (SimpleNamespace(), 1)])
def test_the_link_goes_after_the_account_is_opened(
    monkeypatch: pytest.MonkeyPatch, order: object, told: int
) -> None:
    from dotmac_sales import billed, definitions
    from dotmac_sales.models import Quote

    did: list[str] = []
    quote = SimpleNamespace(id=UUID(int=5), customer_id=UUID(int=4), currency="NGN")
    ctx = SimpleNamespace(
        tenant_id=UUID(int=1),
        db=SimpleNamespace(get=lambda *a: quote, scalar=lambda _q: order),
    )
    monkeypatch.setattr(billed, "_open_account", lambda *a: did.append("account"))
    monkeypatch.setattr(definitions, "CUSTOMER_NAMED", [lambda *a: did.append("link")])
    billed._account_on_accept(ctx, Quote, "accept", quote.id, None)
    assert did == ["account", "link"][: 1 + told]


@pytest.mark.parametrize(("fails", "unsent"), [(True, True), (False, False)])
def test_a_link_that_cannot_be_sent_undoes_only_itself(
    monkeypatch: pytest.MonkeyPatch, fails: bool, unsent: bool
) -> None:
    from dotmac_sales import messages

    def send(db: object, tenant_id: object, order: SimpleNamespace, to: object) -> None:
        if fails:
            raise RuntimeError("no mail")

    monkeypatch.setattr(messages, "_send_pay_link", send)
    # a link is owed, the address is set and nothing stands in its way
    monkeypatch.setattr(messages, "app_address", lambda *a: "https://app.example.test")
    monkeypatch.setattr(
        messages, "_links_to_pay", stand_in(messages._links_to_pay, lambda *a: True)
    )
    monkeypatch.setattr(paid, "CANNOT_BE_PAID", [])
    account = SimpleNamespace(party_id=UUID(int=3))
    db = SimpleNamespace(
        begin_nested=nullcontext,
        execute=lambda _q: SimpleNamespace(first=lambda: account),
    )
    order = SimpleNamespace(id=UUID(int=1), customer_ref=UUID(int=2))
    messages.customer_named(db, UUID(int=1), order)
    assert order.pay_link_unsent is unsent


@pytest.mark.parametrize(
    ("paid_in", "told"),
    [
        ("10", ["sales.order_not_served", "sales.order_not_served_customer"]),
        # billed afterwards, or nothing paid: the customer is told nothing
        ("0", ["sales.order_not_served"]),
    ],
)
def test_who_has_paid_for_a_place_not_served_is_told(
    monkeypatch: pytest.MonkeyPatch, paid_in: str, told: list[str]
) -> None:
    # D-1298
    from dotmac_sales import messages

    said: list[tuple[str, str, object]] = []
    monkeypatch.setattr(
        messages,
        "raise_notice",
        stand_in(
            messages.raise_notice,
            lambda db, tenant, notice, **k: said.append(
                (notice.code, k["key"], k["audiences"])
            ),
        ),
    )
    monkeypatch.setattr(paid, "in_hand", lambda *a: Decimal(paid_in))
    monkeypatch.setattr(
        messages, "_unowned_roles", stand_in(messages._unowned_roles, lambda *a: ())
    )
    owner, person = uuid4(), uuid4()
    account = SimpleNamespace(party_id=person)
    db = SimpleNamespace(
        get=lambda model, _id: SimpleNamespace(owner_id=owner),
        execute=lambda _q: SimpleNamespace(first=lambda: account),
    )
    order = SimpleNamespace(
        id=uuid4(),
        number="SO-1",
        customer_ref=uuid4(),
        quote=SimpleNamespace(lead_id=uuid4()),
    )
    messages.order_not_served(db, uuid4(), order)
    assert [code for code, _, _ in said] == told
    assert [key for _, key, _ in said] == [f"{code}:{order.id}" for code in told]
    if len(said) == 2:
        assert said[1][2] == {"recipient": (person,)}
