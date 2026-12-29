"""What lies unused on a part goes back by the task, and the line says it.
Stand-ins for the records. Not run."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import pay_for_others as others
from dotmac_kernel.testing.stand_ins import stand_in


def _asked(monkeypatch, *, stands: str, free: str, closed: bool = False):
    """``give_part_back`` against stand-ins: what was run and told, in order."""
    part = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        billing_account_id=uuid4(),
        amount=Decimal("100"),
    )
    line = SimpleNamespace(
        id=uuid4(),
        state=others.PartState.PAID,
        amount_paid=Decimal("100"),
        why=None,
    )
    payer = uuid4()
    asked: list = []
    left = [Decimal(stands), Decimal(stands) - Decimal(free)]
    monkeypatch.setattr(
        others.passing,
        "stands_for",
        stand_in(others.passing.stands_for, lambda *a: left.pop(0)),
    )
    monkeypatch.setattr(
        others.passing,
        "unused_of",
        stand_in(others.passing.unused_of, lambda *a: Decimal(free)),
    )
    monkeypatch.setattr(others.passing, "line_of", lambda one: str(line.id))
    monkeypatch.setattr(
        others.passing,
        "parts_of_line",
        stand_in(others.passing.parts_of_line, lambda *a: [part]),
    )
    monkeypatch.setattr(
        others.passing,
        "lock_accounts",
        stand_in(
            others.passing.lock_accounts,
            lambda *a: {
                payer: SimpleNamespace(closed_on=datetime.now(UTC) if closed else None)
            },
        ),
    )
    monkeypatch.setattr(
        others,
        "_job_run",
        stand_in(others._job_run, lambda ctx, name, *a: asked.append(name)),
    )
    monkeypatch.setattr(
        others,
        "_tell",
        stand_in(
            others._tell, lambda ctx, row, said, amounts, **k: asked.append(amounts)
        ),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(
            get=lambda *a: part, scalar=lambda *a: line, flush=lambda: None
        ),
        tenant_id=part.tenant_id,
        now=datetime.now(UTC),
    )
    done = others.give_part_back(ctx, part.id, payer)
    return done, line, asked


@pytest.mark.parametrize(
    ("free", "state", "paid", "why"),
    [
        ("40", "paid", "60", "Part was given back"),
        ("100", "taken_back", "0", "Given back"),
    ],
)
def test_what_is_unused_goes_back_and_the_line_says_it(
    monkeypatch, free, state, paid, why
):
    done, line, asked = _asked(monkeypatch, stands="100", free=free)
    assert done
    assert asked == ["billing.payment.give_part_back", {"amount": Decimal(free)}]
    assert (str(line.state), line.amount_paid, line.why) == (state, Decimal(paid), why)


@pytest.mark.parametrize(
    "case",
    [
        {"stands": "100", "free": "0"},
        {"stands": "0", "free": "40"},
        {"stands": "100", "free": "40", "closed": True},
    ],
    ids=["nothing unused", "nothing stands", "the payer's account is closed"],
)
def test_nothing_moves(monkeypatch, case):
    done, line, asked = _asked(monkeypatch, **case)
    assert not done and asked == []
    assert (str(line.state), line.amount_paid) == ("paid", Decimal("100"))


def test_the_task_alone_holds_the_right_to_give_back():
    from dotmac_billing.declared import COMMANDS

    assert COMMANDS["billing.payment.give_part_back"][2] == ()
