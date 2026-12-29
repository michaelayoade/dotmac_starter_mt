"""An upgrade whose difference bounces (D-669). Made-up amounts: 10,000 a
period upgraded to 16,000 on the 11th of April, 4,000 due for the days left;
the bank takes it back on the 12th; three days of warning.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import plan_change, upgrade_back

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


@pytest.mark.parametrize(
    ("went", "amounts", "newest", "unpaid"),
    [
        (["4000"], [], None, True),
        (["4000", "0"], ["4000.00"], "waiting", True),
        (["4000", "0"], ["4000.00"], "paid", False),
        (["0"], [], None, False),
    ],
    ids=["just bounced", "asked and waiting", "paid before the day", "never went"],
)
def test_what_is_unpaid(monkeypatch, went, amounts, newest, unpaid) -> None:
    patch_charges(monkeypatch, "change_charge", lambda *a: "base")
    patch_charges(monkeypatch, "_unclear", lambda *a: Decimal(0))
    patch_charges(monkeypatch, "_went_back", lambda db, t, b, n: Decimal(went[n]))
    patch_charges(monkeypatch, "_version_key", lambda base, n: n)
    patch_charges(
        monkeypatch,
        "charge_state",
        lambda db, t, key: None,
        raising=False,
    )
    monkeypatch.setattr(
        upgrade_back,
        "charge_state",
        lambda db, t, n: SimpleNamespace(
            state=newest if n else "taken_back", bounced_at=None if n else _at(4, 12)
        ),
    )
    change = SimpleNamespace(asked_again=amounts, closed=False)
    found = upgrade_back.bounced_unpaid(None, TENANT, change)
    assert (found is not None) is unpaid


def _world(
    monkeypatch, *, postpaid=False, back_on=None, later=False, ends=None, again=False
):
    key, dearer, cheaper = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        status="active",
        billing_account_id=uuid.uuid4(),
        customer_id=None,
        description="Plan 20",
    )
    change = SimpleNamespace(
        id=uuid.uuid4(),
        state="applied",
        contract_line_key=key,
        offer_version_id=dearer,
        changed_at=_at(4, 11),
        old_price=Decimal(10000),
        new_price=Decimal(16000),
        asked_spans=[],
        days_moved=0,
        period_ends_at=ends or _at(5, 1),
        back_on=back_on,
        back_told_at=None,
        booked=True,
        closed=False,
    )
    held = SimpleNamespace(
        contract_line_key=key,
        offer_version_id=dearer,
        quantity=1,
        description="Plan 20",
    )
    old = SimpleNamespace(
        contract_line_key=key, offer_version_id=cheaper, description="Plan 10"
    )
    found = [contract, change]
    db = SimpleNamespace(scalar=lambda *a: found.pop(0), flush=lambda: None)
    written: list = []
    monkeypatch.setattr(
        upgrade_back,
        "needs_period",
        stand_in(upgrade_back.needs_period, lambda *a: postpaid),
    )
    monkeypatch.setattr(
        upgrade_back,
        "lock_account",
        stand_in(upgrade_back.lock_account, lambda *a: None),
    )
    monkeypatch.setattr(
        upgrade_back,
        "bounced_unpaid",
        stand_in(upgrade_back.bounced_unpaid, lambda *a: _at(4, 12)),
    )
    monkeypatch.setattr(upgrade_back, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(upgrade_back, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        upgrade_back,
        "line_input",
        stand_in(upgrade_back.line_input, lambda line, **k: line),
    )
    monkeypatch.setattr(upgrade_back, "_WARNING", [])
    monkeypatch.setattr(
        upgrade_back,
        "lock_contracts",
        stand_in(upgrade_back.lock_contracts, lambda *a: None),
    )
    patch_charges(monkeypatch, "held_instead", lambda db, t, line: line)
    monkeypatch.setattr(
        upgrade_back, "paid_later", stand_in(upgrade_back.paid_later, lambda *a: later)
    )
    monkeypatch.setattr(
        upgrade_back,
        "changed_since",
        stand_in(upgrade_back.changed_since, lambda *a: again),
    )
    monkeypatch.setattr(
        plan_change,
        "_effective",
        stand_in(
            plan_change._effective,
            lambda *a: SimpleNamespace(id=uuid.uuid4(), starts_at=_at(4, 11)),
        ),
    )
    monkeypatch.setattr(
        plan_change, "_lines", stand_in(plan_change._lines, lambda *a: [held])
    )
    monkeypatch.setattr(
        plan_change,
        "_write_again",
        stand_in(plan_change._write_again, lambda *a, **k: written.append(k["lines"])),
    )
    patch_charges(monkeypatch, "_versions", lambda *a: [])
    patch_charges(monkeypatch, "_in_force", lambda *a: SimpleNamespace(id=cheaper))
    patch_charges(monkeypatch, "_line", lambda *a: old)
    patch_charges(monkeypatch, "_setting", lambda *a: 3)
    patch_charges(monkeypatch, "_live_rates", lambda *a: [Decimal(0)])
    return db, contract, change, old, written


def _run(db, day: int) -> bool:
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="job", now=_at(4, day))
    return upgrade_back.take_back_unpaid(ctx, uuid.uuid4())


def test_before_the_day_all_stays(monkeypatch) -> None:
    db, contract, change, _old, written = _world(monkeypatch)
    assert _run(db, 13) is False
    assert (change.state, change.back_on, written) == ("applied", date(2026, 4, 16), [])
    assert contract.description == "Plan 20"


def test_on_the_day_the_old_terms_are_written_and_nothing_is_owed(
    monkeypatch,
) -> None:
    db, contract, change, old, written = _world(monkeypatch, back_on=date(2026, 4, 15))
    assert _run(db, 16) is True
    assert written == [(old,)]
    assert (change.state, change.closed, change.booked) == ("lapsed", True, True)
    assert contract.description == "Plan 10"


def test_who_pays_after_use_keeps_the_change(monkeypatch) -> None:
    db, _contract, change, _old, written = _world(monkeypatch, postpaid=True)
    assert _run(db, 30) is False
    assert (change.state, written) == ("applied", [])


def test_a_later_period_paid_at_the_dearer_price_keeps_the_change(monkeypatch) -> None:
    """D-724: May paid at 16,000; April's 4,000 bounced: it is dropped."""
    db, contract, change, _old, written = _world(monkeypatch, later=True)
    assert _run(db, 16) is False
    assert (change.state, change.closed, written) == ("applied", True, [])
    assert contract.description == "Plan 20"


