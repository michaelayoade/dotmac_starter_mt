"""The file of a sending asks the rights of the data it holds (D-949)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import regulator_figures, sent
from dotmac_compliance_reporting.models import DutyPeriod, SentFile
from dotmac_files import access

_TENANT, _RECORD = uuid.uuid4(), uuid.uuid4()


def _db(data_rights: str | None) -> SimpleNamespace:
    row = SimpleNamespace(tenant_id=_TENANT, data_rights=data_rights)
    return SimpleNamespace(get=lambda *a: row)


def test_a_made_file_asks_its_datas_rights_and_a_hand_added_one_none() -> None:
    made = sent.file_rights(
        _db("payroll.run.export payroll.run.read"), _TENANT, _RECORD
    )

    assert made == ("payroll.run.export", "payroll.run.read")
    assert sent.file_rights(_db(""), _TENANT, _RECORD) == ()


def test_rights_that_are_not_known_are_those_of_all_of_the_module() -> None:
    asked = sent.file_rights(_db(None), _TENANT, _RECORD)

    assert "compliance_reporting.calendar.manage" in asked
    assert sent.file_rights(_db(""), uuid.uuid4(), _RECORD) == asked


def test_files_refuses_who_lacks_one_of_them(monkeypatch) -> None:
    item = SimpleNamespace(
        code="compliance_reporting.sent",
        file_rights=lambda *a: ("payroll.run.read",),
    )
    monkeypatch.setattr(access, "loaded_resources", lambda: (item,))

    def lacks(*held: str) -> bool:
        return access._lacks_file_rights(
            item.code, None, _TENANT, _RECORD, lambda right: right in held
        )

    assert lacks("compliance_reporting.sent.read")
    assert not lacks("payroll.run.read")


@pytest.mark.parametrize(
    ("replaced", "asked"),
    [
        (None, ""),  # the first of its period
        ("compliance_reporting.headcount.read",) * 2,
    ],
)
def test_a_replacing_sending_asks_what_the_sent_one_asked(
    replaced: str | None, asked: str
) -> None:
    last = None
    if replaced is not None:
        last = SimpleNamespace(id=uuid.uuid4(), data_rights=replaced)
    # the period, one still open, the sent one, the highest number
    rows = iter((SimpleNamespace(), None, last, 1))
    added: list[SimpleNamespace] = []
    db = SimpleNamespace(
        scalar=lambda query: next(rows), add=added.append, flush=lambda: None
    )

    sent.start(db, tenant_id=_TENANT, actor_id=uuid.uuid4(), period_id=_RECORD)

    assert added[0].data_rights == asked


_HEADCOUNT = "compliance_reporting.headcount.read"
_LEAVING = "customers.leaving.read"
_REGULATOR = regulator_figures.DATA.code


@pytest.mark.parametrize(
    ("status", "data", "added", "had", "asked"),
    [
        # a figure put in by hand, into a first file or into a correction
        ("preparing", _REGULATOR, True, "", f"{_HEADCOUNT} {_LEAVING}"),
        (
            "preparing",
            _REGULATOR,
            True,
            "payroll.run.read",
            f"{_HEADCOUNT} {_LEAVING} payroll.run.read",
        ),
        # proof added after sending, a file taken off, another duty's file
        ("sent", _REGULATOR, True, "", ""),
        ("preparing", _REGULATOR, False, "", ""),
        ("preparing", "subscriptions.subscribers_by_place", True, "", ""),
        ("preparing", "subscriptions.subscribers_by_place", True, None, None),
        # not written down: all of the module's, and the figures'
        (
            "preparing",
            _REGULATOR,
            True,
            None,
            " ".join(sorted({*sent._ALL_OF_IT, _HEADCOUNT, _LEAVING})),
        ),
    ],
)
def test_a_file_added_by_hand_asks_the_figures_rights(
    monkeypatch, status, data, added, had, asked
) -> None:
    chosen = (_HEADCOUNT, _LEAVING)
    monkeypatch.setattr(
        regulator_figures,
        "rights_of",
        lambda db, tenant_id, viewer: tuple(r for r in chosen if viewer.holds(r)),
    )
    # the person holds them; the page looked up only the record's own two
    monkeypatch.setattr(
        sent, "viewer_now", lambda *a: SimpleNamespace(holds=lambda right: True)
    )
    row = SimpleNamespace(
        tenant_id=_TENANT, period_id=_RECORD, status=status, data_rights=had
    )
    period = SimpleNamespace(obligation_id=_RECORD)
    duty = SimpleNamespace(file_data=data)
    found = {SentFile: row, DutyPeriod: period}
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda model, _id: found.get(model, duty)),
        tenant_id=_TENANT,
        actor_id=str(uuid.uuid4()),
        can=lambda right: right.startswith("compliance_reporting.sent."),
        now=None,
    )

    sent.files_changed(ctx, _RECORD, uuid.uuid4(), added)

    assert row.data_rights == asked
