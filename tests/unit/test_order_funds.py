"""D-573, D-605, D-623: an order's money pays its own first bills, and nothing
else; the order keeps its billing account."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, funded_charge, order_funds
from dotmac_money_flows.order_port import LineShare
from dotmac_sales import billed
from dotmac_subscriptions import charges

NGN = currency("NGN")


def _money(amount: str) -> Money:
    return Money.of(amount, NGN)


def _claim(amount: str) -> SimpleNamespace:
    return SimpleNamespace(earmark_id=uuid4(), held=_money(amount))


def _shares(monkeypatch, order, claims, *lines, had=None):
    """``lines``: (line, price, kept for a service)."""
    monkeypatch.setattr(order_funds, "order_of_line", lambda db, t, line: order)
    monkeypatch.setattr(
        order_funds, "_claims", stand_in(order_funds._claims, lambda *a: tuple(claims))
    )
    monkeypatch.setattr(
        order_funds,
        "shares_of",
        stand_in(
            order_funds.shares_of,
            lambda *a: tuple(LineShare(i, Decimal(p), k) for i, p, k in lines),
        ),
    )
    monkeypatch.setattr(
        order_funds, "_had", lambda db, s, o, line: (had or {}).get(line, Decimal(0))
    )


def _draws(monkeypatch, order, claims, most: str):
    freed: list[tuple[object, Decimal, str]] = []
    queued: list[object] = []
    sold = uuid4()
    _shares(monkeypatch, order, claims, (sold, "100", False))
    monkeypatch.setattr(
        order_funds,
        "pass_on",
        stand_in(
            order_funds.pass_on,
            lambda db, scope, o, claim, amount, **kw: freed.append(
                (claim, amount.amount, kw["right"])
            ),
        ),
    )
    monkeypatch.setattr(
        order_funds,
        "queue_release",
        stand_in(order_funds.queue_release, lambda *a: queued.append(a[2])),
    )
    taken = order_funds.draw(
        None,
        SimpleNamespace(tenant_id=uuid4()),
        uuid4(),
        sold,
        _money(most),
        onto="ix",
    )
    return taken, freed, queued


def test_a_bill_frees_only_what_it_asks_oldest_money_first(monkeypatch) -> None:
    order, first, second = uuid4(), _claim("30"), _claim("70")
    taken, freed, queued = _draws(monkeypatch, order, [first, second], "40")
    assert taken is not None and taken.amount == Decimal("40")
    assert [(c, a) for c, a, _ in freed] == [
        (first.earmark_id, Decimal("30")),
        (second.earmark_id, Decimal("10")),
    ]
    assert {right for _, _, right in freed} == {"billing.invoice.issue"}
    assert queued == [order]


def test_a_charge_of_no_sold_line_frees_nothing(monkeypatch) -> None:
    taken, freed, queued = _draws(monkeypatch, None, [_claim("30")], "40")
    assert taken is None and freed == [] and queued == []


def test_the_owner_frees_only_its_own_orders_money() -> None:
    order = uuid4()

    def request(ident: str) -> SimpleNamespace:
        target = SimpleNamespace(
            source_system="sales", source_kind="order", source_fact_id=ident
        )
        claim = SimpleNamespace(
            earmark_id=uuid4(), evidence_fingerprint="f", targets=(target,)
        )
        change = order_funds.ReleaseEarmarkV1.__new__(order_funds.ReleaseEarmarkV1)
        object.__setattr__(change, "source_ref", "r")
        return SimpleNamespace(
            operation="o",
            command_digest="d",
            claims=(claim,),
            command=SimpleNamespace(change=change),
        )

    owner = order_funds._Owner(order, lambda: True)
    assert owner.verify_correction(request(str(order))) is not None
    assert owner.verify_correction(request(str(uuid4()))) is None
    waits = order_funds._Owner(order, lambda: False)
    assert waits.verify_correction(request(str(order))) is None


def test_the_rest_stays_while_a_line_waits(monkeypatch) -> None:
    monkeypatch.setattr(
        order_funds,
        "draws_no_more",
        stand_in(order_funds.draws_no_more, lambda *a: False),
    )
    monkeypatch.setattr(
        order_funds,
        "_claims",
        stand_in(order_funds._claims, lambda *a: (_ for _ in ()).throw(AssertionError)),
    )
    order_funds.release_order_money(
        None,
        order_funds.ReleaseOrderMoneyArgs(order_id=uuid4()),
        SimpleNamespace(tenant_id=uuid4()),
    )


def test_a_closed_account_does_not_count_and_the_kept_one_stays(monkeypatch) -> None:
    closed, first, second = uuid4(), uuid4(), uuid4()
    held = [(closed, "NGN"), (first, "NGN")]
    monkeypatch.setattr(
        billed, "accounts_of", stand_in(billed.accounts_of, lambda *a: tuple(held))
    )
    monkeypatch.setattr(billed, "account_is_closed", lambda db, t, a: a == closed)
    order = SimpleNamespace(
        customer_ref=uuid4(), currency="NGN", billing_account_id=None
    )

    assert billed.order_account(None, uuid4(), order) == first
    order.billing_account_id = first
    held.append((second, "NGN"))
    assert billed.order_account(None, uuid4(), order) == first
    order.billing_account_id = None
    assert billed.order_account(None, uuid4(), order) is None


def test_only_a_contract_of_a_sold_line_names_it() -> None:
    line = uuid4()
    sold = SimpleNamespace(source_code=charges.SALE_SOURCE, source_id=line)
    other = SimpleNamespace(source_code="import", source_id=line)
    assert charges._sale_line(sold) == line
    assert charges._sale_line(other) is None


def test_an_orders_money_is_counted_once_for_two_waiting_lines(monkeypatch) -> None:
    """D-706: 100 held, two lines of 60: 20 is still to pay."""
    order = uuid4()
    claim = _claim("100")
    rows = [SimpleNamespace(charge_ref=n) for n in ("a", "b")]
    lines = {"a": uuid4(), "b": uuid4()}
    _shares(monkeypatch, order, (claim,), *((n, "60", False) for n in lines.values()))
    db = SimpleNamespace(scalars=lambda statement: SimpleNamespace(all=lambda: rows))
    read = lambda db, scope, key: SimpleNamespace(  # noqa: E731
        sale_line=lines[key], due_at=datetime(2027, 1, 1, tzinfo=UTC)
    )
    ports = SimpleNamespace(charges=SimpleNamespace(read=read))
    monkeypatch.setattr(
        funded_charge, "_aside", stand_in(funded_charge._aside, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(funded_charge, "key_for_charge_ref", lambda ref: ref)
    monkeypatch.setattr(
        funded_charge,
        "_read_policy",
        stand_in(funded_charge._read_policy, lambda *a: None),
    )
    monkeypatch.setattr(
        funded_charge,
        "_amount_at",
        stand_in(funded_charge._amount_at, lambda *a: _money("60")),
    )
    monkeypatch.setattr(charging, "charge_ports", lambda: ports)

    left = funded_charge.still_to_pay(
        db, uuid4(), uuid4(), datetime(2027, 1, 1, tzinfo=UTC)
    )

    assert left == Decimal("20")


def test_the_installation_has_its_share_and_the_month_only_its_own(monkeypatch) -> None:
    """Paid in full, 50 to install and 100 a month; the month now asks 107."""
    order, month, install = uuid4(), uuid4(), uuid4()
    lines = ((month, "100", True), (install, "50", False))
    _shares(monkeypatch, order, [_claim("150")], *lines)
    scope = SimpleNamespace(tenant_id=uuid4())
    assert order_funds.own_money(None, scope, uuid4(), month) == Decimal("100")
    assert order_funds.own_money(None, scope, uuid4(), install) == Decimal("50")


def test_a_part_deposit_is_the_services_first(monkeypatch) -> None:
    order, month, install = uuid4(), uuid4(), uuid4()
    lines = ((month, "100", True), (install, "50", False))
    _shares(monkeypatch, order, [_claim("120")], *lines)
    scope = SimpleNamespace(tenant_id=uuid4())
    assert order_funds.own_money(None, scope, uuid4(), month) == Decimal("100")
    assert order_funds.own_money(None, scope, uuid4(), install) == Decimal("20")


def test_a_line_that_had_its_price_gets_no_more(monkeypatch) -> None:
    order, install = uuid4(), uuid4()
    had = {install: Decimal("50")}
    _shares(monkeypatch, order, [_claim("100")], (install, "50", False), had=had)
    scope = SimpleNamespace(tenant_id=uuid4())
    assert order_funds.own_money(None, scope, uuid4(), install) == Decimal(0)


def test_the_reference_of_a_draw_gives_the_invoice_back(monkeypatch) -> None:
    order, line, invoice = uuid4(), uuid4(), uuid4()
    start = f"order:{order}:draw:{line}:"
    freed = (
        (f"{start}i{invoice.hex}:new:{uuid4()}", Decimal("30")),
        (f"{start}c{uuid4().hex}:keep2:{uuid4()}", Decimal("10")),
    )
    monkeypatch.setattr(
        order_funds,
        "released_under",
        stand_in(order_funds.released_under, lambda *a: freed),
    )
    db = SimpleNamespace(scalar=lambda statement: invoice)
    scope = SimpleNamespace(tenant_id=uuid4())
    assert order_funds.drawn_onto(db, scope, order) == {invoice: Decimal("40")}
