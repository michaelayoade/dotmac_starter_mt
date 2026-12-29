"""What still stands before a month closes: levels, blocking and silence."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import month_end
from dotmac_kernel.testing.stand_ins import stand_in

_PERIOD = SimpleNamespace(
    id=uuid4(),
    tenant_id=uuid4(),
    start_date=date(2026, 7, 1),
    end_date=date(2026, 7, 31),
)

_DB = SimpleNamespace(begin_nested=nullcontext)


def _source(level: str, items: list) -> SimpleNamespace:
    return SimpleNamespace(
        code=level,
        label=f"Things that {level}",
        right="x.y.read",
        level=level,
        open_in=lambda db, tenant, first, last: items,
    )


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(month_end, "company_zone", lambda db, tenant: UTC)


@pytest.fixture(autouse=True)
def _nothing_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    """These stand in for the database; the memory has its own cases."""
    monkeypatch.setattr(
        month_end.month_memory,
        "absent",
        stand_in(month_end.month_memory.absent, lambda *a: []),
    )


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch) -> None:
    found = [
        _source("block", [("one", "", "")]),
        _source("warn", [("two", "", "")]),
        _source("nothing", [("three", "", "")]),
    ]
    monkeypatch.setattr(month_end, "_sources", lambda: found)
    monkeypatch.setattr(month_end.kernel, "resolve_strict", lambda db, spec, **k: spec)


def test_only_a_blocking_kind_stops_the_close(sources) -> None:
    said = month_end.why_not(_DB, _PERIOD)
    assert said == "Still open: Things that block (1)."


def test_what_is_left_open_is_kept_and_a_silenced_kind_is_not(sources) -> None:
    kept = month_end.left_open(_DB, _PERIOD, _PERIOD.end_date)
    assert [row.item for row in kept] == ["one", "two"]


@pytest.mark.parametrize("level", ["block", "warn"])
def test_who_does_not_answer_stops_the_close_by_name(monkeypatch, level) -> None:
    silent = _source(level, [])

    def fail(*given: object) -> list:
        raise RuntimeError("no answer")

    silent.open_in = fail
    monkeypatch.setattr(month_end, "_sources", lambda: [silent])
    monkeypatch.setattr(month_end.kernel, "resolve_strict", lambda db, spec, **k: spec)
    assert month_end.why_not(_DB, _PERIOD) == f"Still open: Things that {level} (1)."


def test_a_switched_off_module_is_still_asked() -> None:
    from dotmac_accounting.manifest import module
    from dotmac_kernel.contributions import Absence

    point = next(p for p in module.extension_points if p.name == month_end.OPEN_POINT)
    assert point.absent is Absence.STILL_ASKED


def test_names_for_some_readers_only_are_not_kept_at_the_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named = _source("warn", [("A. Person approved: 5", "", "")])
    named.kept_at_close = False
    monkeypatch.setattr(month_end, "_sources", lambda: [named])
    monkeypatch.setattr(month_end.kernel, "resolve_strict", lambda db, spec, **k: spec)

    assert month_end.left_open(_DB, _PERIOD, _PERIOD.end_date) == []


def test_the_refusal_says_a_module_is_switched_off(sources, monkeypatch) -> None:
    monkeypatch.setattr(month_end, "_held", lambda: {"block": "Banking is off."})
    said = month_end.why_not(_DB, _PERIOD)
    assert said == "Still open: Things that block (1). Banking is off."


def test_each_kept_line_says_who_may_see_it(monkeypatch: pytest.MonkeyPatch) -> None:
    many = [(f"Bill {n}", "", "") for n in range(month_end.kernel.SHOWN + 3)]
    found = _source("warn", many)
    found.right = "payables.supplier_bill.read"
    monkeypatch.setattr(month_end, "_sources", lambda: [found])
    monkeypatch.setattr(month_end.kernel, "resolve_strict", lambda db, spec, **k: spec)

    kept = month_end.left_open(_DB, _PERIOD, _PERIOD.end_date)

    assert {row.read_right for row in kept} == {"payables.supplier_bill.read"}
    assert sum(row.stands_for for row in kept) == len(many)
    assert (kept[-1].item, kept[-1].stands_for) == ("and 3 more", 3)


@pytest.mark.parametrize("status", ["SOFT_CLOSED", "LOCKED"])
def test_a_closed_month_shows_what_a_reader_may_see_and_counts_the_rest(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    def row(what: str, right: str, stands_for: int = 1) -> SimpleNamespace:
        return SimpleNamespace(
            id=uuid4(),
            closed_at=_PERIOD.end_date,
            what=what,
            item=f"a line of {what}",
            read_right=right,
            stands_for=stands_for,
        )

    rows = [
        row("Bills", "payables.supplier_bill.read"),
        row("Bills", "payables.supplier_bill.read", 3),
        row("Entries", "accounting.journal.read"),
        row("Kept before", ""),
    ]
    period = SimpleNamespace(id=_PERIOD.id, tenant_id=_PERIOD.tenant_id, status=status)
    ctx = SimpleNamespace(
        tenant_id=_PERIOD.tenant_id,
        db=SimpleNamespace(get=lambda *a: period, scalars=lambda *_: rows),
    )
    monkeypatch.setattr(
        month_end, "_may", lambda ctx, right: right == "accounting.journal.read"
    )

    said = month_end.section(ctx, str(_PERIOD.id), limit=10, offset=0)

    assert [entry.text for entry in said] == [
        "Left open at closing, Entries: a line of Entries",
        "Left open at closing, Bills: 4",
        "Left open at closing, Kept before: 1",
    ]


def test_a_line_of_a_right_that_is_no_pages_read_right_reaches_its_holder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        id=uuid4(),
        closed_at=_PERIOD.end_date,
        what="Staff tax and pension not paid",
        item="June",
        read_right="payroll.statutory.pay",
        stands_for=1,
    )
    period = SimpleNamespace(
        id=_PERIOD.id, tenant_id=_PERIOD.tenant_id, status="LOCKED"
    )
    ctx = SimpleNamespace(
        tenant_id=_PERIOD.tenant_id,
        db=SimpleNamespace(get=lambda *a: period, scalars=lambda *_: [row]),
    )
    monkeypatch.setattr(
        month_end, "_may", lambda ctx, right: right == "payroll.statutory.pay"
    )

    said = month_end.section(ctx, str(_PERIOD.id), limit=10, offset=0)

    assert [entry.text for entry in said] == [
        "Left open at closing, Staff tax and pension not paid: June"
    ]
