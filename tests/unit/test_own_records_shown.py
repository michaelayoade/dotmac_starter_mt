"""A case, a shift and an invitation are their person's to see, and nobody
else's on those pages; a declaration nothing reads is refused. Not run."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import doctype, doctype_resource
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_query import DatasetQuery, QueryRefused, Viewer
from dotmac_kernel.datasets import OTHERS, OWN
from dotmac_people import events, planning
from dotmac_people.manifest import module
from dotmac_people.records import DisciplineCase, EventInvitation, RotaShift
from dotmac_portal import web
from dotmac_staff_workspace import record_routes
from fastapi import HTTPException

#: model, title of the page, fields, actions, what is held back
RECORDS = (
    (
        DisciplineCase,
        "My cases",
        (
            "title",
            "details",
            "status",
            "answer_by",
            "answer",
            "outcome",
            "withdrawn_why",
            "withdrawn_at",
        ),
        ("answer",),
        ("employee_id", "opened_at", "answered_at", "your_part", "letter_made"),
    ),
    (
        RotaShift,
        "My shifts",
        ("starts_at", "ends_at", "status"),
        ("ask_swap",),
        ("employee_id", "was_published", "dropped_with_ending"),
    ),
    (
        EventInvitation,
        "My invitations",
        (
            "title",
            "on_day",
            "time_of_day",
            "venue",
            "status",
            "called_off",
            "reply_by",
        ),
        ("say_yes", "say_no"),
        ("employee_id", "event_id"),
    ),
)


@pytest.fixture(autouse=True)
def _signed_cursors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "unit-test-" * 4)


def _reader(model: Any) -> Any:
    return next(
        data.reader
        for data in module.datasets
        if getattr(getattr(data.reader, "resource", None), "model", None) is model
    )


def _asked(model: Any, person: UUID, *columns: str) -> Any:
    """The rows one person's own page asks for. Every right is given: none of
    them may widen what is one's own."""
    viewer = Viewer(person, lambda code: True, OWN)
    query = DatasetQuery(viewer, ("id", *columns), {}, None, 1)
    return _reader(model).filtered_query(TenantScope(uuid4()), query).compile()


@pytest.mark.parametrize(("model", "named", "fields", "actions", "held"), RECORDS)
def test_what_the_person_is_given(
    model: Any,
    named: str,
    fields: tuple[str, ...],
    actions: tuple[str, ...],
    held: tuple[str, ...],
) -> None:
    (said,) = model.__kind__.shown
    assert (said.audience, said.account, said.named) == (OWN, "employee_id", named)
    assert said.fields == fields and said.actions == actions
    assert not said.changes and not said.creates and not said.files
    assert doctype_resource._audience_words(said) == ("", *actions)
    person = uuid4()
    _asked(model, person, *fields)
    for name in held:
        with pytest.raises(QueryRefused):
            _asked(model, person, name)


@pytest.mark.parametrize("model", [row[0] for row in RECORDS])
@pytest.mark.parametrize("who", ["their person", "a colleague", "the line manager"])
def test_only_rows_that_name_the_asker(model: Any, who: str) -> None:
    """Planted: a manager, holding every right, on somebody's own page. Whoever
    asks, the rows are those of the employee record naming them."""
    subject, asker = uuid4(), uuid4()
    if who == "their person":
        asker = subject
    found = _asked(model, asker)
    assert "employees.party_id" in str(found)
    assert asker in found.params.values()
    assert (subject in found.params.values()) is (asker == subject)


def test_an_unopened_case_and_a_draft_shift_are_not_theirs_yet() -> None:
    case = _asked(DisciplineCase, uuid4()).params.values()
    assert ["opened", "answered", "decided", "closed", "withdrawn"] in case
    shift = _asked(RotaShift, uuid4()).params.values()
    assert ["published", "cancelled"] in shift and [True] in shift


def test_a_case_is_answered_only_before_it_is_decided() -> None:
    step = next(
        a for a in DisciplineCase.__kind__.lifecycle.actions if a.code == "answer"
    )
    assert step.from_states == ("opened",) and step.to == "answered"


