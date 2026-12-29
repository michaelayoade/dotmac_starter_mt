"""An action's questions: declared, typed, and checked on the one road."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_accounting.manifest import module as accounting
from dotmac_kernel import (
    asked_actions,
    doctype,
    doctype_resource,
    page_types,
    record_actions,
    record_kind,
    record_secrets,
)
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype_resource import _tell_written
from dotmac_kernel.exceptions import ConflictError, ForbiddenError, NotFoundError
from dotmac_kernel.list_action import FieldErrors
from dotmac_kernel.suggestions import SuggestedOptions, Suggestion, suggested
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from dotmac_staff_workspace import board
from dotmac_staff_workspace.pages import pages_module
from fastapi import APIRouter


def _action(**more: object) -> doctype.Action:
    return doctype.action(
        "pay", "Pay", right="made.pay", from_states=("approved",), **more
    )


def test_a_question_keeps_its_name() -> None:
    made = _action(ask={"paid_on": doctype.day("Date paid")})
    assert [name for name, _ in made.ask] == ["paid_on"]


@pytest.mark.parametrize("name", ["why", "set_amount", "Paid", "lines"])
def test_a_reserved_name_does_not_start(name: str) -> None:
    with pytest.raises(doctype.KindError):
        _action(ask={name: doctype.day("Date")})


def test_no_rule_answers() -> None:
    with pytest.raises(doctype.KindError):
        _action(ask={"paid_on": doctype.day("Date")}, by_rule=True)


def test_only_a_question_opens_with_something() -> None:
    with pytest.raises(doctype.KindError):
        _action(start={"amount": "balance"})


def test_a_link_keeps_what_narrows_it() -> None:
    made = doctype.link("account", "From", only={"is_cash": True, "holder": "me"})
    said = doctype.field_of(made.column)
    assert said is not None
    assert said.only == (("is_cash", "true"), ("holder", "me"))


def test_a_wrong_filter_name_is_kept_for_the_start_to_refuse() -> None:
    """Planted: ``is_csah`` must stop the start (``check_narrowed_links``)."""
    made = doctype.link("account", "From", only={"is_csah": True})
    said = doctype.field_of(made.column)
    assert said is not None
    assert said.only == (("is_csah", "true"),)


def test_line_sets_are_told_apart_from_the_records_own() -> None:
    made = doctype.action(
        "approve",
        "Approve",
        right="made.approve",
        from_states=("submitted",),
        sets=("note", "lines.approved_amount"),
    )
    assert made.own_sets == ("note",)
    assert made.line_sets == ("approved_amount",)


def test_a_new_line_may_be_given_without_an_account_column() -> None:
    """Planted: whose it is comes from the parent record, never from the form."""
    said = doctype.shown_to("customer", fields=("what",), creates=("what",))
    assert said.account == ""


def test_the_key_is_never_the_account_of_new_records() -> None:
    with pytest.raises(doctype.KindError):
        doctype.shown_to("customer", fields=("what",), creates=("what",), account="id")


def test_an_optional_reference_is_filtered_but_not_sorted() -> None:
    how = {"why": "a record of an optional module", "of": "projects.project"}
    doctype.reference("Project", uses=Use.LIST | Use.FILTER, **how)
    with pytest.raises(doctype.KindError):
        doctype.reference("Project", uses=Use.SORT, **how)


def test_the_owner_is_told_of_a_hidden_value_without_it() -> None:
    """Planted: a hook given the value would show in what it was called with."""
    told: list[tuple[object, ...]] = []
    item = SimpleNamespace(secret_written=lambda *given: told.append(given))
    _tell_written("ctx", item, "record", "account_secret_sealed")  # type: ignore[arg-type]
    assert told == [("ctx", "record", "account_secret_sealed")]


def test_a_suggested_box_takes_only_what_is_suggested_now() -> None:
    """Planted: an old or made-up choice."""
    offered = [Suggestion("a", "Line A", "same amount")]
    asked = suggested("Matches", of=lambda ctx, record_id: offered)
    box = SuggestedOptions(asked).for_record(None, str(uuid.uuid4()))
    assert box.named(None, ["a"]) == (("a", "Line A (same amount)"),)
    offered.clear()
    assert box.named(None, ["a"]) == ()


def test_a_chosen_record_is_looked_at_again_under_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: the record stops being offered between the first look and the
    lock."""
    answers = [[("1", "One")], []]
    locked: list[Any] = []
    value = str(uuid.uuid4())

    class Links:
        def __init__(self, *_: Any, **__: Any) -> None:
            pass

        def named(self, *_: Any) -> Any:
            return answers.pop(0)

    table = sa.Table("places", sa.MetaData(), sa.Column("id", sa.Uuid))
    monkeypatch.setattr(record_kind, "_Links", Links)
    monkeypatch.setattr(doctype_resource, "_linked_data", lambda *_: "x.places")
    monkeypatch.setattr(record_actions, "kind_named", lambda _: (None, table))
    monkeypatch.setattr(record_actions, "_may_lock", lambda *_: True)
    ctx = SimpleNamespace(
        db=SimpleNamespace(execute=locked.append), tenant_id=uuid.uuid4()
    )
    said = SimpleNamespace(link="place", outside=None, only=())
    with pytest.raises(FieldErrors):
        record_actions._still_offered(ctx, [("warehouse", said, value)])
    assert len(locked) == 1


