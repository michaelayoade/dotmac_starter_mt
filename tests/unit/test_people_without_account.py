"""Somebody is added without a sign-in and still named exactly once. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_people import staff_forms
from dotmac_people.contracts import PeopleError
from dotmac_people.settings import MAIL_PAYSLIPS


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"first_name": "Made"},
        {"use_them": "true"},
        {"contact": "a@example.test", "use_them": "true", "first_name": "Made"},
    ],
)
def test_somebody_is_used_or_named_in_full_never_both(values) -> None:
    with pytest.raises(PeopleError):
        staff_forms._the_person(SimpleNamespace(), values)


def test_an_existing_person_is_used_only_with_their_own_address(monkeypatch) -> None:
    person = uuid4()
    monkeypatch.setattr(staff_forms, "_by_email", lambda ctx, contact: [(person, "A")])
    monkeypatch.setattr(staff_forms, "active_contributions", lambda point: ())
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: None),
        tenant_id=uuid4(),
        can=lambda right: False,
    )
    with pytest.raises(PeopleError, match="Use this person"):
        staff_forms._the_person(ctx, {"contact": "a@example.test"})
    said = {"contact": "a@example.test", "use_them": "true"}
    assert staff_forms._the_person(ctx, said) == person


@pytest.mark.parametrize(
    ("rights", "on_staff", "said"),
    [
        ((), None, "Somebody here has that phone or e-mail. Tick 'Use this person'."),
        (("people.employee.read",), None, "Somebody here has that phone or e-mail."),
        (("party.party.read",), None, "That is Made Up. Tick 'Use this person'."),
        ((), uuid4(), "Somebody with that phone or e-mail is already on the staff"),
        (("people.employee.read",), uuid4(), "Made Up is already on the staff"),
        (("party.party.read",), uuid4(), "Made Up is already on the staff"),
    ],
)
def test_a_name_is_said_only_to_who_may_read_it(
    monkeypatch, rights, on_staff, said
) -> None:
    person = uuid4()
    way = SimpleNamespace(
        find=lambda ctx, contact: [(person, "Made Up")],
        asks_rights=("party.party.read",),
    )
    monkeypatch.setattr(staff_forms, "_ways", lambda: [way])
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: on_staff),
        tenant_id=uuid4(),
        can=set(rights).__contains__,
    )
    with pytest.raises(PeopleError) as refused:
        staff_forms._the_person(ctx, {"contact": "a@example.test"})
    assert said in str(refused.value)
    assert ("Made Up" in str(refused.value)) == ("Made Up" in said)


@pytest.mark.parametrize(
    ("rights", "said"),
    [
        ((), "Somebody here has that work e-mail."),
        (("party.party.read",), "That work e-mail is Made Up's."),
    ],
)
def test_the_owner_of_a_work_address_is_named_the_same_way(
    monkeypatch, rights, said
) -> None:
    owner = [(uuid4(), "Made Up")]
    way = SimpleNamespace(
        find=lambda ctx, contact: owner if contact == "w@example.test" else [],
        asks_rights=("party.party.read",),
    )
    monkeypatch.setattr(staff_forms, "_ways", lambda: [way])
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: None),
        tenant_id=uuid4(),
        can=set(rights).__contains__,
    )
    values = {
        "contact": "a@example.test",
        "first_name": "New",
        "last_name": "Person",
        "work_email": "w@example.test",
    }
    with pytest.raises(PeopleError) as refused:
        staff_forms._the_person(ctx, values)
    assert str(refused.value) == said


def test_payslips_leave_by_mail_only_once_the_company_says_so() -> None:
    assert MAIL_PAYSLIPS.default is False
