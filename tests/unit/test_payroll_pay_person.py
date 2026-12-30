"""D-578: agreed pay and a salary account are for a chosen person, never a typed
name (not run). The road from hiring to payslip is
tests/scenarios/test_new_employee.py, which chooses both from the lists."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_payroll import pay_forms


def _lists(monkeypatch: pytest.MonkeyPatch, person: str) -> None:
    monkeypatch.setattr(
        pay_forms,
        "_payees",
        SimpleNamespace(named=lambda ctx, values: [v for v in values if v == person]),
    )


def _ctx(saved: list, asked: list | None = None) -> SimpleNamespace:
    """The component query is the real one; only its answer is made up."""

    def execute(query: object) -> SimpleNamespace:
        if asked is not None:
            asked.append(str(query))
        return SimpleNamespace(all=lambda: [("BASIC", "Basic salary")])

    db = SimpleNamespace(add=saved.append, execute=execute)
    return SimpleNamespace(tenant_id=uuid4(), db=db)


def test_only_active_components_are_offered_by_their_name() -> None:
    asked: list[str] = []
    assert pay_forms._components(_ctx([], asked)) == [("BASIC", "BASIC Basic salary")]
    assert ".name" in asked[0] and ".status" in asked[0]


def test_the_chosen_persons_id_and_component_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person, saved = str(uuid4()), []
    _lists(monkeypatch, person)
    pay_forms.make_agreement(
        _ctx(saved), uuid4(), {"paid_person": person, "pay_component": "BASIC"}
    )
    assert (saved[0].employee_ref, saved[0].component_code) == (person, "BASIC")


@pytest.mark.parametrize(
    ("make", "given"),
    [
        (pay_forms.make_agreement, {"paid_person": "Ada Obi"}),
        (pay_forms.make_account, {"paid_person": "Ada Obi"}),
        (pay_forms.make_agreement, {"pay_component": "Basic salary"}),
    ],
)
def test_a_typed_name_is_refused(
    monkeypatch: pytest.MonkeyPatch, make, given: dict
) -> None:
    person, saved = str(uuid4()), []
    _lists(monkeypatch, person)
    with pytest.raises(ConflictError):
        make(_ctx(saved), uuid4(), {"paid_person": person, **given})
    assert not saved
