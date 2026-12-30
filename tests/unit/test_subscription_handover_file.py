"""The file of what another system charged: handed in twice, and with a wrong
line. Not run: testing is off."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import handover_file

CONTEXT = SimpleNamespace(db=None, tenant_id=uuid.uuid4())
LINE = str(uuid.uuid4())


def _record(*rows: dict[str, str]) -> SimpleNamespace:
    plain = {
        "reference": "theirs-1",
        "service": "S-1",
        "answer": "last_day",
        "why": "their books",
    }
    made = [plain | row for row in rows]
    return SimpleNamespace(first=made[0], rows=made)


@pytest.fixture
def contract(monkeypatch) -> SimpleNamespace:
    found = SimpleNamespace(id=uuid.uuid4())
    monkeypatch.setattr(
        handover_file, "_contract", stand_in(handover_file._contract, lambda *a: found)
    )
    return found


def _used(monkeypatch, digest: str | None) -> None:
    row = None if digest is None else SimpleNamespace(digest=digest)
    monkeypatch.setattr(
        handover_file,
        "by_reference",
        stand_in(handover_file.by_reference, lambda *a: row),
    )


def test_the_same_file_again_does_nothing(monkeypatch, contract) -> None:
    record = _record({"last_day": "2027-01-14"})
    said = handover_file._said(record)
    _used(monkeypatch, handover_file.digest(contract.id, said))

    assert handover_file._check(CONTEXT, record) == []
    assert handover_file._exists(CONTEXT, record) is True


def test_a_reference_that_now_says_another_day(monkeypatch, contract) -> None:
    said = handover_file._said(_record({"last_day": "2027-01-14"}))
    _used(monkeypatch, handover_file.digest(contract.id, said))
    record = _record({"last_day": "2027-01-20"})

    (issue,) = handover_file._check(CONTEXT, record)

    assert issue.field == "reference"
    assert handover_file._exists(CONTEXT, record) is False


@pytest.mark.parametrize(
    ("rows", "field"),
    [
        ([{"last_day": "2027-01-14"}, {"line": LINE}], "last_day"),
        (
            [
                {"line": LINE, "last_day": "2027-01-14"},
                {"line": LINE, "last_day": "2027-01-31"},
            ],
            "line",
        ),
    ],
    ids=["a line without a day", "a line twice"],
)
def test_a_wrong_line_is_refused(monkeypatch, contract, rows, field) -> None:
    _used(monkeypatch, None)

    (issue,) = handover_file._check(CONTEXT, _record(*rows))

    assert issue.field == field


def test_a_line_that_is_no_line_is_kept_to_be_refused() -> None:
    said = handover_file._said(
        _record({"line": "the second one", "last_day": "2027-01-14"})
    )

    assert list(said.lines) == [uuid.UUID(int=0)] and said.day is None


def test_the_file_asks_the_right_to_say_who_charges_alone() -> None:
    kind = handover_file.HANDOVER_KIND

    assert kind.permission == "subscriptions.charged_elsewhere.say"
    assert not kind.also
