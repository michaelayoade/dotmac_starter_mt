"""The architect's points before a bank file is used for real and before a
month is closed with "block", and the record of reading private lines."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import bankfile
from dotmac_banking.manifest import module as banking
from dotmac_banking.private_lines import PRIVATE_READ
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payments import month, references
from dotmac_tax.evidence import KEPT_EVIDENCE


def _line() -> SimpleNamespace:
    return SimpleNamespace(
        source_kind="kind",
        source_id=uuid4(),
        amount=Decimal("10.00"),
        currency_code="XXX",
        bank_code="001",
    )


@pytest.mark.parametrize(("now", "stands"), [("111", True), ("222", False)])
def test_a_number_changed_at_the_same_bank_stops_the_line(
    monkeypatch: pytest.MonkeyPatch, now: str, stands: bool
) -> None:
    ready = SimpleNamespace(
        amount=SimpleNamespace(
            amount=Decimal("10.00"), currency=SimpleNamespace(code="XXX")
        ),
        bank_code="001",
    )
    source = SimpleNamespace(read=lambda *a: ready)
    monkeypatch.setattr(bankfile, "ReadyToPayV1", SimpleNamespace)
    monkeypatch.setattr(bankfile, "_source", lambda kind: source)
    monkeypatch.setattr(bankfile, "_number_of", lambda r: now)
    monkeypatch.setattr(
        bankfile, "open_secret_of", stand_in(bankfile.open_secret_of, lambda *a: "111")
    )
    why = bankfile._no_longer_stands(None, uuid4(), _line())  # type: ignore[arg-type]
    assert (why is None) is stands


def test_a_superseded_return_would_keep_its_files() -> None:
    assert "superseded" in KEPT_EVIDENCE.statuses


def test_a_reference_paid_on_no_known_day_is_listed_at_month_end() -> None:
    asked: list[str] = []
    row = SimpleNamespace(amount=Decimal(5), currency_code="XXX", paid_on=None)

    def scalars(query: object) -> list[SimpleNamespace]:
        asked.append(str(query))
        return [row]

    found = month.MONTH_ITEMS.target.open_in(
        SimpleNamespace(scalars=scalars),  # type: ignore[arg-type]
        uuid4(),
        date(2027, 1, 1),
        date(2027, 1, 31),
    )
    assert "paid_on IS NULL" in asked[0]
    assert "no day known" in found[0][0]


def test_recorded_by_hand_closes_a_reference_with_another_amount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        status="paid", booked_at=None, amount_differs=True, not_booked="other"
    )
    monkeypatch.setattr(references, "_locked", lambda ctx, record_id: row)
    monkeypatch.setattr(references, "conflict_savepoint", lambda db: nullcontext())
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), now=datetime.now(UTC))
    with pytest.raises(BadRequestError):
        references.recorded_by_hand(ctx, "x", {"why": "other amount"})  # type: ignore[arg-type]
    said = {"why": "other amount", "recorded_as": "PAY-1"}
    references.recorded_by_hand(ctx, "x", said)  # type: ignore[arg-type]
    assert row.booked_at == ctx.now and row.not_booked is None
    assert row.note == "Recorded by hand as PAY-1"
    with pytest.raises(ConflictError):
        references.recorded_by_hand(ctx, "x", said)  # type: ignore[arg-type]


def test_reading_private_lines_is_a_declared_history_line() -> None:
    assert PRIVATE_READ in banking.audit_actions
