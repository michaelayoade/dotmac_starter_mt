"""A visit's questionnaire is one there is (D-1791): the box's choices, the
visit's own check and the kind of visit's setting. Written with the code; not
run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import record_forms
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.record_forms import QuestionnaireChoices, RecordFormsRoad
from dotmac_work_orders import records, settings

TENANT = uuid4()


@pytest.fixture(autouse=True)
def one_questionnaire(monkeypatch: pytest.MonkeyPatch) -> None:
    road = RecordFormsRoad(
        questions=lambda code: ("Site visit", ()) if code == "site_visit" else None,
        answered=lambda ctx, code, subject: False,
        submit=lambda *given: None,
        sent=lambda ctx, key: False,
        listed=lambda: (("site_visit", "Site visit"),),
    )
    monkeypatch.setattr(record_forms, "_ROAD", [road])


def _ctx(held: str | None = None, *, there: bool = True) -> SimpleNamespace:
    row = SimpleNamespace(
        tenant_id=TENANT, questionnaire=held, earning_approved_at=None
    )
    db = SimpleNamespace(get=lambda model, key: row if there else None)
    return SimpleNamespace(tenant_id=TENANT, db=db)


@pytest.mark.parametrize("there", [True, False], ids=["changed", "made"])
def test_an_unknown_code_is_refused_with_a_sentence(there: bool) -> None:
    with pytest.raises(FieldErrors) as refused:
        records.visit_check(_ctx(there=there), uuid4(), {"questionnaire": "typed"})
    assert "no such questionnaire" in (
        refused.value.errors["questionnaire"].word.default
    )


@pytest.mark.parametrize("given", ["site_visit", "", None])
def test_one_there_is_or_none_is_taken(given: str | None) -> None:
    records.visit_check(_ctx(), uuid4(), {"questionnaire": given})


def test_what_is_held_already_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    records.visit_check(_ctx("typed"), uuid4(), {"questionnaire": "typed"})


def test_without_forms_no_code_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(record_forms, "_ROAD", [])
    with pytest.raises(FieldErrors):
        records.visit_check(_ctx(), uuid4(), {"questionnaire": "site_visit"})


def test_the_box_offers_the_declared_and_what_is_held() -> None:
    box = QuestionnaireChoices(object, "questionnaire")
    assert box(_ctx()) == (("site_visit", "Site visit"),)
    assert not box.named(_ctx(), ["typed"])
    held = box.for_record(_ctx("typed"), str(uuid4()))
    assert [code for code, _ in held(_ctx())] == ["site_visit", "typed"]


def test_a_kind_of_visit_names_one_there_is() -> None:
    check = settings.STARTING["repair"].write_check
    assert check is not None
    check(None, TENANT, "minutes=60; questionnaire=site_visit")
    check(None, TENANT, "minutes=60")
    with pytest.raises(ValueError, match='no questionnaire "typed"'):
        check(None, TENANT, "questionnaire=typed; photos=1")
