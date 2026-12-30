"""A request to another application's store: who sees it, which application it
goes to, what a line takes from their list (J77, J56, E69). Written from the
rules; not run."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import store_request, store_request_port
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    OtherStockRow,
    StoreRequest,
    StoreRequestAnswerShare,
    StoreRequestLine,
    StoreRequestShare,
    StoreRequestSort,
    StoreRequestStatus,
    StoreRequestTaken,
)
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.doctype_resource import resource_of
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_staff_workspace.packs import standard_pack

_RIGHT = "inventory.store_request."


@pytest.mark.parametrize("approves", [False, True])
def test_without_read_all_one_s_own_and_for_who_approves_those_waiting(
    approves: bool,
) -> None:
    person = uuid4()
    viewer = SimpleNamespace(person_id=person, holds=lambda _: approves)
    said = store_request.own(viewer).compile()
    assert str(person) in said.params.values()
    assert ("status" in str(said.statement.whereclause)) is approves


def _lines(db_sources: set[str], count: int = 1):
    db = SimpleNamespace(scalars=lambda _: list(db_sources))
    return db, [SimpleNamespace(item_row=uuid4()) for _ in range(count)]


def _answering(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    monkeypatch.setattr(store_request_port, "answering", lambda *_: set(names))


def test_it_goes_to_the_items_application(monkeypatch) -> None:
    _answering(monkeypatch, "erp", "other")
    db, lines = _lines({"erp"})
    row = SimpleNamespace(tenant_id=uuid4(), application=None)
    assert store_request.application_of(db, row, lines) == "erp"


def test_items_of_two_applications_are_refused(monkeypatch) -> None:
    _answering(monkeypatch, "erp", "other")
    db, lines = _lines({"erp", "other"}, 2)
    row = SimpleNamespace(tenant_id=uuid4(), application=None)
    with pytest.raises(ConflictError, match="one request for each"):
        store_request.application_of(db, row, lines)


def test_where_two_answer_the_person_chooses(monkeypatch) -> None:
    _answering(monkeypatch, "erp", "other")
    row = SimpleNamespace(tenant_id=uuid4(), application=None)
    words = [SimpleNamespace(item_row=None)]
    with pytest.raises(ConflictError, match="Say which"):
        store_request.application_of(None, row, words)
    assert store_request.application_of(None, row, words, "other") == "other"


def test_nobody_answering_is_said(monkeypatch) -> None:
    _answering(monkeypatch)
    row = SimpleNamespace(tenant_id=uuid4(), application=None)
    with pytest.raises(ConflictError, match="No application"):
        store_request.application_of(None, row, [])


@pytest.mark.parametrize(
    "job,sort,item,store,said",
    [
        (None, "material", uuid4(), "MAIN", "Say which job"),
        (uuid4(), "material", None, "MAIN", "item of their list"),
        (uuid4(), "material", uuid4(), None, "which store"),
        (uuid4(), "buy", None, None, None),
    ],
)
def test_what_is_needed_before_it_goes(job, sort, item, store, said) -> None:
    row = SimpleNamespace(
        visit_id=job,
        ticket_id=None,
        task_id=None,
        project_id=None,
        asks_for=StoreRequestSort(sort),
        store_code=store,
    )
    why = store_request.why_not_sent(None, row, [SimpleNamespace(item_row=item)])
    assert why is None if said is None else said in why


def test_without_a_line_nothing_goes() -> None:
    row = SimpleNamespace(
        visit_id=uuid4(), ticket_id=None, task_id=None, project_id=None
    )
    assert store_request.why_not_sent(None, row, []) == "Add a line."


def _their_item(**held):
    return SimpleNamespace(
        tenant_id=held.get("tenant"),
        what=OtherStockRow.ITEM,
        active=held.get("active", True),
        name="Drop cable",
        sku="CAB-1",
        unit="metre",
    )


def _line(**held):
    return SimpleNamespace(
        tenant_id=held.get("tenant"),
        request=uuid4(),
        item_row=held.get("item_row", uuid4()),
        words=held.get("words"),
        unit=held.get("unit"),
        code=None,
        item_name=None,
    )


def test_a_line_takes_code_name_and_unit_from_their_list() -> None:
    tenant = uuid4()
    line = _line(tenant=tenant)
    db = SimpleNamespace(get=lambda *_: _their_item(tenant=tenant))
    store_request._unit_of(db, line)
    assert (line.code, line.item_name, line.unit) == ("CAB-1", "Drop cable", "metre")


@pytest.mark.parametrize("unit,active", [("roll", True), (None, False)])
def test_another_unit_or_an_item_out_of_use_is_refused(unit, active) -> None:
    tenant = uuid4()
    db = SimpleNamespace(get=lambda *_: _their_item(tenant=tenant, active=active))
    with pytest.raises(BadRequestError):
        store_request._unit_of(db, _line(tenant=tenant, unit=unit))


@pytest.mark.parametrize("sort", [StoreRequestSort.MATERIAL, StoreRequestSort.BUY])
def test_own_words_are_only_to_buy(sort) -> None:
    line = _line(item_row=None, words="A ladder", unit="each")
    db = SimpleNamespace(get=lambda *_: SimpleNamespace(asks_for=sort), new=[])
    if sort == StoreRequestSort.MATERIAL:
        with pytest.raises(BadRequestError, match="their list"):
            store_request._unit_of(db, line)
    else:
        store_request._unit_of(db, line)
        assert line.item_name == "A ladder"


def _asking(values: dict, mine: dict, monkeypatch) -> None:
    """``checked`` for a person without "read all" whose own jobs are ``mine``."""
    person = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(store_request, "signed_in_person", lambda _: person)
    monkeypatch.setattr(store_request, "_jobs_of", lambda _: mine)
    # the query is narrowed to the id named: found where the double holds it
    db = SimpleNamespace(scalar=lambda found: found.asked)
    ctx = SimpleNamespace(db=db, can=lambda _: False)
    store_request.checked(ctx, uuid4(), values)


class _Mine:
    """A select of one's own ids, as a double."""

    selected_columns = (None,)

    def __init__(self, held: object, asked: bool = False) -> None:
        self.held, self.asked = held, asked

    def where(self, _: object) -> _Mine:
        return self

    def limit(self, _: int) -> _Mine:
        return self


