"""One payment for several customers, what is chosen and held: what a line may
be, what a bounced payment does to it, and one waiting line an invoice."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_billing import passing
from dotmac_billing import pay_for_others as others
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.errors import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

PAYER = SimpleNamespace(id=uuid4(), currency="NGN", customer_id=uuid4())
THEIRS = SimpleNamespace(id=uuid4(), customer_id=uuid4())


def _invoice(**changed) -> SimpleNamespace:
    said = {
        "id": uuid4(),
        "document_kind": "invoice",
        "issued_at": datetime(2027, 3, 1, tzinfo=UTC),
        "billing_account_id": THEIRS.id,
        "currency": "NGN",
        "minor_units": 2,
    }
    return SimpleNamespace(**(said | changed))


def _asked(monkeypatch, invoice, amount, *, agreed=True, room="100", waiting=None):
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda statement: waiting), tenant_id=uuid4()
    )
    monkeypatch.setattr(
        others, "_account", stand_in(others._account, lambda *a: THEIRS)
    )
    monkeypatch.setattr(others, "_agreed", stand_in(others._agreed, lambda *a: agreed))
    monkeypatch.setattr(
        others,
        "open_to_pay",
        stand_in(others.open_to_pay, lambda *a: (Decimal(room), Decimal(room))),
    )
    return others.part_problem(ctx, PAYER, invoice, Decimal(amount))


def test_an_agreed_open_invoice_can_be_paid_in_part(monkeypatch) -> None:
    assert _asked(monkeypatch, _invoice(), "40.00") is None


@pytest.mark.parametrize(
    ("invoice", "amount", "asked", "said"),
    [
        (_invoice(issued_at=None), "40", {}, others.NOT_OPEN),
        (_invoice(billing_account_id=PAYER.id), "40", {}, others.OWN_INVOICE),
        (_invoice(currency="USD"), "40", {}, others.OTHER_CURRENCY),
        (_invoice(), "40", {"agreed": False}, others.NOT_AGREED),
        (_invoice(), "0", {}, others.NOT_EXACT),
        (_invoice(), "1.001", {}, others.NOT_EXACT),
        (_invoice(), "101", {}, others.TOO_MUCH),
        (_invoice(), "1", {"room": "0"}, others.NOT_OPEN),
        (_invoice(), "40", {"waiting": uuid4()}, others.ON_ANOTHER),
    ],
)
def test_what_a_line_is_refused_for(monkeypatch, invoice, amount, asked, said):
    assert _asked(monkeypatch, invoice, amount, **asked) == said


@pytest.mark.parametrize("state", list(others.PartState))
def test_money_the_bank_takes_back_leaves_only_a_waiting_line_out(state) -> None:
    """The listener leaves the list's status to the task."""
    line = SimpleNamespace(state=state, why=None, list_id=uuid4())
    head = SimpleNamespace(status=others.ListState.WAITING)
    db = SimpleNamespace(
        scalar=lambda statement: str(uuid4()),
        scalars=lambda statement: SimpleNamespace(all=lambda: [line]),
        get=lambda model, key: head if model is others.PaymentForOthers else line,
        flush=lambda: None,
    )
    others.money_taken_back(db, uuid4(), uuid4())
    waited = state == others.PartState.WAITING
    assert line.state == (others.PartState.LEFT_OUT if waited else state)
    assert bool(line.why) is waited
    assert head.status == others.ListState.WAITING  # the task finishes a list


def test_another_modules_hold_is_left_alone() -> None:
    db = SimpleNamespace(scalar=lambda statement: None)
    others.money_taken_back(db, uuid4(), uuid4())  # asks nothing more


def test_an_invoice_waits_on_one_payment_at_a_time() -> None:
    """Two presses at once: the database takes only the first."""
    table = others.PaymentForOthersLine.__table__
    index = next(i for i in table.indexes if i.name.endswith("waiting"))
    said = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "UNIQUE" in said and "invoice_id" in said
    assert "state = 'waiting'" in said


