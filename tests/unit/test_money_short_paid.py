"""A paid charge the money no longer covers: what its customer is shown and told."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import funded_charge as flows
from dotmac_money_flows import order_funds, waiting_money
from dotmac_money_flows.order_port import LineShare

TENANT = uuid.UUID(int=1)
NOW = datetime(2026, 12, 27, tzinfo=UTC)
_NGN = SimpleNamespace(currency=SimpleNamespace(code="NGN"))


def _row(number: int) -> SimpleNamespace:
    key = SimpleNamespace(
        source_system="s",
        source_kind="k",
        source_fact_id=str(number),
        source_fact_version="1",
    )
    return SimpleNamespace(
        id=uuid.UUID(int=number),
        charge_ref=flows.charge_ref_for(key),
        created_at=NOW,
        paid_from=NOW,
    )


@pytest.mark.parametrize(
    ("free", "due", "shown"),
    [
        # covered: the row goes
        ("750", ["10750"], []),
        ("0", ["10750"], ["750"]),
        # two short charges share the unused money, oldest first
        ("750", ["10750", "10750"], ["750"]),
        ("500", ["10750", "10750"], ["250", "750"]),
        # it can't be worked out: nothing is asked
        ("0", [None], []),
    ],
)
def test_what_is_short_is_worked_out_afresh(
    monkeypatch: pytest.MonkeyPatch,
    free: str,
    due: list[str | None],
    shown: list[str],
) -> None:
    rows = [_row(number + 1) for number in range(len(due))]
    owed = dict(zip((row.id for row in rows), due, strict=True))
    written: list = []
    told: list = []
    rated = SimpleNamespace(sale_line=None, total=_NGN)
    ports = SimpleNamespace(charges=SimpleNamespace(read=lambda *a, **k: rated))
    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows, "goodwill_left", stand_in(flows.goodwill_left, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        waiting_money, "charge_of", stand_in(waiting_money.charge_of, lambda *a: None)
    )
    monkeypatch.setattr(
        flows, "free_money", stand_in(flows.free_money, lambda *a, **k: Decimal(free))
    )

    def short(_ctx, row, _charge, _at, unused):
        if owed[row.id] is None:
            return None
        held = SimpleNamespace(currency="NGN")
        return Decimal(owed[row.id]) - Decimal(10000) - unused, held

    monkeypatch.setattr(flows, "_short", short)
    monkeypatch.setattr(
        waiting_money.Money,
        "of",
        lambda amount, currency: SimpleNamespace(amount=amount, currency=currency),
    )
    monkeypatch.setattr(
        waiting_money,
        "show_short",
        stand_in(waiting_money.show_short, lambda *a: written.append(a[5])),
    )
    monkeypatch.setattr(
        waiting_money,
        "tell_short",
        stand_in(waiting_money.tell_short, lambda *a, **k: told.append(k["left"])),
    )
    monkeypatch.setattr(
        waiting_money,
        "not_waiting",
        stand_in(waiting_money.not_waiting, lambda *a: None),
    )
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: rows), flush=lambda: None
    )
    waiting_money.refresh_short(db, TENANT, uuid.uuid4())
    assert [str(left.amount) for left in written] == shown
    assert told == written


def test_d895_two_charges_of_one_order_share_its_money_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each held 10,000, now 10,750; the order holds 1,000, nothing free: the
    first is covered, the second is told 500."""
    rows = [_row(1), _row(2)]
    order = uuid.uuid4()
    line = uuid.uuid4()
    written: list = []
    rated = SimpleNamespace(sale_line=line, total=_NGN)
    ports = SimpleNamespace(charges=SimpleNamespace(read=lambda *a, **k: rated))
    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows, "goodwill_left", stand_in(flows.goodwill_left, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        waiting_money, "charge_of", stand_in(waiting_money.charge_of, lambda *a: None)
    )
    monkeypatch.setattr(
        flows, "free_money", stand_in(flows.free_money, lambda *a, **k: Decimal(0))
    )
    # one line at 1,000 whose share is the whole of what the order holds (D-932)
    claim = SimpleNamespace(held=SimpleNamespace(amount=Decimal(1000)))
    monkeypatch.setattr(
        order_funds,
        "order_of_line",
        stand_in(order_funds.order_of_line, lambda *a: order),
    )
    monkeypatch.setattr(
        order_funds, "_claims", stand_in(order_funds._claims, lambda *a: (claim,))
    )
    monkeypatch.setattr(
        order_funds,
        "shares_of",
        stand_in(
            order_funds.shares_of, lambda *a: (LineShare(line, Decimal(1000), False),)
        ),
    )
    monkeypatch.setattr(
        order_funds, "_had", stand_in(order_funds._had, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows,
        "_short",
        lambda _c, _r, _ch, _at, unused: (
            Decimal(750) - unused,
            SimpleNamespace(currency="NGN"),
        ),
    )
    monkeypatch.setattr(
        waiting_money.Money,
        "of",
        lambda amount, currency: SimpleNamespace(amount=amount, currency=currency),
    )
    monkeypatch.setattr(
        waiting_money,
        "show_short",
        stand_in(waiting_money.show_short, lambda *a: written.append(a[5])),
    )
    monkeypatch.setattr(
        waiting_money,
        "tell_short",
        stand_in(waiting_money.tell_short, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        waiting_money,
        "not_waiting",
        stand_in(waiting_money.not_waiting, lambda *a: None),
    )
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: rows), flush=lambda: None
    )
    waiting_money.refresh_short(db, TENANT, uuid.uuid4())
    assert [str(left.amount) for left in written] == ["500"]