@pytest.mark.parametrize("job", ["visit_id", "ticket_id", "task_id"])
def test_one_s_own_visit_ticket_or_task_may_be_asked_for(job, monkeypatch) -> None:
    _asking({job: uuid4()}, {job: _Mine(None, asked=True)}, monkeypatch)


@pytest.mark.parametrize(
    "values",
    [
        {"ticket_id": uuid4()},  # somebody else's
        {"project_id": uuid4()},  # nobody's own job
    ],
)
def test_somebody_else_s_job_needs_read_all(values, monkeypatch) -> None:
    mine = {"ticket_id": _Mine(None, asked=False)}
    with pytest.raises(BadRequestError, match="not a job of yours"):
        _asking(values, mine, monkeypatch)


@pytest.mark.parametrize(
    "store,theirs,said",
    [("MAIN", {"MAIN": "Main"}, None), ("GONE", {"MAIN": "Main"}, "no store GONE")],
)
def test_the_store_is_one_of_the_asked_application_s(
    store, theirs, said, monkeypatch
) -> None:
    monkeypatch.setattr(store_request, "stores", lambda *_: theirs)
    row = SimpleNamespace(store_code=store, tenant_id=uuid4())
    why = store_request.why_not_store(None, row, "erp")
    assert why is None if said is None else said in why


def test_somebody_else_s_request_is_not_a_job_s_to_touch() -> None:
    row = SimpleNamespace(asked_by_ref=str(uuid4()), tenant_id=uuid4())
    assert store_request.may_touch(None, row, row.asked_by_ref)
    assert not store_request.may_touch(None, row, "integration.poll")


