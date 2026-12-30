"""Confirm with your own code: how it is declared, what is let through, and
that a command is never reached without it."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import confirm_self as step
from dotmac_kernel import list_action
from dotmac_kernel.lists import (
    ACTION_WORDS,
    ActionField,
    ActionRefused,
    ActionSpec,
    ListSpecError,
)
from dotmac_kernel.web_surfaces import LocalizedText as T


def _spec(**how: object) -> ActionSpec:
    return ActionSpec(
        "make_key",
        T("probe.make_key", "Make a key"),
        "probe.manage",
        lambda *a: None,
        confirm_self=True,
        **how,
    )


@pytest.mark.parametrize(
    "how",
    [
        {"bulk": True, "confirm": T("probe.effect", "All of them.")},
        {"fields": (ActionField("own_code", T("probe.code", "Code")),)},
    ],
)
def test_the_declaration_is_one_press_with_no_field_of_that_name(
    how: dict[str, object],
) -> None:
    with pytest.raises(ListSpecError):
        _spec(**how)


def test_no_command_without_the_confirmation() -> None:
    """Rows, previews and any road added later come here without one."""
    target = SimpleNamespace(action=_spec(), record_id=None, version=None)
    ctx = SimpleNamespace(actor_id=str(uuid4()))
    for given in (None, step.Confirmed(str(uuid4()))):
        with pytest.raises(ActionRefused) as said:
            list_action._call_command(ctx, target, {}, None, given)
        assert said.value.word == ACTION_WORDS["own_code_needed"]


def _checked(monkeypatch: pytest.MonkeyPatch, *, enrolled: bool, result: str) -> list:
    tried: list[str] = []
    runtime = SimpleNamespace(tenant_session=lambda tenant: nullcontext(object()))
    monkeypatch.setattr(step, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(step.second_factor, "enrolled", lambda *a, **k: enrolled)

    def check(db: object, **asked: object) -> SimpleNamespace:
        assert asked["recovery"] is False
        tried.append(str(asked["code"]))
        return SimpleNamespace(result=result)

    monkeypatch.setattr(step.second_factor, "check", check)
    return tried


@pytest.mark.parametrize(
    ("enrolled", "result", "word"),
    [
        (True, "refused", "own_code_wrong"),
        (True, "locked", "own_code_locked"),
        (True, "unopenable", "own_code_unopenable"),
        (True, "recovery", "own_code_wrong"),
        (False, "totp", "own_code_not_set_up"),
    ],
)
def test_only_the_authenticator_code_passes(
    monkeypatch: pytest.MonkeyPatch, enrolled: bool, result: str, word: str
) -> None:
    _checked(monkeypatch, enrolled=enrolled, result=result)
    with pytest.raises(ActionRefused) as said:
        step.confirm_self(uuid4(), str(uuid4()), "123456")
    assert said.value.word == ACTION_WORDS[word]


def test_an_empty_box_is_not_a_try(monkeypatch: pytest.MonkeyPatch) -> None:
    tried = _checked(monkeypatch, enrolled=True, result="totp")
    with pytest.raises(ActionRefused):
        step.confirm_self(uuid4(), str(uuid4()), "  ")
    assert tried == []
    actor = str(uuid4())
    assert step.confirm_self(uuid4(), actor, " 123456 ") == step.Confirmed(actor)
    assert tried == ["123456"]


def test_a_form_that_asks_for_the_code_cannot_be_sent_twice() -> None:
    import dotmac_staff_workspace

    text = (
        Path(dotmac_staff_workspace.__file__).parent / "templates/action_form.html"
    ).read_text()
    assert "{% if own_code_label %} data-once{% endif %}" in text


def test_a_wrong_field_does_not_spend_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(*a: object, **k: object) -> None:
        raise ActionRefused("missing")

    spent: list[object] = []
    monkeypatch.setattr(list_action, "clean_action_values", refused)
    monkeypatch.setattr(list_action, "confirm_self", lambda *a: spent.append(a))
    monkeypatch.setattr(list_action, "_first_result", lambda *a: None)
    monkeypatch.setattr(list_action, "replace", lambda ctx, **k: ctx)
    monkeypatch.setattr(list_action, "resolve", lambda *a, **k: 24)
    monkeypatch.setattr(list_action, "purpose_key", lambda purpose: b"key")
    target = SimpleNamespace(
        action=_spec(), record_id=None, version=None, kind="probe", right="probe.read"
    )
    ctx = SimpleNamespace(
        audience=list_action.STAFF,
        can=lambda right: True,
        actor_id=str(uuid4()),
        tenant_id=uuid4(),
        db=object(),
        now=datetime.now(UTC),
    )
    with pytest.raises(ActionRefused):
        list_action.run_target(ctx, target, {}, key="once", own_code="123456")
    assert spent == []
