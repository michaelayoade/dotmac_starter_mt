"""The same receipt after the approval (D-1969). Not run.

SQLite; Files and the notice are stood in, the payment is set on the liability
row, not booked.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_expenses import (
    ClaimStatus,
    cards,
    claim_expiry,
    claim_received,
    leaver_returns,
    money,
    paid_notices,
    service,
)
from dotmac_expenses.claim_records import ClaimReceived, ReceivedState
from dotmac_expenses.manifest import module
from dotmac_kernel.lists import ActionRefused, SaidRefusal
from sqlalchemy import update
from sqlalchemy.orm import Session

from tests.unit.test_claims_received_receipts import (
    NOT_HERE,
    _approved_typed,
    _approved_without,
    _claim_of,
    _file,
    _files,
    _hand_in,
    _late,
    _liability,
    _money_out,
    _needing,
    _said,
    _sent,
)
from tests.unit.test_expense_claim_received_flow import _world
from tests.unit.test_expenses_approvals import (
    ADA,
    FIONA,
    NOW,
    TENANT,
    Organisation,
    _vote,
    db,
    org,
)

__all__ = ["_files", "_world", "db", "org"]


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    said: list[list[str]] = []
    monkeypatch.setattr(
        claim_received,
        "_SAME_TOLD",
        [lambda db, row, claim, others, keys: said.append([x.gone for x in others])],
    )
    return said


def _paid(db: Session, claim: Any) -> None:
    owed = _liability(db, claim)
    owed.amount_settled, owed.status = Decimal(100), "settled"
    db.flush()


def _both(db: Session, org: Organisation, *, pay: bool) -> tuple[Any, Any]:
    """A received claim approved without its receipt, a claim typed here with
    that receipt, approved and maybe paid; then the receipt arrives."""
    row, category = _approved_without(db, org)
    typed = _approved_typed(db, org)
    if pay:
        _paid(db, typed)
    _late(db, category, row)
    claim_received.compare_row(db, row)
    db.flush()
    return row, typed


def _press(db: Session, row: Any, **values: str) -> None:
    ctx = SimpleNamespace(
        db=db, tenant_id=TENANT, now=NOW, actor=SimpleNamespace(id=FIONA)
    )
    claim_received.another_expense(ctx, row.id, values)


@pytest.mark.parametrize("pay", [False, True])
def test_the_other_claim_is_named_and_told_once(
    db: Session, org: Organisation, told: list[list[str]], pay: bool
) -> None:
    row, typed = _both(db, org, pay=pay)
    gone = "paid" if pay else "not paid"
    assert f"{typed.reference} ({gone})" in row.same_receipt
    assert claim_received.USED_TWICE in row.note
    assert claim_received.why_not_paid_twice(db, TENANT, row.claim_id)
    # the same evidence again
    claim_received.compare_row(db, row)
    claim_received.compare(db, TENANT, row.claim_id)
    assert told == [[gone]]
    # nothing was taken from anybody
    assert _claim_of(db, row).status == ClaimStatus.APPROVED


def test_paid_there_and_here_the_way_back_is_said(
    db: Session, org: Organisation, told: list[list[str]]
) -> None:
    row, category = _approved_without(db, org)
    typed = _approved_typed(db, org)
    _paid(db, typed)
    row.ended_there = "paid"
    _late(db, category, row)
    claim_received.compare_row(db, row)
    assert "record what was paid there" in row.same_receipt
    assert told == [["paid"]]


def test_paid_before_a_restore_and_the_file_comes_later(
    db: Session, org: Organisation, told: list[list[str]]
) -> None:
    typed = _approved_typed(db, org)
    row = _said(db, ReceivedState.PAID_BEFORE)
    claim_received.compare_row(db, row)
    assert typed.reference in row.same_receipt and told == [["not paid"]]


def test_a_person_says_they_differ_once(
    db: Session,
    org: Organisation,
    monkeypatch: pytest.MonkeyPatch,
    told: list[list[str]],
) -> None:
    row, typed = _both(db, org, pay=False)
    with pytest.raises(SaidRefusal):
        _press(db, row, why_different="")
    with pytest.raises(SaidRefusal):
        _press(db, row, why_different="two trips", other_claim="CL-none")
    _press(db, row, why_different="two trips")
    assert row.same_receipt is None and "two trips" in row.note
    assert next(iter(row.receipts_apart.values())).endswith(": two trips")
    theirs = _claim_of(db, row)
    for claim in (typed, theirs):
        assert _money_out(db, monkeypatch, claim) == ["", "", ""]
    with pytest.raises(ActionRefused):
        _press(db, row, why_different="again")
    assert len(told) == 1


def test_a_receipt_nobody_else_holds_names_nothing(
    db: Session, org: Organisation, told: list[list[str]]
) -> None:
    row, _ = _both(db, org, pay=False)
    _press(db, row, why_different="two trips")
    other = _claim_of(db, row)
    assert claim_received.why_not_paid_twice(db, TENANT, other.id) == ""
    row.files_taken = {**row.files_taken, "f2": str(_file("b" * 64))}
    db.flush()
    claim_received.compare_row(db, row)
    assert row.same_receipt is None  # nothing else holds it


def test_the_approval_taken_back_no_claim_stays_named(
    db: Session, org: Organisation
) -> None:
    row, _ = _both(db, org, pay=False)
    _claim_of(db, row).status = ClaimStatus.APPROVAL_WITHDRAWN
    db.flush()
    claim_received.compare_row(db, row)
    assert row.same_receipt is None


def test_lines_changed_here_it_is_held_all_the_same(
    db: Session, org: Organisation
) -> None:
    row, _ = _both(db, org, pay=False)
    row.lines = [*row.lines, row.lines[0]]
    db.flush()
    assert claim_received.why_not_paid_twice(db, TENANT, row.claim_id)


def _two_sent(db: Session, org: Organisation) -> tuple[Any, Any]:
    """Two received claims, approved: the first with its receipt on its line,
    the second without it."""
    category = _needing(db, "warn")
    first = _sent(db, category, "f1", other="x3", number="C-3")
    first.files_taken = {"f1": str(_file())}
    assert _hand_in(db, first), first.waits
    second = _sent(db, category, "f1", files=[], other="x4", number="D-4")
    assert _hand_in(db, second), second.waits
    for row in (first, second):
        _vote(db, org, _claim_of(db, row), FIONA)
    return first, second


def _arrives(db: Session, row: Any) -> None:
    """The second one's receipt, the same content, after its approval."""
    category = _needing(db, "warn")
    _sent(db, category, "f1", other="x4", number="D-4")
    row.files_taken = {"f1": str(_file())}
    db.flush()
    _hand_in(db, row)
    claim_received.compare_row(db, row)
    db.flush()