@pytest.mark.parametrize(
    "role,held",
    [
        ("field_technician", {"read", "ask"}),
        ("planner", {"read", "ask", "read_all", "approve"}),
        ("stores", {"read", "ask", "read_all"}),
        ("team_lead", {"read", "approve"}),
        ("supervisor", {"read", "read_all"}),
    ],
)
def test_the_roles_hold_what_the_design_says(role: str, held: set[str]) -> None:
    rights = next(x for x in standard_pack().roles if x.slug == role).rights
    found = {x.removeprefix(_RIGHT) for x in rights if x.startswith(_RIGHT)}
    assert found == held


@pytest.mark.parametrize("road", ["change", "add a line", "change one", "remove one"])
@pytest.mark.parametrize("mine", [True, False])
def test_only_whose_request_it_is_changes_it(road, mine, monkeypatch) -> None:
    asker = uuid4()
    person = asker if mine else uuid4()
    request = StoreRequest(id=uuid4(), tenant_id=uuid4(), asked_by_ref=str(asker))
    line = StoreRequestLine(request=request.id)
    db = SimpleNamespace(
        new=[line] if road == "add a line" else [],
        dirty={"change": [request], "change one": [line]}.get(road, []),
        deleted=[line] if road == "remove one" else [],
        get=lambda *_: request,
    )
    monkeypatch.setattr(store_request, "_changed", lambda *_: True)
    # a colleague without "read all"
    monkeypatch.setattr(store_request, "person_now", lambda *_: None)
    if mine:
        store_request._own_drafts_only(db, person)
    else:
        with pytest.raises(ConflictError, match="Somebody else"):
            store_request._own_drafts_only(db, person)


@pytest.mark.parametrize(
    "sort,store", [(StoreRequestSort.MATERIAL, "MAIN"), (StoreRequestSort.BUY, None)]
)
def test_only_material_gets_the_usual_store(sort, store, monkeypatch) -> None:
    monkeypatch.setattr(store_request, "signed_in_person", lambda _: None)
    monkeypatch.setattr(store_request, "resolve", lambda *_, **__: "MAIN")
    row = StoreRequest(tenant_id=uuid4(), asks_for=sort)
    session = SimpleNamespace(new=[row], dirty=[], no_autoflush=nullcontext())
    store_request._filled(session, None, None)
    assert row.store_code == store


def test_only_a_person_s_form_makes_a_request() -> None:
    """``made_by`` names what makes rows besides a form: nothing does. The other
    application's store makes its own records of what it receives."""
    served = resource_of("inventory.store_request")
    held = {t.table: t.writers for t in module.money_tables}

    assert StoreRequest.__kind__.made_by == ()
    assert StoreRequestLine.__kind__.made_by == ()
    assert served is not None and served.kind.create is not None
    assert held["store_requests"] == held["store_request_lines"] == ("forms",)


def test_a_request_is_born_a_draft_and_a_form_names_no_other_status() -> None:
    added: list[StoreRequest] = []
    ctx = SimpleNamespace(
        db=SimpleNamespace(add=added.append, flush=lambda: None), tenant_id=uuid4()
    )

    store_request.create(ctx, uuid4(), {"store": "MAIN"})

    assert added[0].status == StoreRequestStatus.DRAFT
    with pytest.raises(TypeError):
        store_request.create(ctx, uuid4(), {"status": StoreRequestStatus.SENT})


@pytest.mark.parametrize(
    "model,maker",
    [
        (StoreRequestShare, "inventory.store_request_share"),
        (StoreRequestAnswerShare, "inventory.store_requests_taken"),
        (StoreRequestTaken, "dotmac_inventory.store_request_taken:take"),
    ],
)
def test_each_table_between_two_applications_says_who_makes_it(model, maker) -> None:
    declared = model.__table__
    said = kind_of(declared)

    assert said is not None and said.made_by == (maker,)
    assert not said.lifecycle.actions and said.ends
    assert said.no_import
