"""Ready-made sets: what may be declared, what follows from it, and the pauses
between tries. From starter-ready-sets.md, decisions a, b and d."""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel import commands
from dotmac_kernel.automation_port import ReadySet, ReadyStep
from dotmac_kernel.contributions import ContributionError
from dotmac_kernel.doctype import KindError
from dotmac_kernel.person_now import SERVICE_REF
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_sales.ready_set import ADVERT_TO_CUSTOMER
from dotmac_workflow_runtime import automations, ready_steps


def _step(**said: object) -> ReadyStep:
    given = {
        "code": "one",
        "label": "One",
        "record_kind": "lead",
        "event": "made",
        "effect": "task",
    }
    return ReadyStep(**{**given, **said})  # type: ignore[arg-type]


def test_a_set_names_each_step_once() -> None:
    with pytest.raises(KindError):
        ReadySet("a.set", "A", (_step(), _step()))


@pytest.mark.parametrize(
    "said",
    [{"rights": ("billing.invoice.approve",)}, {"effect": "action:reverse"}],
)
def test_no_step_asks_what_no_rule_may(said: dict[str, object]) -> None:
    with pytest.raises(KindError):
        _step(**said)


def test_the_delivered_sales_set_is_off_until_switched_on() -> None:
    assert [step.code for step in ADVERT_TO_CUSTOMER.steps] == [
        "answer_enquiry",
        "quote_turned_down",
    ]
    assert all(step.needs == ("projects",) for step in ADVERT_TO_CUSTOMER.steps)


def test_a_while_on_an_unknown_field_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = SimpleNamespace(model=SimpleNamespace(__table__=SimpleNamespace(columns={})))
    monkeypatch.setattr(ready_steps, "resources", lambda: {"lead": item})
    broken = ReadySet("a.set", "A", (_step(while_=(("quote_id.status", "is", "x"),)),))
    with pytest.raises(ContributionError):
        ready_steps.check_links((broken,))


def test_a_step_whose_record_is_not_here_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ready_steps, "resources", lambda: {})
    assert ready_steps.rights_of(_step()) is None


def test_each_pause_between_tries_is_twice_the_one_before() -> None:
    assert [automations.pause_after(n, 5) for n in (1, 2, 3, 4)] == [
        timedelta(minutes=m) for m in (5, 10, 20, 40)
    ]


@pytest.mark.parametrize(
    ("held", "may"), [({"projects.task.change"}, True), (set(), False)]
)
def test_a_sets_actor_is_no_user_and_asks_with_its_own_rights(
    monkeypatch: pytest.MonkeyPatch, held: set[str], may: bool
) -> None:
    actor = SignedInPerson(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        display_name="Set A",
        email=None,
        audience="staff",
        permissions=frozenset(held),
        session_ref=f"{SERVICE_REF}a.set",
    )
    catalogue = SimpleNamespace(require=lambda code: None)
    monkeypatch.setattr(commands, "active_permissions", lambda: catalogue)
    monkeypatch.setattr(commands, "signed_in_person", lambda db: actor)
    monkeypatch.setattr(
        commands, "authorize_party", lambda db, tenant, party, code: code in held
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda model, key: object()),
        tenant_id=actor.tenant_id,
        actor_id=str(actor.id),
    )
    command = SimpleNamespace(permission="projects.task.change")
    assert commands._permitted(ctx, command, "service") is may