@pytest.mark.parametrize("how", ["paid here", "paid there"])
def test_its_own_receipt_on_its_line_the_other_one_paid(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    first, second = _two_sent(db, org)
    if how == "paid here":
        _paid(db, _claim_of(db, second))
    elif how == "paid there":
        second.ended_there = "paid"
    _arrives(db, second)
    said = _money_out(db, monkeypatch, _claim_of(db, first))
    assert len(said) == 3 and all(NOT_HERE in x for x in said), said


def test_its_own_receipt_on_its_line_the_other_one_paid_before_a_restore(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    category = _needing(db, "warn")
    first = _sent(db, category, "f1", other="x3", number="C-3")
    first.files_taken = {"f1": str(_file())}
    assert _hand_in(db, first), first.waits
    _vote(db, org, _claim_of(db, first), FIONA)
    second = _sent(db, category, "f1", other="x4", number="D-4")
    second.files_taken = {"f1": str(_file())}
    second.standing = ReceivedState.PAID_BEFORE  # it has no claim of ours
    db.flush()
    said = _money_out(db, monkeypatch, _claim_of(db, first))
    assert len(said) == 3 and all(NOT_HERE in x for x in said), said


def test_its_own_receipt_on_its_line_the_other_one_withdrawn(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _two_sent(db, org)
    _arrives(db, second)
    _claim_of(db, second).status = ClaimStatus.APPROVAL_WITHDRAWN
    db.flush()
    assert _money_out(db, monkeypatch, _claim_of(db, first)) == ["", "", ""]


def test_its_own_receipt_on_its_line_said_to_differ(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _two_sent(db, org)
    _arrives(db, second)
    _press(db, second, why_different="two trips")
    for row in (first, second):
        assert _money_out(db, monkeypatch, _claim_of(db, row)) == ["", "", ""]


def test_nobody_frees_their_own_claim_by_pressing_on_the_other(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, _ = _both(db, org, pay=False)
    somebody = uuid.uuid4()
    row.claimant_party = _claim_of(db, row).claimant_party_id = somebody
    db.flush()
    holding = [SimpleNamespace(id=ADA), SimpleNamespace(id=FIONA)]
    monkeypatch.setattr(claim_received, "holders", lambda *a: holding)
    ctx = SimpleNamespace(
        db=db, tenant_id=TENANT, now=NOW, actor=SimpleNamespace(id=ADA)
    )
    values = {"why_different": "two trips"}
    with pytest.raises(SaidRefusal, match="your own claim"):
        claim_received.another_expense(ctx, row.id, values)
    assert row.receipts_apart is None
    del holding[1]  # nobody else holds the right
    claim_received.another_expense(ctx, row.id, values)
    assert row.receipts_apart


def test_a_notice_that_failed_is_said_at_the_next_run(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def tell(*a: Any) -> bool:
        asked.append(1)
        return len(asked) > 1

    monkeypatch.setattr(claim_received, "_SAME_TOLD", [tell])
    row, _ = _both(db, org, pay=False)
    assert asked == [1] and row.same_receipt and not row.same_receipt_seen
    claim_received.compare_row(db, row)
    assert len(asked) == 2 and row.same_receipt_seen
    claim_received.compare_row(db, row)
    assert len(asked) == 2


def test_without_a_file_it_is_compared_once(db: Session, org: Organisation) -> None:
    row, _ = _approved_without(db, org)
    claim_received.compare_row(db, row)
    db.flush()
    assert row.same_receipt_seen == {}
    assert row.id not in claim_received._to_compare(db, TENANT)


def test_a_file_taken_after_the_row_was_read_is_compared(
    db: Session, org: Organisation
) -> None:
    row, category = _approved_without(db, org)
    typed = _approved_typed(db, org)
    _sent(db, category, "f1")
    db.flush()
    assert not any(row.files_taken.values())
    # another transaction takes the file: what was read here does not change
    db.execute(
        update(ClaimReceived)
        .where(ClaimReceived.id == row.id)
        .values(files_taken={"f1": str(_file())})
        .execution_options(synchronize_session=False)
    )
    claim_received.compare(db, TENANT, row.claim_id)
    assert typed.reference in (row.same_receipt or "")


def test_the_notice_promises_only_what_can_be_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # composing registers the tellers for the whole process: not from a case
    for owner, name in (
        (money, "use_paid_notice"),
        (money, "use_paid_twice_notice"),
        (money, "use_taken_back_notice"),
        (cards, "use_private_notice"),
        (claim_received, "use_same_receipt_notice"),
        (claim_expiry, "use_teller"),
        (leaver_returns, "use_teller"),
    ):
        monkeypatch.setattr(owner, name, lambda *a: None)
    said = [
        x.entry.body
        for x in paid_notices.with_paid_notices(module).contributions
        if getattr(x.entry, "code", "") == "expenses.same_receipt"
        and hasattr(x.entry, "body")
    ]
    assert said and all("Nothing unpaid" not in x for x in said)
    assert all("is asked back there" in x for x in said)


def test_asking_waits_on_no_content_and_comparing_does(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, _ = _both(db, org, pay=False)
    row.lines = [*row.lines, row.lines[0]]  # its lines were changed here
    db.flush()
    taken: list[str] = []
    monkeypatch.setattr(
        service, "wait_on_content", lambda db, tenant, sha256: taken.append(sha256)
    )
    assert claim_received.why_not_paid_twice(db, TENANT, row.claim_id)
    assert taken == []
    claim_received.compare_row(db, row)
    assert taken


@pytest.mark.parametrize("ended_there", [None, "paid"])
def test_a_claim_written_down_to_nothing_holds_no_receipt(
    db: Session,
    org: Organisation,
    monkeypatch: pytest.MonkeyPatch,
    ended_there: str | None,
) -> None:
    row, typed = _both(db, org, pay=False)
    theirs = _claim_of(db, row)
    owed = _liability(db, theirs)  # approved, paid, undone and taken back
    owed.amount_adjusted, owed.status = -owed.amount, "settled"
    row.ended_there = ended_there
    db.flush()
    claim_received.compare_row(db, row)
    said = _money_out(db, monkeypatch, typed)
    if ended_there == "paid":
        assert all(NOT_HERE in x for x in said), said
    else:
        assert said == ["", "", ""], said


@pytest.mark.parametrize("ended_there", [None, "paid"])
def test_a_claim_written_down_to_nothing_is_not_said_to_be_held(
    db: Session,
    org: Organisation,
    told: list[list[str]],
    ended_there: str | None,
) -> None:
    row, category = _approved_without(db, org)
    typed = _approved_typed(db, org)
    owed = _liability(db, _claim_of(db, row))  # paid, undone and taken back
    owed.amount_adjusted, owed.status = -owed.amount, "settled"
    db.flush()
    _late(db, category, row)
    row.ended_there = ended_there
    db.flush()
    claim_received.compare_row(db, row)
    db.flush()
    if ended_there == "paid":
        assert typed.reference in (row.same_receipt or "") and told
    else:
        assert row.same_receipt is None and told == []
        assert row.id not in claim_received._to_compare(db, TENANT)