def test_a_paid_again_difference_forgets_the_first_day(monkeypatch) -> None:
    """D-722: a second bounce gets its own message and its own day."""
    db, _contract, change, _old, _written = _world(
        monkeypatch, back_on=date(2026, 4, 15)
    )
    change.back_told_at = _at(4, 12)
    monkeypatch.setattr(
        upgrade_back,
        "bounced_unpaid",
        stand_in(upgrade_back.bounced_unpaid, lambda *a: None),
    )
    assert _run(db, 20) is False
    assert (change.back_on, change.back_told_at) == (None, None)


def test_the_named_day_is_never_after_the_paid_period(monkeypatch) -> None:
    """D-723: bounced on 12 April, the period ends on the 13th."""
    db, _contract, change, _old, written = _world(monkeypatch, ends=_at(4, 13))
    assert _run(db, 12) is False
    assert (change.back_on, written) == (date(2026, 4, 13), [])


@pytest.mark.parametrize("ends", [13, 16], ids=["its last day", "over"])
def test_at_the_end_of_the_period_the_old_terms_are_written(monkeypatch, ends) -> None:
    db, _contract, change, old, written = _world(monkeypatch, ends=_at(4, ends))
    assert _run(db, 16) is True
    assert written == [(old,)]
    assert (change.state, change.closed) == ("lapsed", True)


@pytest.mark.parametrize(
    ("state", "went", "counts"),
    [("paid", False, True), ("invoiced", True, False), ("waiting", False, False)],
)
def test_only_money_that_is_in_counts(monkeypatch, state, went, counts) -> None:
    dearer = uuid.uuid4()
    row = SimpleNamespace(contract_version_id=uuid.uuid4(), free=False)
    patch_charges(
        monkeypatch, "_line", lambda *a: SimpleNamespace(offer_version_id=dearer)
    )
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(state=state, money_went_back=went),
    )
    change = SimpleNamespace(
        paid_number=1, contract_line_key=uuid.uuid4(), offer_version_id=dearer
    )
    db = SimpleNamespace(scalars=lambda *a: [row])
    assert upgrade_back.paid_later(db, TENANT, change) is counts


def test_a_later_change_to_the_same_plan_is_not_taken_back(monkeypatch) -> None:
    """D-726: up, down, up again and paid: the first bounce leaves it alone."""
    db, _contract, change, _old, written = _world(
        monkeypatch, back_on=date(2026, 4, 15), again=True
    )
    assert _run(db, 16) is False
    assert (change.state, change.closed, written) == ("applied", False, [])


def test_where_later_terms_stand_nothing_is_written(monkeypatch) -> None:
    """D-726: a cheaper plan is agreed for 1 May; on 16 April the upgrade still
    lapses, on the terms that run today."""
    db, contract, change, _old, written = _world(monkeypatch, back_on=date(2026, 4, 15))
    later = SimpleNamespace(id=uuid.uuid4(), starts_at=_at(5))
    monkeypatch.setattr(
        plan_change, "_effective", stand_in(plan_change._effective, lambda *a: later)
    )
    assert _run(db, 16) is True
    assert written == []
    assert (change.state, contract.description) == ("lapsed", "Plan 10")


def test_later_terms_with_the_dear_line_are_written_again(monkeypatch) -> None:
    """D-934: a paid extra from 1 May copied the dear line."""
    db, _contract, change, old, written = _world(monkeypatch, back_on=date(2026, 4, 15))
    later = SimpleNamespace(id=uuid.uuid4(), starts_at=_at(5))
    monkeypatch.setattr(
        plan_change, "_effective", stand_in(plan_change._effective, lambda *a: later)
    )
    dear = SimpleNamespace(
        contract_line_key=change.contract_line_key,
        offer_version_id=change.offer_version_id,
        quantity=1,
        description="Plan 20",
    )
    extra = SimpleNamespace(contract_line_key=uuid.uuid4())
    monkeypatch.setattr(
        plan_change, "_lines", stand_in(plan_change._lines, lambda *a: [dear, extra])
    )
    patch_charges(monkeypatch, "held_instead", lambda *a: old)
    assert _run(db, 16) is True
    assert written == [(old, extra)]
