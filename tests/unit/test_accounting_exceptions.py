"""The exceptions page and its job: they read, say what solves it, repair nothing."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

from dotmac_accounting import exception_page, exceptions
from dotmac_accounting.manifest import module
from dotmac_accounting.models import MoneyCheckRun, MoneyException
from dotmac_kernel.money_checks import MoneyRow
from sqlalchemy import select

from tests.unit.test_accounting_service import TENANT, db  # noqa: F401

_NOW = datetime(2026, 8, 31, tzinfo=UTC)


def _only(monkeypatch, find) -> None:
    check = SimpleNamespace(
        code="ledger.sides_equal",
        number=1,
        module="accounting",
        right="accounting.journal.post",
        solve="Reverse the entry.",
        kind="accounting.journal",
        find=find,
    )
    monkeypatch.setattr(exceptions, "money_checks", lambda: (check,))


def _found(db):
    return db.scalars(select(MoneyException)).all()


def test_a_run_replaces_findings_and_keeps_since(db, monkeypatch) -> None:
    row = MoneyRow(str(uuid.uuid4()), None, None)
    _only(monkeypatch, lambda *_: (row,))
    exceptions.run_checks(db, TENANT, now=_NOW)
    exceptions.run_checks(db, TENANT, now=datetime(2026, 9, 3, tzinfo=UTC))
    (found,) = _found(db)
    assert found.since == date(2026, 8, 31)
    assert found.solver_right == "accounting.journal.post"
    assert found.record_kind == "journal"
    _only(monkeypatch, lambda *_: ())
    exceptions.run_checks(db, TENANT, now=_NOW)
    assert _found(db) == []


def test_a_check_that_fails_says_so_and_keeps_its_findings(db, monkeypatch) -> None:
    _only(monkeypatch, lambda *_: (MoneyRow("x", None, None),))
    exceptions.run_checks(db, TENANT, now=_NOW)

    def broken(*_):
        raise RuntimeError("no")

    _only(monkeypatch, broken)
    assert exceptions.run_checks(db, TENANT, now=_NOW)["failed"] == 1
    assert len(_found(db)) == 1
    assert db.scalar(select(MoneyCheckRun)).failed


def test_the_page_has_no_repair_and_the_job_is_always_on() -> None:
    assert not [c for c in module.commands if "exception" in c]
    assert module.health_sections[0].page == "checks:money_exceptions"
    (job,) = (j for j in module.jobs if j.code == "accounting.money_checks")
    assert job.permissions == ("accounting.exception.check",)


def test_a_line_asks_the_right_of_its_check(db, monkeypatch) -> None:
    _only(monkeypatch, lambda *_: (MoneyRow("secret name", None, 5),))
    exceptions.run_checks(db, TENANT, now=_NOW)
    seen, hidden = exception_page.visible_lines(db, TENANT, lambda right: False)
    assert (seen, hidden) == ([], {"accounting": 1})
    seen, hidden = exception_page.visible_lines(db, TENANT, lambda right: True)
    assert [x.record_id for x in seen] == ["secret name"] and hidden == {}
