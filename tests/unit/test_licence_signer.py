"""A licence is asked for on a page and signed apart from it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_licensing import requests, signer, web
from dotmac_licensing.ports import LicensingError


class _Savepoint:
    def __enter__(self) -> None: ...

    def __exit__(self, *gone: object) -> bool:
        return False


def _row(**said: object) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "kind": requests.ISSUE,
        "allocation_ref": str(uuid4()),
        "requested_by": "platform-admin:a",
        "terms": {},
        "done_at": None,
        "failure": None,
    }
    return SimpleNamespace(**{**values, **said})


def _run(
    monkeypatch: pytest.MonkeyPatch,
    rows: tuple[SimpleNamespace, ...],
    *,
    problem: str | None = None,
    per_hour: int = 10,
    before: tuple[SimpleNamespace, ...] = (),
) -> tuple[int, list[tuple[object, str]], list[object]]:
    ended: list[tuple[object, str]] = []
    issued: list[object] = []
    monkeypatch.setattr(requests, "waiting", lambda db: rows)
    monkeypatch.setattr(requests, "recent", lambda db, limit: before)
    monkeypatch.setattr(
        requests, "done", lambda db, row, why="": ended.append((row.id, why))
    )
    monkeypatch.setattr(signer, "approver_problem", lambda db, ref: problem)
    monkeypatch.setattr(signer, "_Signer", lambda key: None)
    monkeypatch.setattr(signer, "LICENCE_KEY", SimpleNamespace(load=lambda db: None))
    monkeypatch.setattr(
        signer, "_carry_out", lambda db, row, s, grants: issued.append(row.id)
    )
    db = SimpleNamespace(begin_nested=_Savepoint)
    return signer.sign_waiting(db, None, per_hour=per_hour), ended, issued


def test_a_request_of_no_operator_is_not_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _row()
    count, ended, issued = _run(monkeypatch, (row,), problem="no operator approved it")
    assert count == 0 and not issued
    assert ended == [(row.id, "not signed: no operator approved it")]


def test_the_licences_of_an_hour_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = (_row(), _row())
    earlier = (_row(done_at=datetime.now(UTC)),)
    count, _, issued = _run(monkeypatch, rows, per_hour=2, before=earlier)
    assert count == 1 and issued == [rows[0].id]


def test_a_request_names_what_and_who() -> None:
    with pytest.raises(LicensingError):
        requests.request_issue(None, allocation_ref="", terms={}, requested_by="a")
    with pytest.raises(LicensingError):
        requests.request_revoke(None, licence_id=uuid4(), reason=" ", requested_by="a")


def test_the_pages_have_no_signing_key() -> None:
    assert not hasattr(web, "LICENCE_KEY")
    source = web.__file__
    assert source is not None
    with open(source, encoding="utf-8") as text:
        assert "LICENCE_KEY" not in text.read()


def test_valid_until_runs_to_the_end_of_its_day() -> None:
    assert web._moment("2027-01-31", end=True) == "2027-01-31T23:59:59+00:00"
    assert web._moment("", end=True) is None