def _hidden_action(*, optional: tuple[str, ...] = ()) -> Any:
    into = SimpleNamespace(key="key_secret_sealed")
    asked = record_secrets.hidden_answer("Wi-Fi key", into=into)
    return SimpleNamespace(ask=(("key", asked),), optional=optional)


def test_a_hidden_answer_is_taken_out_before_anything_sees_it() -> None:
    """Planted: a key typed into a question, on its way to the fingerprint."""
    values: dict[str, Any] = {"key": "made-up-key-1", "note": "x"}
    given = record_actions._hidden_answers(object, _hidden_action(), values)
    assert given == [("key_secret_sealed", "made-up-key-1")]
    assert values == {"note": "x"}


@pytest.mark.parametrize("typed", ["", "********"])
def test_a_refusal_of_a_hidden_answer_never_holds_it(typed: str) -> None:
    with pytest.raises(FieldErrors) as refused:
        record_actions._hidden_answers(object, _hidden_action(), {"key": typed})
    assert not refused.value.values


def test_an_optional_hidden_answer_left_empty_keeps_what_is_there() -> None:
    action = _hidden_action(optional=("key",))
    assert record_actions._hidden_answers(object, action, {"key": ""}) == []


def test_a_listed_name_that_no_kind_has_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a name misspelt in a module that describes its records."""
    kinds = {"mod_people.things": (SimpleNamespace(code="thing"), object)}
    monkeypatch.setattr(doctype_resource, "kinds_by_table", lambda: kinds)
    monkeypatch.setattr(doctype_resource, "NAME_LISTS", {"people.thingg": set()})
    with pytest.raises(ValueError, match="no kind"):
        doctype_resource._check_name_lists()


def test_what_an_action_runs_is_declared_not_guessed() -> None:
    plain = _action(asks=("stock.document.book",))
    assert plain.asks == ("stock.document.book",) and plain.runs == ()
    said = doctype.asked(on="document_id", fill={"day": "made_on"})
    run = _action(asks={"stock.document.book": said})
    assert run.asks == ("stock.document.book",) and run.runs[0][1] is said
    with pytest.raises(doctype.KindError):
        doctype.asked(on=("a_id", "lines.b_id"))


@pytest.mark.parametrize(
    ("filled", "why"), [((None, None), "first"), ((1, 2), "Only one")]
)
def test_none_or_two_references_refuse_with_the_reason(
    filled: tuple[object, object], why: str
) -> None:
    """Planted: a record that names no document, and one that names two."""
    record = SimpleNamespace(visit_id=filled[0], project_id=filled[1])
    said = doctype.asked(on=("visit_id", "project_id"))
    with pytest.raises(ConflictError, match=why):
        asked_actions.targets(object(), object, record, said)


def test_one_reference_names_the_record_and_a_new_one_names_none() -> None:
    record = SimpleNamespace(visit_id=7, project_id=None)
    said = doctype.asked(on=("visit_id", "project_id"))
    assert asked_actions.targets(object(), object, record, said) == [(7, record)]
    made = asked_actions.targets(object(), object, record, doctype.asked())
    assert made == [(None, record)]


def test_a_filled_answer_is_never_the_callers() -> None:
    """Planted: a request that names its own warehouse."""
    said = doctype.asked(fill={"warehouse": "warehouse_id"})
    row = SimpleNamespace(warehouse_id=None)
    given = asked_actions._answers(object(), row, said, {"warehouse": "other"})
    assert given == {}


def test_screen_only_closes_export_and_import_by_the_one_word() -> None:
    """Planted: a list of exceptions whose export nobody remembered to close."""
    made = doctype.kind(
        "exception",
        "Exception",
        read="made.exceptions.read",
        change="made.exceptions.change",
        lifecycle=doctype.none("nothing moves"),
        sees=doctype.EVERYONE_WITH_THE_RIGHT,
        screen_only="Shown on its page only",
    )
    assert made.export_right == "" and made.import_right == ""


def test_a_row_whose_right_is_not_held_is_not_acted_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: an action sent for a row the list never showed."""
    model = SimpleNamespace(__name__="M")
    declared = SimpleNamespace(
        row_right="solver_right", lifecycle=SimpleNamespace(actions=())
    )
    monkeypatch.setattr(record_actions, "_declared", lambda _: declared)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *_: SimpleNamespace(solver_right="made.solve")),
        can=lambda _: False,
    )
    with pytest.raises(NotFoundError):
        record_actions.carry_out(ctx, model, "settle", uuid.uuid4(), key=None)


