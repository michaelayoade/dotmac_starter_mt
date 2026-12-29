"""The control figure is billing's own count, read at one moment."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import control_figure, manifest, money_checks
from dotmac_kernel.booking import KeptOrder

_NOW = datetime(2026, 6, 3, 1, tzinfo=UTC)


def _order(amount: str, part: str = "book", owner: str = "billing") -> KeptOrder:
    entry = {
        "day": "2026-06-02",
        "currency": "NGN",
        "rate": None,
        "lines": [
            ["role:receivable", amount, "0", [], []],
            ["role:output_tax_settled", "0", "1", [], [["tax_code_id", "vat"]]],
            ["role:revenue", "0", amount, [], [["revenue_class", "x"]]],
        ],
    }
    ended = date(2026, 6, 2) if part == "end" else None
    return KeptOrder(owner, uuid4(), "posting", uuid4(), entry, part, ended)


class _Db:
    def __init__(self, last=None, isolation: str = "REPEATABLE READ") -> None:
        self.added: list = []
        self.last = last
        self.isolation = isolation

    def connection(self):
        return SimpleNamespace(get_isolation_level=lambda: self.isolation)

    def scalar(self, statement):
        return self.last

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass


@pytest.fixture
def billing(monkeypatch):
    held = SimpleNamespace(
        left=[], totals=[], owed={"NGN": Decimal(100)}, without=[], on_account={}
    )
    names = {
        "company_day": lambda *a: date(2026, 6, 3),
        "kept_not_sent": lambda *a: held.left,
        "_totals_since": lambda *a: held.totals,
        "_owed": lambda *a: held.owed,
        "_on_account": lambda *a: held.on_account,
        "invoice_tax": lambda *a: {("NGN", "tax_code_id", "vat"): Decimal("7.5")},
        "monotonic": lambda: 0.0,
        "_without_order": lambda *a: held.without,
    }
    for name, stand_in in names.items():
        monkeypatch.setattr(control_figure, name, stand_in)
    return held


def _row(db: _Db, before=()) -> dict:
    assert control_figure.make_control_figure(db, uuid4(), _NOW, before) == 1
    return db.added[-1].content


def test_without_one_snapshot_no_row_is_made(billing) -> None:
    db = _Db(isolation="READ COMMITTED")
    assert control_figure.make_control_figure(db, uuid4(), _NOW, []) == 0
    assert db.added == []


def test_a_quiet_day_still_makes_a_row(billing) -> None:
    last = SimpleNamespace(number=4, day=date(2026, 6, 1), content={"high": {"NGN": 2}})
    said = _row(_Db(last))
    assert (said["number"], said["day"], said["totals"]) == (5, "2026-06-02", [])
    assert said["high"] == {"NGN": 2}


def test_a_second_run_of_the_same_day_makes_one_only_for_new_totals(billing) -> None:
    last = SimpleNamespace(number=4, day=date(2026, 6, 2), content={"high": {"NGN": 2}})
    db = _Db(last)
    assert control_figure.make_control_figure(db, uuid4(), _NOW, []) == 0
    billing.totals = [{"currency": "NGN", "number": 3, "lines": []}]
    said = _row(db)
    assert (said["number"], said["high"]) == (5, {"NGN": 3})


def test_what_is_not_yet_in_a_total_comes_from_the_kept_orders(billing) -> None:
    # 20 are owed by a document whose booking was never kept: they are not
    # taken off with the 30 that wait, and are named by themselves
    billing.left = [_order("30")]
    billing.without = [["NGN", 1, "20"]]
    billing.on_account = {"NGN": Decimal(5)}
    said = _row(_Db())
    assert said["owed"] == [["NGN", "100", "30", "5"]]
    assert said["tax"] == [["NGN", "tax_code_id", "vat", "7.5", "1"]]
    assert said["without_order"] == [["NGN", 1, "20"]]


def test_the_movement_is_counted_from_the_documents_this_save_sent(billing) -> None:
    sent, waits = _order("10"), _order("30")
    billing.left = [waits]
    said = _row(_Db(), [sent, waits])
    receivable = [line for line in said["moved"] if line[2] == "role:receivable"]
    assert receivable == [["billing", "NGN", "role:receivable", [], 1, "10", "0"]]


def test_movement_is_per_module_and_per_role_with_its_keys() -> None:
    other = _order("10", owner="sales")
    keyed = _order("10")
    keyed.entry["lines"][2][4] = [["revenue_class", "y"]]
    lines = control_figure.moved([_order("10"), other, keyed])
    revenue = [(a, d) for a, _, n, d, *_ in lines if n == "role:revenue"]
    assert sorted(revenue) == [
        ("billing", [["revenue_class", "x"]]),
        ("billing", [["revenue_class", "y"]]),
        ("sales", [["revenue_class", "x"]]),
    ]


def test_a_taking_back_takes_off_what_is_not_yet_in_a_total() -> None:
    owed, tax = control_figure.not_yet([_order("10"), _order("4", "end")])
    assert owed == {"NGN": Decimal(6)}
    assert tax == {("NGN", "tax_code_id", "vat"): Decimal(0)}


def test_what_is_owed_is_billings_own_position(monkeypatch) -> None:
    asked: list = []
    zone = SimpleNamespace(timezone="UTC")
    monkeypatch.setattr(control_figure, "load_display", lambda *a: zone)
    db = SimpleNamespace(execute=lambda sql, values: asked.append(str(sql)) or [])
    control_figure._owed(db, uuid4())
    (position,) = [t for t in money_checks.TOTALS if t.code == "billing.customers"]
    assert asked == [position.sql]
    for held in ("non_cash_credit_effects", "withholding_discharges"):
        assert held in asked[0]


def test_totals_are_taken_up_to_a_number_never_a_time() -> None:
    asked: list = []
    db = SimpleNamespace(scalars=lambda q: asked.append(str(q)) or [])
    control_figure._totals_since(db, uuid4(), {"NGN": 2})
    where = asked[0].split("WHERE")[1].split("ORDER BY")[0]
    assert "daily_totals.number >" in where
    assert "made_at" not in where and "daily_totals.day" not in where


def test_the_documents_are_counted_per_owner_and_currency() -> None:
    orders = [_order("10"), _order("5"), _order("1", owner="sales")]
    assert control_figure.documents(orders) == [
        ["billing", "NGN", 2],
        ["sales", "NGN", 1],
    ]


def test_a_long_first_row_goes_in_pieces_with_the_figures_once(billing) -> None:
    lines = [["role:revenue", "0", "1", [], []]] * 300
    billing.totals = [
        {"currency": "NGN", "number": n, "lines": lines} for n in (1, 2, 3)
    ]
    db = _Db()
    assert control_figure.make_control_figure(db, uuid4(), _NOW, []) == 3
    said = [row.content for row in db.added]
    assert [c["piece"] for c in said] == [[1, 3], [2, 3], [3, 3]]
    assert [c["number"] for c in said] == [1, 2, 3]
    assert [t["number"] for c in said for t in c["totals"]] == [1, 2, 3]
    assert said[0]["owed"] and said[1]["owed"] == [] and said[1]["tax"] == []


def test_the_job_reads_one_snapshot() -> None:
    (job,) = [j for j in manifest.module.jobs if j.code == "daily_total"]
    assert job.snapshot and job.mode == "transaction"


def test_what_is_held_back_says_its_oldest_day(billing) -> None:
    old = _order("5")
    old.entry["day"] = "2026-05-30"
    billing.left = [_order("10"), old]
    assert _row(_Db())["held"] == [["NGN", "2026-05-30"]]


def test_an_older_total_is_marked_outside_this_rows_movement(billing) -> None:
    billing.totals = [{"currency": "NGN", "number": n, "lines": []} for n in (1, 2)]
    db = _Db()
    assert control_figure.make_control_figure(db, uuid4(), _NOW, [], {"NGN": 1}) == 1
    assert db.added[-1].content["unmoved"] == [["NGN", 1]]


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError])
def test_a_row_that_fails_or_is_slow_leaves_the_save(
    billing, monkeypatch, error
) -> None:
    def fail(*a, **k):
        raise error()

    monkeypatch.setattr(control_figure, "make_control_figure", fail)
    db = _Db()
    db.begin_nested = lambda: nullcontext()
    db.scalar = lambda statement: "0"
    db.execute = lambda statement: None
    said = control_figure.make_control_figure_apart(db, uuid4(), _NOW, [], {})
    assert said == (0, True)


def test_the_tax_reading_gives_up_past_its_time() -> None:
    with pytest.raises(TimeoutError):
        control_figure.invoice_tax(SimpleNamespace(), uuid4(), deadline=-1.0)
