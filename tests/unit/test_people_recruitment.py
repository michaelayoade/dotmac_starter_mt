"""Recruiting: nothing while off, and only one's own openings."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Party, PartyRoleGrant, Role
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.settings_models import DomainSetting
from dotmac_people import records, recruitment, recruitment_public, work
from dotmac_people.models import Employee
from dotmac_people.settings import (
    RECRUITING,
    RECRUITMENT_LINK,
    RECRUITMENT_PUBLIC,
)
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment, "object_session", lambda row: None)
    monkeypatch.setattr(work, "company_day", lambda db, tenant, at: at.date())


def test_nothing_is_made_while_it_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment, "resolve", lambda *a, **k: False)
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))
    for make in (recruitment.open_one, recruitment.add_recruiter, recruitment.enter):
        with pytest.raises(ConflictError):
            make(ctx, uuid4(), {})


@pytest.mark.parametrize(
    "narrowed",
    [
        recruitment.openings,
        recruitment.recruiters,
        recruitment.applications,
        recruitment.interviews,
        recruitment.notes,
        recruitment.offers,
    ],
)
def test_each_road_asks_who_recruits_and_whether_it_is_still_seen(
    narrowed: Any,
) -> None:
    person = uuid4()
    said = str(narrowed(Viewer(person, lambda code: False, "staff")))
    assert "opening_recruiters.ended_on IS NULL" in said
    assert "job_openings.kept_until >=" in said
    assert "employees.party_id" in said


def test_the_others_notes_wait_for_ones_own() -> None:
    said = str(recruitment.notes(Viewer(uuid4(), lambda code: False, "staff")))
    assert "job_interviewers.answer IS NOT NULL" in said


@pytest.mark.parametrize(
    ("setting", "agreed", "days"), [(365, 180, 180), (90, 180, 90)]
)
def test_nothing_is_seen_longer_than_agreed(
    monkeypatch: pytest.MonkeyPatch, setting: int, agreed: int, days: int
) -> None:
    monkeypatch.setattr(recruitment, "resolve", lambda *a, **k: setting)
    db: Any = SimpleNamespace(scalar=lambda *a: agreed)
    opening = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), kept_until=None)
    recruitment._set_end(db, opening, date(2026, 1, 1))
    assert opening.kept_until == date(2026, 1, 1) + timedelta(days=days)


def test_nothing_is_destroyed_while_it_is_off() -> None:
    assert recruitment.DESTROY is False
    recruitment.destroy_past(None, uuid4(), None)


@pytest.mark.parametrize("name", ["", "Ada", "  Ada  "])
def test_a_hire_needs_both_names(name: str) -> None:
    with pytest.raises(ConflictError):
        recruitment._names(name)


def test_an_offer_with_a_hire_is_not_withdrawn() -> None:
    offer = SimpleNamespace(employee_id=uuid4())
    with pytest.raises(ConflictError):
        recruitment._take_back(None, offer, None, None)


@pytest.mark.usefixtures("_no_session")
def test_a_late_yes_is_refused() -> None:
    offer = SimpleNamespace(
        tenant_id=uuid4(), valid_until=date(2000, 1, 1), answered_on=None
    )
    with pytest.raises(ConflictError):
        recruitment._yes(None, offer, None, None)
    assert offer.answered_on is None


def _row(db: Session, model: Any, **given: Any) -> Any:
    """A row with what is asked, the rest of what must be filled made up."""
    made: dict[Any, Any] = {str: "x", int: 1, bool: True, date: date(2030, 1, 1)}
    for column in model.__table__.columns:
        empty = column.default is None and column.server_default is None
        if column.name not in given and not column.nullable and empty:
            kind = column.type.python_type
            given[column.name] = (
                uuid4()
                if kind is UUID
                else datetime.now(UTC)
                if kind is datetime
                else made[kind]
            )
    row = model(**given)
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("is_super", [True, False])
def test_own_application_is_hidden_from_everybody_but_a_super_administrator(
    is_super: bool,
) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    tables = [
        model.__table__
        for model in (Party, Role, PartyRoleGrant, Employee, records.JobApplication)
    ]
    Base.metadata.create_all(engine, tables=tables)
    tenant, person = uuid4(), uuid4()
    with Session(engine) as db:
        _row(db, Party, id=person, tenant_id=tenant, email="me@example.test")
        role = _row(
            db, Role, tenant_id=tenant, slug=SUPER_ROLE if is_super else "clerk"
        )
        _row(db, PartyRoleGrant, tenant_id=tenant, party_id=person, role_id=role.id)
        mine = _row(
            db, records.JobApplication, tenant_id=tenant, email="me@example.test"
        )
        hidden = recruitment.not_own_application(
            Viewer(person, lambda code: True, "staff")
        )
        found = db.scalars(select(records.JobApplication.id).where(hidden)).all()
        assert found == ([mine.id] if is_super else [])


@pytest.mark.parametrize("name", ["Interview", "Interviewer"])
def test_answers_are_in_no_file(name: str) -> None:
    kind = getattr(records, name).__kind__
    assert kind.no_export and kind.no_import


def test_the_public_page_and_its_switch_are_off() -> None:
    assert RECRUITMENT_PUBLIC.default is False
    assert RECRUITING.default is False


def test_the_words_agreed_say_the_days_and_promise_no_deleting() -> None:
    said = recruitment_public.agreed_words(90)
    assert "90 days" in said
    assert "delete" not in said.lower()


def test_at_most_five_questions_are_asked() -> None:
    opening = SimpleNamespace(questions="a\n\nb\nc\nd\ne\nf\n")
    assert recruitment_public.questions_of(opening) == ["a", "b", "c", "d", "e"]


def test_nothing_is_taken_while_a_switch_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: False)
    recruitment_public.take(None, uuid4(), uuid4(), {})


def test_the_link_asks_a_code_and_shows_two_fields_only() -> None:
    assert recruitment_public.PURPOSE.code_asked
    assert recruitment_public.PURPOSE.fields == ("name", "status")


def test_a_link_is_nothing_while_its_switch_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        recruitment_public,
        "resolve",
        lambda db, spec, **k: spec is not RECRUITMENT_LINK,
    )
    found = SimpleNamespace(destroyed_on=None, seen_until=None, email="a@b.test")
    db = SimpleNamespace(scalar=lambda query: found)
    assert recruitment_public._shown(db, uuid4(), uuid4()) is None
    # the address is still given, or the kernel would say it was changed
    assert recruitment_public._typed(db, uuid4(), uuid4()) == "a@b.test"
    assert RECRUITMENT_LINK.default is False


def test_the_answer_on_the_page_says_the_rule_and_no_more() -> None:
    assert "at most 3" in recruitment_public.thanks(3)


@pytest.mark.parametrize(
    ("changed", "taken"),
    [({}, True), ({"name": "a\x00b"}, False), ({"email": "a@b"}, False)],
)
def test_what_the_page_takes(changed: dict[str, str], taken: bool) -> None:
    given = {"name": "Ada Obi", "email": "ada@example.test", "agree": "on"} | changed
    assert recruitment_public.well_said(given) is taken


def test_without_files_the_page_takes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment_public, "record_files_road", lambda: None)
    assert not recruitment_public.files_taken()


def test_a_refused_file_is_refused_before_the_address_is_looked_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def add(*args: Any) -> None:
        raise ConflictError("Not that kind of file.", code="file_refused")

    monkeypatch.setattr(
        recruitment_public,
        "record_files_road",
        lambda: SimpleNamespace(add=add, discard=None),
    )
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: 5)
    trial = SimpleNamespace(rollback=lambda: None)
    db = SimpleNamespace(begin_nested=lambda: trial)
    with pytest.raises(recruitment_public.FileRefused):
        recruitment_public._try_file(db, uuid4(), b"MZ")


@pytest.mark.parametrize(
    ("changed", "taken"),
    [
        ({"letter": "Dear\u00a0team,\u200d hello\r\n"}, True),
        ({"email": "ada@example\n.test"}, False),
        ({"email": "ada\u200b@example.test"}, False),
    ],
)
def test_a_pasted_letter_and_a_broken_address(
    changed: dict[str, str], taken: bool
) -> None:
    given = {"name": "Ada Obi", "email": "ada@example.test", "agree": "on"} | changed
    assert recruitment_public.well_said(given) is taken


def test_a_file_over_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: 1)
    with pytest.raises(recruitment_public.FileRefused):
        recruitment_public._try_file(None, uuid4(), b"%PDF-" + b"0" * 1024 * 1024)


@pytest.mark.parametrize("name", ["Ada\nObi", "Ada\u202eObi", "Ada\u2028Obi"])
def test_a_name_is_one_line_read_one_way(name: str) -> None:
    given = {"name": name, "email": "ada@example.test", "agree": "on"}
    assert not recruitment_public.well_said(given)


@pytest.mark.parametrize(("length", "status"), [("100", None), (str(9 * 2**20), 413)])
def test_more_than_the_files_and_fields_is_not_read(
    monkeypatch: pytest.MonkeyPatch, length: str, status: int | None
) -> None:
    monkeypatch.setattr(recruitment_public, "_accepting", lambda *a: object())
    monkeypatch.setattr(recruitment_public, "files_taken", lambda: True)
    monkeypatch.setattr(recruitment_public, "most_mb", lambda *a: 5)
    request = SimpleNamespace(method="POST", headers={"content-length": length})
    tenant = SimpleNamespace(id=uuid4())
    if status is None:
        recruitment_public._before_the_form(request, None, tenant)
        return
    with pytest.raises(HTTPException) as refused:
        recruitment_public._before_the_form(request, None, tenant)
    assert refused.value.status_code == status