def test_on_their_own_shift_a_person_only_asks_for_a_swap() -> None:
    assert doctype.OWN_ACTIONS["people.rota_shift"] == frozenset({"ask_swap"})


@pytest.mark.parametrize("who", [None, "a colleague", "the line manager"])
def test_nobody_says_yes_for_somebody_else(
    monkeypatch: pytest.MonkeyPatch, who: str | None
) -> None:
    mine = None if who is None else type("Staff", (), {"id": uuid4()})()
    monkeypatch.setattr(events.work, "staff_of", lambda *a, **k: mine)
    asked = type("Invitation", (), {"tenant_id": uuid4(), "employee_id": uuid4()})()
    said = events.answer_blocked(None, asked, uuid4(), None)  # type: ignore[arg-type]
    assert said == "Only the person invited answers."


def test_a_declaration_nothing_reads_is_refused() -> None:
    """Planted: what the person sees, written beside the kind."""
    with pytest.raises(doctype.KindError, match=r"Planted\.__shown__"):

        class Planted(doctype.Record):
            __tablename__ = "planted_unread"
            __kind__ = EventInvitation.__kind__
            __shown__ = ()


def test_a_mixins_unread_declaration_is_refused() -> None:
    class Mixin:
        __who_sees__ = ("title",)

    with pytest.raises(doctype.KindError, match=r"Mixin\.__who_sees__"):

        class Planted(Mixin, doctype.Record):
            __tablename__ = "planted_unread_mixin"
            __kind__ = EventInvitation.__kind__


def test_a_table_described_beside_its_model_is_held_to_it_too() -> None:
    class Held:
        __table__ = None
        __shown__ = ()

    with pytest.raises(doctype.KindError, match=r"Held\.__shown__"):
        doctype.existing(Held, EventInvitation.__kind__)


def test_an_unanswered_case_and_invitation_wait_with_their_last_day() -> None:
    (case,) = DisciplineCase.__kind__.shown
    assert case.waits == (("status", ("opened",)),)
    assert case.waits_until == "answer_by"
    (invitation,) = EventInvitation.__kind__.shown
    assert not invitation.waits and not invitation.waits_for
    assert invitation.waits_until == "reply_by"
    with pytest.raises(doctype.KindError, match="what waits"):
        doctype.shown_to(
            "staff", account="who", fields=("title",), waits_until="opened_by"
        )


class _Held:
    """A database that keeps what was asked and answers these rows."""

    def __init__(self, *rows: Any) -> None:
        self.rows, self.asked = rows, []

    def scalars(self, statement: Any) -> Any:
        self.asked.append(statement.compile())
        return list(self.rows)


def test_the_day_to_answer_a_case_is_the_one_its_notice_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = [5]
    monkeypatch.setattr(planning, "resolve", lambda *a, **k: held[0])
    case = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), opened_at=datetime(2026, 3, 1, tzinfo=UTC)
    )
    db = _Held(case)
    scope = SimpleNamespace(tenant_id=case.tenant_id)
    assert planning.ANSWER_BY.read(db, scope, [case.id], None) == {
        case.id: date(2026, 3, 6)
    }
    assert "opened" in db.asked[0].params.values()
    held[0] = 0  # no days set: it waits, and no day is said
    assert planning.ANSWER_BY.read(db, scope, [case.id], None) == {}


def test_only_an_open_invitation_has_a_day_to_reply() -> None:
    """Planted: a day for one answered, called off or over."""
    db = _Held()
    events.REPLY_BY.read(db, SimpleNamespace(tenant_id=uuid4()), [uuid4()], None)
    said = str(db.asked[0])
    assert "invited" in db.asked[0].params.values()
    assert "called_off IS" in said and "on_day >=" in said