def _order_holds(
    monkeypatch: pytest.MonkeyPatch, held: str, prices: dict[str, str]
) -> tuple:
    """One order holding ``held``, nothing free, with a service line per charge;
    what each charge needs beyond its held money is set on the charges."""
    order = uuid.uuid4()
    lines = {name: uuid.uuid4() for name in prices}
    claim = SimpleNamespace(held=SimpleNamespace(amount=Decimal(held)))
    monkeypatch.setattr(
        order_funds,
        "order_of_line",
        stand_in(order_funds.order_of_line, lambda *a: order),
    )
    monkeypatch.setattr(
        order_funds, "_claims", stand_in(order_funds._claims, lambda *a: (claim,))
    )
    monkeypatch.setattr(
        order_funds,
        "shares_of",
        stand_in(
            order_funds.shares_of,
            lambda *a: tuple(
                LineShare(lines[name], Decimal(price), True)
                for name, price in prices.items()
            ),
        ),
    )
    monkeypatch.setattr(
        order_funds, "_had", stand_in(order_funds._had, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows, "free_money", stand_in(flows.free_money, lambda *a, **k: Decimal(0))
    )
    monkeypatch.setattr(
        order_funds,
        "free_money",
        stand_in(order_funds.free_money, lambda *a, **k: Decimal(0)),
    )
    monkeypatch.setattr(
        flows, "goodwill_left", stand_in(flows.goodwill_left, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    rows = [_row(number + 1) for number in range(len(prices))]
    for row in rows:
        row.hold_id = row.goodwill_hold_id = None
    sold = {str(number + 1): lines[name] for number, name in enumerate(prices)}
    ports = SimpleNamespace(
        charges=SimpleNamespace(
            read=lambda *a, key, **k: SimpleNamespace(
                key=key, sale_line=sold[key.source_fact_id], total=_NGN
            )
        )
    )
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: rows))
    return flows._Ctx(db, SimpleNamespace(tenant_id=TENANT), TENANT, ports, None), rows


def _needs(monkeypatch: pytest.MonkeyPatch, rows: list, needs: list[int]) -> None:
    owed = dict(zip((row.id for row in rows), needs, strict=True))
    monkeypatch.setattr(
        flows,
        "_short",
        lambda _c, row, _ch, _at, unused: (
            Decimal(owed[row.id]) - unused,
            SimpleNamespace(currency="NGN"),
        ),
    )


def test_two_services_on_one_order_with_money_for_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, rows = _order_holds(monkeypatch, "100", {"a": "100", "b": "100"})
    _needs(monkeypatch, rows, [100, 100])

    said = flows.paid_shorts(ctx, uuid.uuid4())

    assert [found[0] for _row_, found in said] == [Decimal(0), Decimal(100)]


def test_the_money_run_and_the_waiting_reason_count_the_same_money_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The order holds 100; the older charge takes 80, the newer needs 150 and
    is 130 short on both roads, not 50 (as if the order's money were all there)."""
    ctx, rows = _order_holds(monkeypatch, "100", {"a": "100", "b": "150"})
    _needs(monkeypatch, rows, [80, 150])
    kept: list = []
    monkeypatch.setattr(
        flows.waiting,
        "keep",
        stand_in(flows.waiting.keep, lambda *a, **k: kept.append(a[4])),
    )
    monkeypatch.setattr(
        flows.Money,
        "of",
        lambda amount, currency: SimpleNamespace(
            amount=amount, currency=SimpleNamespace(code=currency)
        ),
    )

    said = flows.paid_shorts(ctx, uuid.uuid4())
    charge = ctx.ports.charges.read(key=flows.key_for_charge_ref(rows[1].charge_ref))
    rows[1].billing_account_id = uuid.uuid4()
    short = flows._held_too_little(ctx, rows[1], charge, NOW)

    assert said[1][1] is not None and said[1][1][0] == Decimal(130)
    assert short and "130" in kept[0].said


def test_a_charge_kept_by_goodwill_alone_is_said_to_be_short(monkeypatch) -> None:
    """D-1263: 107.50 kept by goodwill, the amount now 110 and nothing else."""
    row = SimpleNamespace(
        **vars(_row(1)),
        hold_id=None,
        goodwill_hold_id=uuid.uuid4(),
        billing_account_id=uuid.uuid4(),
    )
    charge = SimpleNamespace(sale_line=None, total=_NGN)
    kept: list = []
    monkeypatch.setattr(
        flows, "money_for", stand_in(flows.money_for, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows, "goodwill_left", stand_in(flows.goodwill_left, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        flows,
        "goodwill_hold_amount",
        stand_in(flows.goodwill_hold_amount, lambda *a, **k: Decimal("107.50")),
    )
    due = Money.of(Decimal("110"), currency("NGN"))
    monkeypatch.setattr(
        flows, "_cash_due", stand_in(flows._cash_due, lambda *a: (due, due.amount))
    )
    monkeypatch.setattr(
        flows, "paid_shorts", stand_in(flows.paid_shorts, lambda *a: [])
    )
    monkeypatch.setattr(
        flows.waiting,
        "keep",
        stand_in(flows.waiting.keep, lambda *a, **k: kept.append((a, k))),
    )
    ctx = SimpleNamespace(db=None, scope=None, tenant_id=TENANT)

    assert flows._held_too_little(ctx, row, charge, NOW)

    ((said, more),) = kept
    assert said[4].said == "2.50 NGN left to pay."
    assert more == {"held": None, "by_goodwill": True}


def test_the_customer_is_asked_without_their_goodwill(monkeypatch) -> None:
    """D-1264: 100 due, 40 goodwill: 60, and the goodwill counts once."""
    rows = [_row(1), _row(2)]
    total = SimpleNamespace(amount=Decimal(100), currency=_NGN.currency)
    ports = SimpleNamespace(
        charges=SimpleNamespace(
            read=lambda *a, **k: SimpleNamespace(
                due_at=NOW,
                total=total,
                period_starts_at=None,
                period_ends_at=None,
                period_fixed=False,
            )
        )
    )
    added: list = []
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: rows),
        scalar=lambda *a: None,
        add=added.append,
        flush=lambda: None,
    )
    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        flows,
        "goodwill_for_waiting",
        stand_in(flows.goodwill_for_waiting, lambda *a: Decimal(40)),
    )
    monkeypatch.setattr(
        flows, "_amount_at", stand_in(flows._amount_at, lambda *a: total)
    )
    monkeypatch.setattr(
        waiting_money,
        "_customer_of",
        stand_in(waiting_money._customer_of, lambda *a: None),
    )
    monkeypatch.setattr(
        waiting_money, "paid_ahead", stand_in(waiting_money.paid_ahead, lambda *a: None)
    )
    monkeypatch.setattr(
        waiting_money,
        "charge_of",
        stand_in(
            waiting_money.charge_of,
            lambda *a: SimpleNamespace(description="d", starts_at=None, ends_at=None),
        ),
    )

    waiting_money.refresh_account(db, TENANT, uuid.uuid4(), NOW)

    assert [held.amount for held in added] == [Decimal(60), Decimal(100)]


def test_goodwill_a_short_charge_uses_is_not_counted_for_a_waiting_one(
    monkeypatch,
) -> None:
    """D-1299: a paid charge 30 short and a waiting one of 100, goodwill 40:
    nothing for the first, 90 for the second."""
    paid, pending = _row(1), _row(2)
    total = SimpleNamespace(amount=Decimal(100), currency=_NGN.currency)
    rated = SimpleNamespace(
        sale_line=None,
        due_at=NOW,
        total=total,
        period_starts_at=None,
        period_ends_at=None,
        period_fixed=False,
    )
    ports = SimpleNamespace(charges=SimpleNamespace(read=lambda *a, **k: rated))
    added: list = []
    # the waiting charges are read first, then the paid ones
    reads = iter([[pending], [paid]])

    def scalars(*_a):
        rows = next(reads)
        return SimpleNamespace(all=lambda: rows)

    db = SimpleNamespace(
        scalars=scalars, scalar=lambda *a: None, add=added.append, flush=lambda: None
    )
    short: list = []

    def of_the_paid(_ctx, _row, _charge, _at, unused):
        short.append(Decimal(30) - unused)
        return short[-1], SimpleNamespace(currency="NGN")

    monkeypatch.setattr(waiting_money, "charge_ports", lambda: ports)
    monkeypatch.setattr(
        flows, "_read_policy", stand_in(flows._read_policy, lambda *a: None)
    )
    monkeypatch.setattr(
        flows,
        "what_is_paid_first",
        stand_in(flows.what_is_paid_first, lambda *a, **k: "oldest"),
    )
    monkeypatch.setattr(
        flows, "goodwill_left", stand_in(flows.goodwill_left, lambda *a: Decimal(40))
    )
    monkeypatch.setattr(
        flows, "free_money", stand_in(flows.free_money, lambda *a, **k: Decimal(0))
    )
    monkeypatch.setattr(flows, "_short", of_the_paid)
    monkeypatch.setattr(
        flows, "_amount_at", stand_in(flows._amount_at, lambda *a: total)
    )
    monkeypatch.setattr(
        waiting_money,
        "_customer_of",
        stand_in(waiting_money._customer_of, lambda *a: None),
    )
    monkeypatch.setattr(
        waiting_money, "paid_ahead", stand_in(waiting_money.paid_ahead, lambda *a: None)
    )
    monkeypatch.setattr(
        waiting_money,
        "charge_of",
        stand_in(
            waiting_money.charge_of,
            lambda *a: SimpleNamespace(description="d", starts_at=None, ends_at=None),
        ),
    )

    waiting_money.refresh_account(db, TENANT, uuid.uuid4(), NOW)

    assert short == [Decimal(-10)]
    assert [held.amount for held in added] == [Decimal(90)]
