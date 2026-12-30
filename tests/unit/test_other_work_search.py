"""A job of the other application (D-1361): what is found, what is answered and
when nobody is asked. The other side of the route over real records.

The cases of ``reviews/.../impact/starter-work-between-apps.md`` section 2.10
and the SIXTY-THIRD's. Titles, numbers and people are made up.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_integration import other_work as asking
from dotmac_integration import work_search
from dotmac_integration.checked_connection import CheckedConnectionError
from dotmac_inventory.models import MaterialRequest
from dotmac_kernel import other_work
from dotmac_kernel.doctype import EVERYONE_WITH_THE_RIGHT, field_of, kind_of
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.machine_auth import MachinePrincipal
from dotmac_kernel.middleware.rate_limit import AccountAttemptUnavailable
from dotmac_kernel.testing.harness import create_test_engine, isolated_session
from dotmac_projects import found as _tasks  # noqa: F401 - declares what is found
from dotmac_projects import manifest as _projects  # noqa: F401 - declares the kinds
from dotmac_projects.models import Project, ProjectTask
from dotmac_ticketing import found as _tickets  # noqa: F401
from dotmac_ticketing import manifest as _ticketing  # noqa: F401
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.screens import definitions as _ticket_kinds  # noqa: F401
from dotmac_work_orders import found as _visits  # noqa: F401
from dotmac_work_orders import manifest as _work_orders  # noqa: F401
from dotmac_work_orders.models import WorkOrder

TENANT = uuid.uuid4()
RIGHTS = frozenset(
    {
        "ticketing.ticket.find_share",
        "projects.task.find_share",
        "work_orders.visit.find_share",
    }
)
NOTHING = {"more": False, "items": []}


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture(scope="module")
def engine() -> Iterator[sa.Engine]:
    made = create_test_engine(
        tables=[
            TenantTicket.__table__,
            Project.__table__,
            ProjectTask.__table__,
            WorkOrder.__table__,
        ]
    )
    yield made
    made.dispose()


@pytest.fixture
def db(engine) -> Iterator[Any]:
    with isolated_session(engine) as session:
        yield session


def _filled(column: sa.Column[Any]) -> Any:
    kind = column.type
    if isinstance(kind, sa.Enum):
        return kind.enums[0]
    for base, value in (
        (sa.Uuid, uuid.uuid4()),
        (sa.Boolean, False),
        (sa.Integer, 0),
        (sa.Numeric, Decimal(0)),
        (sa.DateTime, _now()),
        (sa.JSON, []),
    ):
        if isinstance(kind, base):
            return value
    return "x"


def _row(db: Any, model: Any, **given: Any) -> uuid.UUID:
    """One row with only what the case is about; the rest filled in."""
    row_id = uuid.uuid4()
    values = {"id": row_id, "tenant_id": TENANT, "created_at": _now(), **given}
    for column in model.__table__.columns:
        if (
            column.name not in values
            and not column.nullable
            and column.default is None
            and column.server_default is None
        ):
            values[column.name] = _filled(column)
    db.execute(sa.insert(model.__table__).values(**values))
    return row_id


def _ticket(db: Any, number: str = "TKT-1043", **given: Any) -> uuid.UUID:
    given.setdefault("title", "Fibre cut at the market")
    return _row(db, TenantTicket, number=number, **given)


@pytest.fixture
def settings(monkeypatch) -> dict[str, Any]:
    """Every kind shared, titles told; a case changes what it is about."""
    held: dict[str, Any] = {asking.CLOSED_DAYS.key: 60}
    for kind in other_work.KINDS:
        held[asking.SHARED[kind].key] = True
        held[asking.TELLS_OF[kind].key] = "title"
    monkeypatch.setattr(
        work_search, "resolve", lambda db, spec, **_: held.get(spec.key, spec.default)
    )
    return held


def _key(scopes: frozenset[str] = RIGHTS) -> MachinePrincipal:
    return MachinePrincipal(uuid.uuid4(), TENANT, "made up", "sub", scopes)


def _find(db: Any, words: str, key: MachinePrincipal | None = None) -> dict[str, Any]:
    return work_search.answer(db, key or _key(), words, _now())


def _numbers(said: dict[str, Any]) -> list[str]:
    return [item["number"] for item in said["items"]]


@pytest.mark.parametrize("words", ["TKT-1043", "tkt-1043", "1043"])
def test_a_ticket_is_found_by_its_number(db, settings, words) -> None:
    _ticket(db)
    assert _numbers(_find(db, words)) == ["TKT-1043"]


def test_a_visit_by_number_and_a_task_by_title_only(db, settings) -> None:
    _row(db, WorkOrder, public_id="V-3F9A2C01BE", title="Replace drop", active=True)
    _row(db, ProjectTask, title="Trench the avenue", status="open", is_active=True)
    assert _numbers(_find(db, "v-3f9a2c01be")) == ["V-3F9A2C01BE"]
    assert [i["kind"] for i in _find(db, "Tren")["items"]] == ["task"]
    assert _find(db, "Tre") == NOTHING


def test_eleven_results_show_none(db, settings) -> None:
    for n in range(11):
        _ticket(db, f"TKT-{2000 + n}")
    assert _find(db, "Fibre") == {"more": True, "items": []}


def test_what_is_never_found(db, settings) -> None:
    _ticket(db, "TKT-1", deleted_at=_now())
    _ticket(db, "TKT-2", closed_at=_now() - timedelta(days=61))
    _row(
        db,
        ProjectTask,
        title="Old trench",
        status="canceled",
        is_active=True,
    )
    for words in ("TKT-1", "TKT-2", "Old trench"):
        assert _find(db, words) == NOTHING
    settings[asking.TELLS_OF["ticket"].key] = "number"
    _ticket(db, "TKT-3")
    assert _find(db, "Fibre") == NOTHING


def test_a_merged_ticket_gives_the_one_it_went_into(db, settings) -> None:
    into = _ticket(db, "TKT-20")
    _ticket(db, "TKT-19", merged_into_id=into, closed_at=_now())
    assert _numbers(_find(db, "TKT-19")) == ["TKT-20"]


def test_a_merged_ticket_whose_target_is_long_closed_gives_nothing(
    db, settings
) -> None:
    into = _ticket(db, "TKT-30", closed_at=_now() - timedelta(days=61))
    _ticket(db, "TKT-29", merged_into_id=into, closed_at=_now())
    assert _find(db, "TKT-29") == NOTHING


def test_none_private_and_off_answer_alike(db, settings, monkeypatch) -> None:
    assert _find(db, "TKT-1043") == NOTHING  # none
    _ticket(db)
    settings[asking.SHARED["ticket"].key] = False
    assert _find(db, "TKT-1043") == NOTHING  # off
    settings[asking.SHARED["ticket"].key] = True
    # closed to colleagues: a kind that never goes outward
    monkeypatch.setattr(other_work, "_never_out", lambda model: True)
    assert _find(db, "TKT-1043") == NOTHING


def test_a_kind_that_never_goes_outward_is_not_searched() -> None:
    model = SimpleNamespace(__kind__=SimpleNamespace(never_out=True))
    what = other_work.Findable("ticket", "made.up", model, number="number")
    found = other_work.search(
        None, TENANT, what, "TKT-1", by_title=True, closed_after=_now()
    )
    assert found == []


def test_a_key_answers_only_for_the_rights_it_holds(db, settings) -> None:
    _ticket(db)
    visits_only = _key(frozenset({"work_orders.visit.find_share"}))
    assert _find(db, "TKT-1043", visits_only) == NOTHING


def test_project_and_title_are_told_only_as_the_setting_says(db, settings) -> None:
    _ticket(db, title="Call 0803 123 4567 about the cut")
    assert "4567" not in _find(db, "TKT-1043")["items"][0]["title"]
    settings[asking.TELLS_OF["ticket"].key] = "number"
    item = _find(db, "TKT-1043")["items"][0]
    assert (item["title"], item["project"]) == ("", "")


def test_a_key_given_a_second_right_after_a_search_worked_is_refused(
    monkeypatch,
) -> None:
    held = {"scopes": frozenset({"ticketing.ticket.find_share"})}
    monkeypatch.setattr(
        work_search,
        "authenticate_machine",
        lambda db, raw: SimpleNamespace(scopes=held["scopes"], application="sub"),
    )
    request = SimpleNamespace(
        headers={work_search.API_KEY_HEADER: "made-up"}, state=SimpleNamespace()
    )
    work_search.require_find_key(request, db=None)
    held["scopes"] |= {"ticketing.read"}
    with pytest.raises(ForbiddenError):
        work_search.require_find_key(request, db=None)


def test_an_unconfirmed_restore_answers_nothing(monkeypatch) -> None:
    monkeypatch.setattr(work_search, "restore_state", lambda db, tenant: ("", True))
    said = work_search.work_search(words="TKT-1", db=None, principal=_key())
    assert said.status_code == 503
    assert "items" not in json.loads(said.body)


@pytest.mark.parametrize("down", [False, True])
def test_a_key_over_its_limit_or_uncounted_is_answered_nothing(
    monkeypatch, down
) -> None:
    def over(*a: Any) -> bool:
        if down:
            raise AccountAttemptUnavailable("made up")
        return True

    def searched(*a: Any) -> Any:
        raise AssertionError("searched")

    written: list[dict[str, Any]] = []
    monkeypatch.setattr(work_search, "restore_state", lambda db, tenant: ("", False))
    monkeypatch.setattr(work_search, "resolve", lambda db, spec, **_: spec.default)
    monkeypatch.setattr(work_search, "shared_over_limit", over)
    monkeypatch.setattr(work_search, "answer", searched)
    monkeypatch.setattr(
        work_search, "record_operation", lambda db, **said: written.append(said)
    )
    said = work_search.work_search(words="TKT-1", db=None, principal=_key())
    assert said.status_code == 429
    assert "items" not in json.loads(said.body)
    assert written[0]["details"]["outcome"] == "limit"
    assert "TKT-1" not in str(written)


# ── A private mark ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("model", [TenantTicket, ProjectTask, WorkOrder, Project])
def test_what_is_found_is_seen_whole_by_its_readers(model) -> None:
    """The search does not ask who may see a record: it has no person. So the
    day a ticket, task, visit or project can be closed to some of its readers,
    this goes red and the search must leave such records out first. A project
    is here because its name is told with a task or a visit."""
    declared = kind_of(model.__table__)
    assert declared is not None
    assert declared.sees == EVERYONE_WITH_THE_RIGHT
    assert not declared.never_out
    marks = ("private", "confidential", "restricted", "secret", "visibility")
    assert not [c.name for c in model.__table__.c if any(m in c.name for m in marks)]


# ── Limits, and the other side silent (the asking side) ─────────────────────


class _Client:
    def __init__(self) -> None:
        self.asked = 0

    def ask(self, words: str) -> Any:
        self.asked += 1
        raise CheckedConnectionError("unreachable", retryable=True)


class _Session:
    new = dirty = deleted = ()

    def in_nested_transaction(self) -> bool:
        return False

    def commit(self) -> None:
        return None


@pytest.fixture
def connected(monkeypatch) -> _Client:
    client = _Client()
    one = SimpleNamespace(id=uuid.uuid4())
    monkeypatch.setattr(asking.checks, "_serving", lambda *a, **k: (one, one))
    monkeypatch.setattr(
        asking.live, "live_client", lambda *a: SimpleNamespace(client=client)
    )
    monkeypatch.setattr(asking, "resolve", lambda db, spec, **_: spec.default)
    monkeypatch.setattr(asking, "record_operation", lambda *a, **k: None)
    monkeypatch.setattr(asking, "_quiet_until", {})
    return client


def _counting(monkeypatch) -> None:
    used: dict[str, int] = {}

    def over(key: str, tries: int, seconds: int) -> bool:
        used[key] = used.get(key, 0) + 1
        return used[key] > tries

    monkeypatch.setattr(asking, "shared_over_limit", over)


def test_after_no_answer_nobody_is_asked_for_a_while(connected, monkeypatch) -> None:
    _counting(monkeypatch)
    person = uuid.uuid4()
    for _ in range(2):
        said = asking.Asking().ask(_Session(), TENANT, person, "TKT-1")
        assert said.state == "unreachable" and said.items == ()
    assert connected.asked == 1


def test_the_31st_search_of_an_hour_is_refused(connected, monkeypatch) -> None:
    _counting(monkeypatch)
    person = uuid.uuid4()
    states = [
        asking.Asking().ask(_Session(), TENANT, person, "TKT-1").state
        for _ in range(31)
    ]
    assert states[29] == "unreachable" and states[30] == "limit"


def test_what_cannot_be_counted_is_not_searched(connected, monkeypatch) -> None:
    def down(*a: Any) -> bool:
        raise AccountAttemptUnavailable("made up")

    monkeypatch.setattr(asking, "shared_over_limit", down)
    said = asking.Asking().ask(_Session(), TENANT, uuid.uuid4(), "TKT-1")
    assert said.state == "limit" and connected.asked == 0


# ── An export by somebody without the find right (W5) ───────────────────────


def test_the_name_goes_with_the_record_and_the_reference_nowhere() -> None:
    """Accepted: whoever reads the record reads and exports the name. The other
    application's id and the connection are in no list, form or file."""
    columns = MaterialRequest.__table__.c
    assert field_of(columns.other_work_name).uses
    for name in ("connection", "kind", "id", "number"):
        assert not field_of(columns[f"other_work_{name}"]).uses