@pytest.mark.parametrize(
    ("per", "first", "count"),
    [
        ("day", date(2030, 1, 30), 4),
        ("week", date(2030, 1, 28), 1),
        ("month", date(2030, 1, 1), 2),
    ],
)
def test_every_period_is_listed_empty_ones_too(
    per: str, first: date, count: int
) -> None:
    found = page_types.periods(date(2030, 1, 30), date(2030, 2, 2), per)
    assert found[0] == first and len(found) == count


def test_a_file_action_is_refused_off_the_record_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: the same action sent by the API, a row choice or a rule."""
    model = SimpleNamespace(__name__="M")
    monkeypatch.setitem(record_actions._MAKES, (model, "take"), lambda *_: None)
    declared = SimpleNamespace(row_right="", lifecycle=SimpleNamespace(actions=()))
    monkeypatch.setattr(record_actions, "_declared", lambda _: declared)
    with pytest.raises(ForbiddenError):
        record_actions.carry_out(None, model, "take", uuid.uuid4(), key=None)


def test_a_gathering_dashboard_is_offered_the_others_parts() -> None:
    part = page_types.Card("open", LocalizedText("made.open", "Open"), "made.lists")
    host, other = (
        page_types.Dashboard(
            code=code,
            title=LocalizedText("made.title", "Work"),
            address="/work",
            read="made.read",
            parts=(part,),
            gathers=code == "made.work",
        )
        for code in ("made.work", "made.page")
    )
    # two modules, each with the page on its own router, as an app composes them
    modules = []
    for page in (host, other):
        router = APIRouter()
        page_types.page_slot(router, page)
        surface = WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            pages=(page.web_page,),
            supported_ui_contract_versions=frozenset({1}),
        )
        modules.append(SimpleNamespace(web_surfaces=(surface,)))
    found = page_types.gathered(modules)
    assert list(found) == ["made.work"] and list(found["made.work"]) == [
        "made__page__open"
    ]
    assert found["made.work"]["made__page__open"].list_code == "made.lists"


def test_finance_is_offered_the_blocks_of_another_module() -> None:
    found = page_types.gathered([accounting, pages_module])
    offered = found["accounting.finance"]
    assert "staff_workspace__start_finance__bills_waiting" in offered


def test_what_is_bulk_takes_no_value_per_line() -> None:
    with pytest.raises(doctype.KindError, match="bulk"):
        doctype.action(
            "go",
            "Go",
            right="made.go",
            from_states=("new",),
            sets=("lines.quantity",),
            bulk=True,
        )


def test_only_a_list_with_moves_has_a_board(monkeypatch: pytest.MonkeyPatch) -> None:
    still = SimpleNamespace(
        model=SimpleNamespace(
            __kind__=SimpleNamespace(
                lifecycle=SimpleNamespace(actions=(SimpleNamespace(to=""),))
            )
        )
    )
    monkeypatch.setattr(board, "resource_of", lambda _: still)
    assert not board.moving("made.lists")
