"""A total read from another application: roles only, booked by one task."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from dotmac_accounting import totals_flow

_TOTAL = {
    "number": 2,
    "owner": "billing",
    "day": "2026-06-01",
    "currency": "NGN",
    "rate": None,
    "lines": [
        ["role:receivable", "10", "0", [], []],
        ["role:revenue", "0", "10", [], [["revenue_class", "x"]]],
    ],
}


def test_a_total_becomes_one_entry() -> None:
    entry = totals_flow.entry_of_total(_TOTAL)
    assert entry.day == date(2026, 6, 1)
    assert sum(line.debit for line in entry.lines) == Decimal(10)


def test_another_apps_account_is_refused() -> None:
    lines = [["0f0f", "10", "0", [], []], ["role:revenue", "0", "10", [], []]]
    with pytest.raises(ValueError):
        totals_flow.entry_of_total({**_TOTAL, "lines": lines})


def test_the_flow_is_declared_and_its_task_holds_only_the_booking_right() -> None:
    module = totals_flow.module_with_totals
    assert any(c.entry is totals_flow.DAILY_TOTALS for c in module.contributions)
    (task,) = (t for t in module.tasks if t.code == "book_daily_total")
    assert task.permissions == ("accounting.total.book",)


def test_one_document_by_itself_keeps_its_identity_and_what_it_pays_off() -> None:
    from uuid import uuid4

    from dotmac_accounting.commands import DailyTotal
    from dotmac_accounting.totals_flow import entry_of_total

    paid, own = uuid4(), uuid4()
    entry = entry_of_total(
        {
            "number": 1,
            "owner": "billing",
            "day": "2026-06-01",
            "currency": "USD",
            "rate": "1500",
            "lines": [
                ["role:cash", "10", "0", [], []],
                ["role:receivable", "0", "10", [], []],
            ],
            "settles": [[1, "billing", "posting", str(paid)]],
        }
    )
    assert entry.lines[1].settles == ("billing", "posting", paid)
    assert entry.lines[0].settles is None
    total = DailyTotal(
        owner="billing",
        entry=entry,
        tenant_id=uuid4(),
        number=1,
        document=("posting", own),
    )
    assert (total.document_kind, total.document_id) == ("posting", own)


def test_a_payment_before_its_invoice_waits_and_looks_again(monkeypatch) -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    import dotmac_durable_timers
    from dotmac_accounting import totals_flow

    said: list[str] = []
    queued: list[dict] = []
    ledger = SimpleNamespace(
        booked=lambda db, **kw: None,
        not_booked=lambda db, **kw: said.append(kw["reason"]),
    )
    monkeypatch.setattr(totals_flow, "bound_ledger", lambda: ledger)
    monkeypatch.setattr(
        dotmac_durable_timers, "enqueue_task", lambda db, **kw: queued.append(kw)
    )
    line = SimpleNamespace(settles=("billing", "posting", uuid4()))
    total = SimpleNamespace(
        tenant_id=uuid4(),
        owner="billing",
        entry=SimpleNamespace(lines=(line,)),
        document_kind="posting",
        document_id=uuid4(),
    )
    first = totals_flow.TotalArgs(content={})
    assert totals_flow._waits(None, first, total, "job")
    assert totals_flow._waits(
        None, totals_flow.TotalArgs(content={}, waiting=True), total, "job"
    )
    # said once, so that its age is counted from the first time
    assert len(said) == 1 and len(queued) == 2
    assert queued[0]["args"].waiting and queued[0]["run_at"]
    ledger.booked = lambda db, **kw: "JV-1"
    assert not totals_flow._waits(None, first, total, "job")


def test_a_sale_in_a_total_is_read_and_its_day_follows(monkeypatch) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    from dotmac_accounting import commands

    entry = totals_flow.entry_of_total({**_TOTAL, "may_post_later": True})
    assert entry.may_post_later
    assert not totals_flow.entry_of_total(_TOTAL).may_post_later
    asked: list = []
    monkeypatch.setattr(commands, "_db", lambda _: None)
    monkeypatch.setattr(
        commands, "_posting_day", lambda db, tenant, day, sale=False: sale
    )
    monkeypatch.setattr(
        commands,
        "bound_ledger",
        lambda: SimpleNamespace(book=lambda db, **kw: asked.append(kw)),
    )
    locked = SimpleNamespace(
        tenant_id=uuid4(), actor_id="job:x", all=lambda _: [object()]
    )
    total = commands.DailyTotal("billing", entry, uuid4(), 1)
    with pytest.raises(AttributeError):  # no journal behind the stand-in ledger
        commands._book_total(locked, total, datetime.now(UTC))
    assert asked[0]["posting_day"] is True


def test_told_again_under_another_row_id_it_keeps_its_first_identity(
    monkeypatch,
) -> None:
    """D-1801: the sender, restored from a backup, makes the same total again."""
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    import dotmac_durable_timers
    from dotmac_accounting import control_figures

    kept: list = []
    queued: list[dict] = []
    db = SimpleNamespace(
        scalar=lambda query: kept[0] if kept else None,
        add=kept.append,
        flush=lambda: None,
    )
    monkeypatch.setattr(totals_flow, "_keep_words", lambda *a: None)
    monkeypatch.setattr(totals_flow, "place", lambda *a: None)
    monkeypatch.setattr(
        dotmac_durable_timers, "enqueue_task", lambda db, **kw: queued.append(kw)
    )
    confirmed: list[datetime] = []
    monkeypatch.setattr(
        control_figures,
        "confirmed_since",
        lambda db, tenant_id, application: confirmed[-1] if confirmed else None,
    )
    tenant, connection = uuid4(), uuid4()
    said = {**_TOTAL, "members": [["billing", "posting", "1", "book"]]}

    def told(row_id: str, record: dict) -> None:
        totals_flow.queue_total(
            db,
            SimpleNamespace(
                tenant_id=tenant,
                installation_id=connection,
                payload={
                    "id": row_id,
                    "record": record,
                    "source_application": "sub",
                },
            ),
        )

    told("before-the-restore", said)
    told("after-the-restore", dict(said))
    assert [run["args"].source for run in queued] == ["before-the-restore"] * 2
    assert queued[0]["dedupe_key"] == queued[1]["dedupe_key"]
    assert kept[0].same_amounts_seen_on is None  # the same whole: nothing to say
    # lost documents made again, under new ids: the first booking stays
    again = {**said, "members": [["billing", "posting", "made-again", "book"]]}
    kept[0].received_at = datetime(2026, 6, 1, 8, tzinfo=UTC)
    # without a confirmed restore, or one before the first came: refused
    with pytest.raises(ValueError, match="same amounts, other documents"):
        told("made-again", again)
    confirmed.append(datetime(2026, 5, 1, tzinfo=UTC))
    with pytest.raises(ValueError, match="same amounts, other documents"):
        told("made-again", again)
    # a restore confirmed after the first came changes nothing: equal amounts
    # of other documents may be another sale (D-2057)
    confirmed.append(datetime(2026, 6, 2, tzinfo=UTC))
    with pytest.raises(ValueError, match="same amounts, other documents"):
        told("made-again", again)
    assert len(queued) == 2 and len(kept) == 1
    assert kept[0].same_amounts_seen_on is None
    # one marked before is still shown
    kept[0].same_amounts_seen_on = date(2026, 6, 2)
    listed = SimpleNamespace(scalars=lambda query: kept)
    (line,) = control_figures._same_amounts(listed, tenant)
    assert "the same amounts, other documents, seen on 2026-06-02" in line.record
    # one document's own total is compared whole: its id is what pays off later
    with pytest.raises(ValueError, match="another total"):
        told("one-document", {**said, "document": ["posting", str(uuid4())]})
    with pytest.raises(ValueError, match="number of documents"):
        told("two-documents", {**said, "members": said["members"] * 2})
    other = [
        ["role:receivable", "12", "0", [], []],
        ["role:revenue", "0", "12", [], [["revenue_class", "x"]]],
    ]
    with pytest.raises(ValueError, match="the lines by type"):
        told("after-the-restore-too", {**said, "lines": other})
    assert len(queued) == 2 and len(kept) == 1