def _job(monkeypatch, *, agreed=True, room="100", held=0, issued=True):
    """``pay_line`` or ``give_up`` against stand-ins: what was asked, in order."""
    line = SimpleNamespace(
        id=uuid4(),
        list_id=uuid4(),
        invoice_id=uuid4(),
        amount=Decimal("40"),
        amount_paid=None,
        state=others.PartState.WAITING,
        why=None,
    )
    asked: list = []
    now = datetime(2027, 3, 10, tzinfo=UTC)
    ctx = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None), tenant_id=uuid4(), now=now
    )
    left = [Decimal(room), Decimal(room) - 40]
    monkeypatch.setattr(
        others, "_ends", stand_in(others._ends, lambda *a: (PAYER, THEIRS))
    )
    monkeypatch.setattr(others, "_waiting", stand_in(others._waiting, lambda *a: line))
    monkeypatch.setattr(
        others, "_agreed_locked", stand_in(others._agreed_locked, lambda *a: agreed)
    )
    monkeypatch.setattr(
        others.passing,
        "lock_accounts",
        stand_in(others.passing.lock_accounts, lambda *a: None),
    )
    monkeypatch.setattr(
        others.money_buttons,
        "_row",
        stand_in(others.money_buttons._row, lambda *a: _invoice()),
    )
    monkeypatch.setattr(others.money_buttons, "_money", lambda amount, _: amount)
    monkeypatch.setattr(
        others,
        "open_to_pay",
        stand_in(others.open_to_pay, lambda *a: (left.pop(0), Decimal(room))),
    )
    if not issued:
        monkeypatch.setattr(
            others.money_buttons,
            "_row",
            stand_in(others.money_buttons._row, lambda *a: _invoice(issued_at=None)),
        )
    monkeypatch.setattr(
        others,
        "_release",
        stand_in(others._release, lambda *a: asked.append("release")),
    )
    monkeypatch.setattr(
        others,
        "_job_run",
        stand_in(others._job_run, lambda ctx, name, *a: asked.append(name)),
    )
    monkeypatch.setattr(others, "_leave_out", lambda ctx, line, why: asked.append(why))
    since = now - timedelta(days=held)
    monkeypatch.setattr(
        others, "_standing", stand_in(others._standing, lambda *a: (uuid4(), since))
    )
    monkeypatch.setattr(others, "resolve", lambda *a, **k: 3)
    return ctx, line, asked


def test_a_waiting_line_is_released_then_paid_in_one_save(monkeypatch) -> None:
    ctx, line, asked = _job(monkeypatch)
    others.pay_line(ctx, line.id)
    assert asked == ["release", "billing.payment.pass_on"]
    assert line.state == others.PartState.PAID and line.amount_paid == 40


@pytest.mark.parametrize("gone", [{"agreed": False}, {"room": "0"}, {"issued": False}])
def test_a_line_that_is_no_longer_open_is_left_out(monkeypatch, gone) -> None:
    ctx, line, asked = _job(monkeypatch, **gone)
    others.pay_line(ctx, line.id)
    assert asked == [others._GONE]


@pytest.mark.parametrize(("held", "let_go"), [(2, False), (3, True)])
def test_a_line_that_keeps_failing_is_let_go_in_time(monkeypatch, held, let_go):
    ctx, line, asked = _job(monkeypatch, held=held)
    others.give_up(ctx, line.id)
    assert asked == ([others._FAILED] if let_go else [])


@pytest.mark.parametrize(
    ("found", "locked", "refused"),
    [
        ([[2], [2]], [[2, 5]], False),
        ([[], [7]], [[5], [7]], False),  # made meanwhile, after in the order
        ([[], [2]], [[5]], True),  # made meanwhile, before in the order
    ],
    ids=["all at once", "a later one", "out of order"],
)
def test_a_bounce_locks_every_account_in_one_order(
    monkeypatch, found, locked, refused
) -> None:
    reads = iter(found)
    taken: list = []
    monkeypatch.setattr(
        others.passing,
        "_parts",
        stand_in(
            others.passing._parts,
            lambda *a: [
                SimpleNamespace(billing_account_id=UUID(int=n)) for n in next(reads)
            ],
        ),
    )
    monkeypatch.setattr(
        others.passing,
        "lock_accounts",
        lambda db, tenant, ids: taken.append(sorted(one.int for one in ids)),
    )
    db = SimpleNamespace(scalar=lambda statement: UUID(int=5))
    scope = TenantScope(uuid4())
    if refused:
        with pytest.raises(ConflictError):
            others.passing.lock_for_bounce(db, scope, uuid4())
    else:
        others.passing.lock_for_bounce(db, scope, uuid4())
    assert taken == locked


@pytest.mark.parametrize(
    ("standing", "state", "paid"),
    [("60", "paid", "60"), ("0", "taken_back", "100")],
)
def test_a_line_with_a_part_still_standing_stays_paid(standing, state, paid) -> None:
    tenant = uuid4()
    line = SimpleNamespace(
        tenant_id=tenant,
        state=others.PartState.PAID,
        amount_paid=Decimal("100"),
        why=None,
    )
    db = SimpleNamespace(get=lambda model, key: line, flush=lambda: None)
    others.part_bounced(db, tenant, str(uuid4()), Decimal(standing))
    assert str(line.state) == state and line.amount_paid == Decimal(paid)


def test_the_list_is_finished_by_a_step_of_the_task_alone() -> None:
    declared = others.PaymentForOthers.__kind__.lifecycle.actions
    finish = next(a for a in declared if a.code == "finish")
    assert finish.job_only and finish.to == others.ListState.ENDED


def test_a_parts_money_is_not_moved_to_anything_else() -> None:
    with pytest.raises(BillingRuleViolation) as refused:
        passing.refuse_part(SimpleNamespace(passed_from_settlement_id=uuid4()))
    assert refused.value.code == "part_money_not_free"
    passing.refuse_part(SimpleNamespace(passed_from_settlement_id=None))
