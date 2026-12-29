"""A duty's file: found by the job and by the look, looked at as it is, and
never sent by being made."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import duty_file, sent
from dotmac_compliance_reporting.manifest import module
from dotmac_compliance_reporting.models import ReportingObligation
from dotmac_kernel.exceptions import BadRequestError

_TODAY = date(2026, 3, 2)
_TENANT = uuid.uuid4()


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duty_file, "company_day", lambda db, tenant, at: at.date())
    monkeypatch.setattr(sent, "company_day", lambda db, tenant, at: at.date())


def _road(monkeypatch: pytest.MonkeyPatch, held: list[uuid.UUID]) -> None:
    def named(ctx: object, record_type: str, record_id: object) -> list:
        assert record_type == sent.RECORD_TYPE
        return [(file_id, "a file", True) for file_id in held]

    road = SimpleNamespace(staff_named=named)
    monkeypatch.setattr(sent, "record_files_road", lambda: road)
    monkeypatch.setattr(sent, "_name", lambda *a: "Someone")
    monkeypatch.setattr(sent, "_done", lambda *a: None)


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        db=None,
        tenant_id=_TENANT,
        actor_id=str(uuid.uuid4()),
        now=SimpleNamespace(date=lambda: _TODAY),
    )


def test_the_job_and_the_look_name_the_record_the_files_hang_on() -> None:
    codes = [data.reader.resource.code for data in module.datasets]

    assert sent.RECORD_TYPE in codes


def test_a_look_holds_for_the_files_looked_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = [uuid.uuid4()]
    _road(monkeypatch, held)
    row = SimpleNamespace(id=uuid.uuid4(), status="preparing")

    sent.look(_ctx(), row)
    held.append(uuid.uuid4())

    with pytest.raises(BadRequestError):
        sent.send(_ctx(), row, sent_on=_TODAY, sent_how="by hand")
    assert row.status == sent.LOOKED

    sent.back(row)
    sent.look(_ctx(), row)
    sent.send(_ctx(), row, sent_on=_TODAY, sent_how="by hand")
    assert row.status == sent.SENT


def test_nothing_goes_by_itself_unless_switched_on() -> None:
    column = ReportingObligation.__table__.columns["send_by_itself"]

    assert column.default is not None and column.default.arg is False


def test_a_file_added_or_taken_off_moves_the_records_version() -> None:
    row = SimpleNamespace(
        tenant_id=_TENANT, updated_at=None, status="sent", data_rights=None
    )
    ctx = _ctx()
    ctx.db = SimpleNamespace(get=lambda *a: row)

    sent.files_changed(ctx, uuid.uuid4(), uuid.uuid4(), True)

    assert row.updated_at is ctx.now


@pytest.mark.parametrize(
    ("since", "job", "faults", "open_", "goes"),
    [
        (0, 0, "", [], True),
        (1, 0, "", [], False),  # ended before the switch went on
        (0, 1, "", [], False),  # ended before the job first ran
        (0, None, "", [], False),
        (0, 0, "row 1: empty", [], False),
        (0, 0, "", ["the accounting months are not all closed"], False),
    ],
)
def test_only_a_later_and_complete_period_goes_by_itself(
    monkeypatch: pytest.MonkeyPatch,
    since: int,
    job: int | None,
    faults: str,
    open_: list[str],
    goes: bool,
) -> None:
    monkeypatch.setattr(duty_file, "_figures_open", lambda *a: open_)
    monkeypatch.setattr(duty_file, "_mail_connected", lambda *a: True)
    duty = SimpleNamespace(
        tenant_id=_TENANT,
        send_since=_TODAY + timedelta(days=since),
        file_job_since=None if job is None else _TODAY + timedelta(days=job),
    )
    period = SimpleNamespace(period_start=_TODAY, period_end=_TODAY)
    made = SimpleNamespace(faults=faults, unconfirmed=False)

    assert (duty_file._why_held(None, duty, period, made) == "") is goes


def test_several_waiting_periods_send_none_and_say_so_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[str] = []
    monkeypatch.setattr(duty_file, "_tell", lambda *a: said.append(a[-1]))
    duty = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=_TENANT, send_by_itself=True, send_since=_TODAY
    )
    db = SimpleNamespace(get=lambda *a: duty, scalar=lambda query: _TODAY)
    periods = [uuid.uuid4(), uuid.uuid4()]

    held = duty_file._standstill(db, _TENANT, [(duty.id, one) for one in periods])

    assert held == set(periods) and len(said) == 1
    assert duty.send_since == _TODAY + timedelta(days=1)


def test_a_file_whose_rights_are_not_known_is_not_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nameless = SimpleNamespace(rights=(), unknown="At risk")
    maker = SimpleNamespace(make=lambda *a: nameless)
    monkeypatch.setattr(duty_file, "_maker", lambda: maker)
    monkeypatch.setattr(duty_file, "resource_of", lambda code: object())
    monkeypatch.setattr(duty_file, "waiting", lambda *a, **k: [1])
    monkeypatch.setattr(duty_file, "_context", lambda *a: None)
    monkeypatch.setattr(sent, "start", lambda *a, **k: pytest.fail("made"))
    duty = SimpleNamespace(
        tenant_id=_TENANT, file_by=uuid.uuid4(), file_layout="a", file_data="b.c"
    )
    period = SimpleNamespace(id=uuid.uuid4(), period_start=_TODAY, period_end=_TODAY)
    db = SimpleNamespace(scalar=lambda query: None)

    with pytest.raises(duty_file.FileRefused, match="At risk"):
        duty_file._make(db, duty, period, SimpleNamespace(date=lambda: _TODAY))


def _db() -> SimpleNamespace:
    return SimpleNamespace(begin_nested=nullcontext)


def _givers(monkeypatch: pytest.MonkeyPatch, *answers: object) -> None:
    found = [
        SimpleNamespace(target=SimpleNamespace(open_in=answer)) for answer in answers
    ]
    monkeypatch.setattr(duty_file, "active_contributions", lambda point: found)


def test_with_nothing_to_ask_it_waits_for_a_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # an application without accounting
    _givers(monkeypatch)
    said = duty_file._figures_open(_db(), _TENANT, _TODAY, _TODAY)
    assert said == [duty_file.FIGURES_UNKNOWN]


def test_a_question_that_fails_waits_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*a: object) -> list:
        raise RuntimeError("made up")

    _givers(monkeypatch, fail)
    said = duty_file._figures_open(_db(), _TENANT, _TODAY, _TODAY)
    assert said == [duty_file.FIGURES_UNKNOWN]


def test_what_is_open_elsewhere_is_not_named_or_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _givers(monkeypatch, lambda *a: ["Staff pay not booked: 4", "Journals: 12"])
    said = duty_file._figures_open(_db(), _TENANT, _TODAY, _TODAY)
    assert said == [duty_file.FIGURES_STILL_OPEN]
    assert not any(c.isdigit() for c in said[0]) and "pay" not in said[0]


def test_an_answer_of_nothing_open_is_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _givers(monkeypatch, lambda *a: [])
    assert duty_file._figures_open(_db(), _TENANT, _TODAY, _TODAY) == []
