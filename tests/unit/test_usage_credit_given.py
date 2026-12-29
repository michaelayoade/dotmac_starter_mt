"""A credit for extra use is given at the press once there is an invoice, and
the press is refused where there is none yet (D-1232). Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_usage_rating import credits
from dotmac_usage_rating.models import CreditState


def _no_note_port(monkeypatch, given: list) -> None:
    monkeypatch.setattr(credits, "_credit_note", lambda: None)
    monkeypatch.setattr(
        credits, "run_command", lambda ctx, command, said, key: given.append(said)
    )


def _nothing_given(monkeypatch, carried: Decimal, earlier: int = 0) -> None:
    """No credit given before; the line still carries ``carried``."""
    monkeypatch.setattr(
        credits,
        "line_still_carries",
        stand_in(credits.line_still_carries, lambda *a, **k: carried),
    )
    monkeypatch.setattr(
        credits,
        "_credited",
        stand_in(credits._credited, lambda *a: Decimal(earlier)),
    )


def _ctx(quantity: int) -> SimpleNamespace:
    obligation = SimpleNamespace(id=uuid4(), quantity=Decimal(quantity))
    return SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: obligation, flush=lambda: None),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        now=datetime(2030, 2, 10, tzinfo=UTC),
    )


def _credit(gigabytes: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        obligation_id=uuid4(),
        gigabytes=Decimal(gigabytes),
        state=CreditState.waiting,
        decided_by=None,
    )


def _issued(monkeypatch, *, billed, state=None, stopped=False) -> CreditState:
    monkeypatch.setattr(
        credits,
        "get_billed_charge",
        stand_in(credits.get_billed_charge, lambda *a, **k: billed),
    )
    monkeypatch.setattr(
        credits,
        "charge_state",
        stand_in(
            credits.charge_state,
            lambda *a: None if state is None else SimpleNamespace(state=state),
        ),
    )
    monkeypatch.setattr(
        credits, "charge_stopped", stand_in(credits.charge_stopped, lambda *a: stopped)
    )
    credit = _credit(1)
    credits.give(_ctx(10), credit)
    return credit.state


@pytest.mark.parametrize("state", ["waiting", "needs_a_look"])
def test_no_invoice_yet_is_refused(monkeypatch, state) -> None:
    with pytest.raises(credits.NotInvoiced):
        _issued(monkeypatch, billed=None, state=state)


@pytest.mark.parametrize(
    "given",
    [
        {"billed": None, "state": "withdrawn"},
        {"billed": None, "state": "needs_a_look", "stopped": True},
        {"billed": SimpleNamespace(invoice_id=uuid4(), voided=True)},
    ],
    ids=["withdrawn", "stopped", "voided"],
)
def test_no_invoice_ever_is_not_charged(monkeypatch, given) -> None:
    assert _issued(monkeypatch, **given) == CreditState.not_charged


def test_a_credit_is_the_part_of_what_was_invoiced(monkeypatch) -> None:
    """10 GB rated, 4 never asked, 6 invoiced for 600: 2 credited are 200."""
    given: list = []
    billed = SimpleNamespace(
        invoice_id=uuid4(),
        voided=False,
        credited_in_full=False,
        line_id=uuid4(),
        total_amount=Money.of(Decimal("600.00"), currency("NGN")),
    )
    _nothing_given(monkeypatch, Decimal("600.00"))
    monkeypatch.setattr(
        credits,
        "get_billed_charge",
        stand_in(credits.get_billed_charge, lambda *a, **k: billed),
    )
    monkeypatch.setattr(
        credits, "not_asked", stand_in(credits.not_asked, lambda *a: Decimal(4))
    )
    _no_note_port(monkeypatch, given)
    credits.give(_ctx(10), _credit(2))
    assert [said.total.amount for said in given] == [Decimal("200.00")]


@pytest.mark.parametrize(
    ("earlier", "carried", "amount"),
    [
        (0, "322.66", "107.55"),
        (1, "215.11", "107.55"),
        (2, "107.56", "107.56"),
        # a person's own credit note took 50.00 off before: it counts
        (0, "272.66", "57.55"),
        # it already gave more than the use comes to: nothing more
        (0, "200.00", None),
        # a person credited the whole line by hand
        (0, "0.00", None),
    ],
    ids=["first", "second", "last kobo", "hand", "given", "in full"],
)
def test_parts_given_one_at_a_time_add_up_to_the_whole(
    monkeypatch, earlier, carried, amount
) -> None:
    """3 GB invoiced at 300.15 and VAT 22.51, given back a gigabyte at a time."""
    given: list = []
    billed = SimpleNamespace(
        invoice_id=uuid4(),
        voided=False,
        credited_in_full=False,
        line_id=uuid4(),
        total_amount=Money.of(Decimal("322.66"), currency("NGN")),
    )
    monkeypatch.setattr(
        credits,
        "get_billed_charge",
        stand_in(credits.get_billed_charge, lambda *a, **k: billed),
    )
    _nothing_given(monkeypatch, Decimal(carried), earlier)
    monkeypatch.setattr(
        credits, "not_asked", stand_in(credits.not_asked, lambda *a: Decimal(0))
    )
    _no_note_port(monkeypatch, given)
    credit = _credit(1)
    credits.give(_ctx(3), credit)
    assert credit.state == CreditState.credited
    assert [str(said.total.amount) for said in given] == (
        [] if amount is None else [amount]
    )
    assert [said.line_id for said in given] == [billed.line_id] * len(given)


def test_a_credit_whose_note_was_voided_counts_as_not_given(monkeypatch) -> None:
    credit_id, other = uuid4(), uuid4()
    billed = SimpleNamespace(invoice_id=uuid4())
    monkeypatch.setattr(
        credits,
        "get_billed_charge",
        stand_in(credits.get_billed_charge, lambda *a, **k: billed),
    )
    monkeypatch.setattr(
        credits,
        "credit_note_voided",
        stand_in(
            credits.credit_note_voided,
            lambda db, **said: said["source_ref"] == f"usage_credit:{credit_id}",
        ),
    )
    rows = [(credit_id, uuid4()), (other, uuid4())]
    db = SimpleNamespace(execute=lambda *a: SimpleNamespace(all=lambda: rows))
    assert credits.voided(db, uuid4(), True) == [credit_id]
