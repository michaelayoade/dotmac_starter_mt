"""A voided period: the answer is kept, "no" is never asked, "yes" once. Unrun."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
START = datetime(2027, 1, 1, tzinfo=UTC)
END = datetime(2027, 2, 1, tzinfo=UTC)


def _row(**changes):
    values = {
        "contract_id": uuid.uuid4(),
        "contract_line_key": uuid.uuid4(),
        "number": 3,
        "again": 0,
        "ask_again": False,
        "free": False,
        "starts_at": START,
        "ends_at": END,
        "due_at": START,
        "period_index": 0,
        "contract_version_id": None,
    }
    return SimpleNamespace(**{**values, **changes})


def _answer(monkeypatch, row, again, status="active"):
    contract = SimpleNamespace(id=row.contract_id, status=status, end_owed=False)
    found = iter([row, contract, row])

    def scalars(_query):
        value = next(found)
        return SimpleNamespace(one_or_none=lambda: value, one=lambda: value)

    db = SimpleNamespace(scalars=scalars, flush=lambda: None)
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(
            invoice_id=uuid.uuid4(),
            starts_at=START,
            ends_at=END,
            contract_version="2",
        ),
    )
    key = charges._key(row.contract_line_key, 3)
    kept = charges.answer_voided(db, TENANT, key, again, uuid.uuid4(), "wrong")
    return kept, contract


def test_no_makes_a_period_with_nothing_to_pay(monkeypatch) -> None:
    row = _row()
    assert _answer(monkeypatch, row, False)[0]
    assert row.free and row.void_again is False and row.again == 0


def test_yes_asks_the_same_period_under_a_new_key_once(monkeypatch) -> None:
    row = _row()
    assert _answer(monkeypatch, row, True, status="cancelled")[0]
    assert row.ask_again and charges._row_key(row).source_fact_version == "3.1"
    assert not _answer(monkeypatch, row, True)[0]  # the period waits to be asked


def test_paid_in_advance_takes_the_invoices_dates_and_terms(monkeypatch) -> None:
    """Asked at 1 January for the month; invoiced for ten days, at version 2."""
    old, invoiced = uuid.uuid4(), uuid.uuid4()
    row = _row(period_index=None, contract_version_id=old, ends_at=None)
    patch_charges(
        monkeypatch,
        "_versions",
        lambda *a: [
            SimpleNamespace(id=old, version=1),
            SimpleNamespace(id=invoiced, version=2),
        ],
    )
    assert _answer(monkeypatch, row, True)[0]
    assert (row.contract_version_id, row.starts_at, row.ends_at) == (
        invoiced,
        START,
        END,
    )


@pytest.mark.parametrize(
    ("status", "ends", "cut"),
    [
        # ended on 11 January: ten days were invoiced, ten are asked again
        ("cancelled", datetime(2027, 1, 11, tzinfo=UTC), True),
        # ended later, the whole month had been invoiced: the whole month
        ("cancelled", END, False),
        ("active", datetime(2027, 1, 11, tzinfo=UTC), False),
    ],
)
def test_only_the_part_of_an_ended_service(monkeypatch, status, ends, cut) -> None:
    contract = SimpleNamespace(status=status, ended_on=date(2027, 1, 11))
    patch_charges(
        monkeypatch,
        "company_midnight",
        lambda db, t, day: datetime(day.year, day.month, day.day, tzinfo=UTC),
    )
    patch_charges(monkeypatch, "_cadence_from", lambda _v: None)
    patch_charges(
        monkeypatch, "invoice_period", lambda **_k: SimpleNamespace(ends_at=END)
    )
    row = _row(ends_at=ends)
    found = charges._used_part(None, TENANT, contract, None, row)
    assert found == (ends if cut else None)


@pytest.mark.parametrize(("later", "newest"), [(None, True), (uuid.uuid4(), False)])
def test_only_the_newest_period_keeps_the_service_on(later, newest) -> None:
    db = SimpleNamespace(scalar=lambda _q: later)
    assert charges._newest(db, TENANT, _row()) is newest


def test_after_nothing_more_is_billed_again_is_not_promised(monkeypatch) -> None:
    """The run passes such a service, so "yes" would never be billed."""
    row = _row()
    contract = SimpleNamespace(
        id=row.contract_id, status="ended", end_owed=False, nothing_more_at=START
    )
    found = iter([row, contract])
    db = SimpleNamespace(
        scalars=lambda _q: (
            lambda value: SimpleNamespace(
                one_or_none=lambda: value, one=lambda: value
            )
        )(next(found))
    )
    key = charges._key(row.contract_line_key, 3)
    assert charges.answer_voided(db, TENANT, key, True, uuid.uuid4(), "x") is False
    assert not row.ask_again
