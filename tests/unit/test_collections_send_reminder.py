"""A reminder a person sends: one message naming what is overdue, by the run's
own road, and never while a payment is in doubt."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_collections import chasing
from dotmac_collections.chasing_models import Handling

NOW = datetime(2026, 3, 10, 9, tzinfo=UTC)


def _debt(days_late: int) -> chasing.Debt:
    return chasing.Debt(
        "dotmac-billing",
        f"document:{days_late}",
        uuid4(),
        f"INV-{days_late}",
        uuid4(),
        "acct",
        "billing-account:x",
        NOW - timedelta(days=days_late),
        "NGN 1.00",
        7,
        None,
    )


class _Database:
    """Enough of a session to take a day."""

    def begin_nested(self):
        return nullcontext()

    def add(self, row) -> None:
        pass

    def delete(self, row) -> None:
        pass

    def flush(self) -> None:
        pass


def _send(
    monkeypatch,
    debts,
    *,
    under_way=False,
    handling=Handling.CHASING,
    on=True,
    told=False,
):
    sent: list[tuple[str, str]] = []
    case = SimpleNamespace(
        handling=handling,
        subject_ref="billing-account:x",
        arrangement_broken=None,
        warned={d.ref: "2026-03-01" for d in debts},
    )
    plan = SimpleNamespace(on=on, stop=False)
    monkeypatch.setattr(chasing, "_never_by_itself", lambda *a: False)
    monkeypatch.setattr(
        chasing,
        "calendar_for",
        lambda *a: SimpleNamespace(is_working=lambda day: True),
    )
    monkeypatch.setattr(chasing, "_told_since", lambda *a, _said=told: _said)
    monkeypatch.setattr(chasing, "resolve", lambda *a, **k: 1)
    monkeypatch.setattr(chasing, "plan_of", lambda *a: plan)
    monkeypatch.setattr(chasing, "last_restore", lambda db: None)  # never restored
    monkeypatch.setattr(chasing, "open_case", lambda *a: case)
    monkeypatch.setattr(chasing, "_held_by_others", lambda *a: False)
    monkeypatch.setattr(chasing, "company_day", lambda db, t, at: at.date())
    monkeypatch.setattr(chasing, "late_days", lambda *a: 0)
    monkeypatch.setattr(
        chasing,
        "arrangement_cover",
        lambda *a: chasing.Cover(frozenset(), frozenset()),
    )
    monkeypatch.setattr(chasing, "_disputed", lambda *a: set())
    monkeypatch.setattr(chasing, "debts_of", lambda *a: tuple(debts))
    monkeypatch.setattr(chasing, "under_way", lambda *a, _said=under_way: _said)
    monkeypatch.setattr(
        chasing,
        "_tell",
        lambda db, t, step, key, lines, now: sent.append(
            (tuple(x.debt.number for x in lines), key)
        )
        or 1,
    )
    return chasing.remind_now(_Database(), uuid4(), uuid4(), NOW), sent


def test_one_message_names_every_overdue_invoice(monkeypatch) -> None:
    debts = [_debt(1), _debt(4)]
    why, sent = _send(monkeypatch, debts)
    assert why == ""
    # oldest first, under the customer's day (no customer named: the account's)
    assert sent == [(("INV-4", "INV-1"), f"{debts[1].account_id}:overdue:2026-03-10")]


@pytest.mark.parametrize(
    "kwargs, why",
    [
        ({"under_way": True}, "payment_in_doubt"),
        ({"told": True}, "already_reminded"),
        ({"handling": Handling.PAUSED}, "paused"),
        ({"on": False}, "off"),
    ],
)
def test_nothing_is_sent(monkeypatch, kwargs: dict, why: str) -> None:
    assert _send(monkeypatch, [_debt(4)], **kwargs) == (why, [])


def test_nothing_owed_sends_nothing(monkeypatch) -> None:
    assert _send(monkeypatch, []) == ("nothing_owed", [])