def test_the_waiting_line_says_the_last_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (said,) = EventInvitation.__kind__.shown
    rows = [
        {"id": uuid4(), "title": "Open day", "reply_by": date(2026, 3, 6)},
        {"id": uuid4(), "title": "Answered", "reply_by": None},
    ]
    page = SimpleNamespace(rows=rows, next=None)
    item = SimpleNamespace(
        code="people.event_invitation",
        data=SimpleNamespace(reader=SimpleNamespace(page=lambda *a: page)),
    )
    asker = SimpleNamespace(
        audience=OWN,
        viewer=None,
        scope=None,
        ctx=SimpleNamespace(db=None),
        words={"by_day": "by {day}", "open": "Open"},
        url=lambda *a, **k: "/there",
    )
    monkeypatch.setattr(web, "_said", lambda *a: said)
    monkeypatch.setattr(web, "_title", lambda *a: "title")
    monkeypatch.setattr(web, "_columns", lambda *a: [])
    monkeypatch.setattr(web, "_label", lambda *a: "My invitations")
    monkeypatch.setattr(web, "_display", lambda *a: None)
    monkeypatch.setattr(web, "said_value", lambda value, display: "6 March")
    assert web._waiting_of(asker, item, {}) == [  # type: ignore[arg-type]
        ("My invitations: Open day, by 6 March", "/there")
    ]


def test_a_comment_on_a_case_is_offered_to_staff_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a case that names an outside audience, as no declaration may."""
    kind = SimpleNamespace(
        code=DisciplineCase.__kind__.code,
        change=DisciplineCase.__kind__.change,
        shown=(SimpleNamespace(audience="customer"),),
    )
    item = SimpleNamespace(
        code="people.discipline_case", model=SimpleNamespace(__kind__=kind)
    )
    road = SimpleNamespace(on=lambda *a: True, listed=lambda *a: [])
    monkeypatch.setattr(record_routes, "record_comments_road", lambda: road)
    monkeypatch.setattr(record_routes, "resource_of", lambda code: item)
    monkeypatch.setattr(record_routes, "_party_names", lambda *a: {})
    monkeypatch.setattr(record_routes, "_display", lambda request: None)
    built = SimpleNamespace(
        spec=SimpleNamespace(list_code="people.discipline_case"),
        ctx=None,
        opened=SimpleNamespace(holds=lambda code: False),
    )
    request = SimpleNamespace(url=SimpleNamespace(path="/admin/people/cases/1"))
    panel = record_routes._comments(request, built, str(uuid4()))  # type: ignore[arg-type]
    assert panel is not None and panel["audiences"] == []
    assert OWN not in OTHERS  # the person's own page takes no comment at all


@pytest.mark.parametrize("edit", [False, True])
def test_saving_a_comment_for_somebody_outside_on_a_case_is_refused(
    monkeypatch: pytest.MonkeyPatch, edit: bool
) -> None:
    """Planted the same way: the real save route, a form that ticks an outside
    audience."""
    kind = SimpleNamespace(
        code=DisciplineCase.__kind__.code,
        read=DisciplineCase.__kind__.read,
        change=DisciplineCase.__kind__.change,
        shown=(SimpleNamespace(audience="customer"),),
    )
    routes: list[Any] = []
    router = SimpleNamespace(
        add_api_route=lambda path, call, **how: routes.append(call)
    )
    spec = SimpleNamespace(reader=SimpleNamespace(records=lambda ctx, ids: {ids[0]: 1}))
    doctype_resource._serve_comments(
        router,  # type: ignore[arg-type]
        "/cases",
        kind,
        spec,
        "people.discipline_case",
    )
    written = lambda *a: pytest.fail("written")  # noqa: E731
    road = SimpleNamespace(add=written, change=written, hide=written)
    monkeypatch.setattr(doctype_resource, "record_comments_road", lambda: road)
    monkeypatch.setattr(doctype_resource, "_context", lambda *a: None)
    monkeypatch.setattr(doctype_resource, "mention", written)

    class _Form(dict):
        def getlist(self, name: str) -> list[str]:
            return []

    async def form() -> _Form:
        return _Form(body="A note", to_customer="on")

    params = {"comment_id": str(uuid4())} if edit else {}
    request = SimpleNamespace(form=form, path_params=params)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(routes[0](request, uuid4(), db=None, tenant=None, party=None))

    assert refused.value.status_code == 409
