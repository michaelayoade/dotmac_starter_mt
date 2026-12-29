"""What keeps a return from going out with a hole, and when a sending's proof
counts. Written new, not run."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import duty_file, headcount, regulator_figures, sent
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.measures import Measure

NOW = datetime(2026, 3, 2, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("missing", "said"),
    [((), ""), (("Complaints", "no.such"), "no figure for Complaints, no.such")],
)
def test_a_missing_figure_is_a_fault_of_the_file(
    monkeypatch: pytest.MonkeyPatch, missing: tuple[str, ...], said: str
) -> None:
    from dotmac_reporting.duty_files import Made

    monkeypatch.setattr(sent, "person_now", lambda *a: object())
    monkeypatch.setattr(regulator_figures, "holes", lambda *a, **k: missing)
    period = SimpleNamespace(
        period_start=date(2026, 2, 1), period_end=date(2026, 2, 28)
    )
    made = duty_file._with_holes(
        SimpleNamespace(get=lambda *a: object()),
        uuid.uuid4(),
        uuid.uuid4(),
        period,
        NOW,
        Made(b"", "", uuid.uuid4(), "csv"),
    )
    assert made.faults == said


@pytest.mark.parametrize(
    ("action", "details"),
    [
        ("list.action", {"action": "send"}),
        ("list.action", {"action": "confirm_sent"}),
        ("record.changed", {"changes": [{"field": "status", "new": "sent"}]}),
    ],
)
def test_the_proof_follows_every_way_of_being_sent(
    action: str, details: dict[str, object]
) -> None:
    added = ("list.action", {"action": "file_added"}, NOW + timedelta(minutes=1))
    lines = [(action, details, NOW), added]
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: lines))
    assert sent.proof_added(db, uuid.uuid4(), uuid.uuid4())
    lines[1] = (added[0], added[1], NOW - timedelta(minutes=1))
    assert not sent.proof_added(db, uuid.uuid4(), uuid.uuid4())


def test_the_parts_of_the_return_are_all_among_its_figures() -> None:
    from dotmac_subscriptions.subscribers import MEASURES

    chosen = {one.strip() for one in regulator_figures.FIGURES.default.split(",")}
    assert {measure.code for measure in MEASURES} <= chosen
    states = {measure.where.get("state") for measure in MEASURES}
    assert {"paused", "suspended", "ordered", "ended"} <= states


_PERIODS_AND_DUTIES = frozenset(
    {"compliance_reporting.periods.read", "compliance_reporting.calendar.do"}
)
_OF_A_PERSON = Measure(
    "a.answered", "Answered", "Answers.", "a.lines", "count", "count", True
)
_OF_THE_COMPANY = Measure(
    "b.closed", "Closed", "Closings.", "b.lines", "count", "count", True, person=""
)


def _chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    said = "a.answered, b.closed, people.headcount_at_end, other:headcount, other:sold"
    monkeypatch.setattr(regulator_figures, "resolve", lambda *a, **k: said)
    known = (_OF_A_PERSON, _OF_THE_COMPANY)
    monkeypatch.setattr(regulator_figures, "measures", lambda: known)
    data = [
        SimpleNamespace(
            code="a.lines", dated=True, permission="a.read", sees_all="a.all"
        ),
        SimpleNamespace(code="b.lines", dated=True, permission="b.read", sees_all=None),
    ]
    monkeypatch.setattr(regulator_figures, "installed_datasets", lambda: data)
    from dotmac_kernel import measures

    monkeypatch.setattr(measures, "installed_datasets", lambda: data)


def _rights(held: frozenset[str]) -> tuple[str, ...]:
    viewer = Viewer(uuid.uuid4(), lambda code: code in held, "staff")
    return regulator_figures.rights_of(None, uuid.uuid4(), viewer)


_ALL_FIGURES = (
    "a.all",
    "a.read",
    "b.read",
    headcount.OWN_READ,
    headcount.OTHER_READ,
    regulator_figures.READ,
)


def test_the_file_asks_the_rights_of_each_figure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _chosen(monkeypatch)

    assert _rights(frozenset(_ALL_FIGURES)) == tuple(sorted(_ALL_FIGURES))


@pytest.mark.parametrize(
    ("held", "asked"),
    [
        # their own lines only: the figure of everybody is not in the file
        ({"a.read"}, ()),
        ({"b.read"}, ("b.read",)),
        ({headcount.OWN_READ}, (headcount.OWN_READ,)),
        ((), ()),
    ],
)
def test_a_figure_the_maker_may_not_see_adds_no_right(
    monkeypatch: pytest.MonkeyPatch, held: set[str], asked: tuple[str, ...]
) -> None:
    _chosen(monkeypatch)

    assert _rights(frozenset(held)) == asked


@pytest.mark.parametrize(
    ("data", "kept"),
    [
        (
            regulator_figures.DATA.code,
            _PERIODS_AND_DUTIES | {headcount.OWN_READ},
        ),
        ("a.lines", _PERIODS_AND_DUTIES),
    ],
)
def test_only_the_regulators_file_asks_the_rights_of_its_figures(
    monkeypatch: pytest.MonkeyPatch, data: str, kept: frozenset[str]
) -> None:
    made = SimpleNamespace(rights=tuple(_PERIODS_AND_DUTIES), content=b"", faults="")
    row = SimpleNamespace(data_rights="")
    monkeypatch.setattr(
        duty_file, "_maker", lambda: SimpleNamespace(make=lambda *a: made)
    )
    monkeypatch.setattr(duty_file, "resource_of", lambda code: object())
    monkeypatch.setattr(duty_file, "waiting", lambda *a, **k: [1])
    monkeypatch.setattr(duty_file, "company_day", lambda *a: date(2026, 3, 2))
    monkeypatch.setattr(duty_file, "_context", lambda *a: None)
    monkeypatch.setattr(duty_file, "_with_holes", lambda *a: a[-1])
    monkeypatch.setattr(duty_file, "_with_money", lambda *a: a[-1])
    monkeypatch.setattr(sent, "viewer_now", lambda *a: None)
    monkeypatch.setattr(
        regulator_figures, "rights_of", lambda *a: (headcount.OWN_READ,)
    )
    monkeypatch.setattr(sent, "start", lambda *a, **k: uuid.uuid4())
    monkeypatch.setattr(duty_file, "keep_staff_file", lambda *a: None)
    said: list[str] = []
    monkeypatch.setattr(duty_file, "_tell", lambda *a: said.append(a[-1]))
    duty = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        file_by=uuid.uuid4(),
        file_layout="a",
        file_data=data,
        code="RETURN",
        send_by_itself=False,
        send_to=None,
    )
    period = SimpleNamespace(
        id=uuid.uuid4(),
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
    )
    db = SimpleNamespace(
        scalar=lambda query: None, get=lambda *a: row, flush=lambda: None
    )

    duty_file._make(db, duty, period, NOW)

    assert row.data_rights == " ".join(sorted(kept))
    # D-1930: the holders are told who can open it, where it asks more
    (notice,) = said
    assert notice.endswith(duty_file._OPENS) is (data == regulator_figures.DATA.code)
    # on the regulator's file the periods and duties rights alone no longer do
    assert (kept <= _PERIODS_AND_DUTIES) is (data != regulator_figures.DATA.code)
