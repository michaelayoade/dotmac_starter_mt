"""An action, or making and changing, by the module's own command: one road."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import record_actions
from dotmac_kernel.commands import ALREADY_DONE, Answer
from dotmac_kernel.modules import ModuleRegistryError


class Receipt:
    pass


@pytest.fixture
def wired(monkeypatch):
    command = SimpleNamespace(record=Receipt, name="zz.receipt.accept")
    monkeypatch.setattr(record_actions, "_wired", lambda model, code: command)
    monkeypatch.setattr(record_actions, "_OWN", {})
    monkeypatch.setattr(
        record_actions, "run_command", lambda *a: pytest.fail("a second road")
    )


def test_the_action_is_carried_by_the_modules_command_only(wired) -> None:
    asked = []

    def own(ctx, record_id, **said) -> Answer:
        asked.append((record_id, said["reason"]))
        return Answer(ALREADY_DONE, record_id, None, None, None)

    record_actions.carried_by(Receipt, "accept", own)
    one = uuid4()
    staff = SimpleNamespace(audience=record_actions.STAFF)
    record_actions.carry_out(
        staff, Receipt, "accept", one, key=record_actions.Key("form", "k"), reason="r"
    )
    assert asked == [(one, "r")]
    assert record_actions.moves_value(Receipt, "accept")
    with pytest.raises(ModuleRegistryError):
        record_actions.carried_by(Receipt, "accept", own)


def test_questions_are_only_for_a_modules_own_create() -> None:
    from dotmac_kernel import doctype_resource
    from dotmac_kernel.lists import ActionField
    from dotmac_kernel.web_surfaces import LocalizedText

    asked = ActionField("first_name", LocalizedText("zz.first", "First name"))
    with pytest.raises(ValueError, match="own create"):
        doctype_resource.resource(Receipt, ask=(asked,))  # type: ignore[type-var]


def test_a_file_fills_a_question_as_it_fills_a_column() -> None:
    from dotmac_imports.definitions import _asked
    from dotmac_kernel.lists import ActionField
    from dotmac_kernel.web_surfaces import LocalizedText

    word = LocalizedText("zz.kind", "Kind")
    one = ActionField(
        "kind", word, "select", required=True, options=(("a", word), ("b", word))
    )
    made = _asked(one)
    assert made.required and made.choices == ("a", "b")


def test_resource_takes_a_modules_own_actions_sections_and_tabs() -> None:
    from inspect import signature

    from dotmac_kernel.doctype_resource import resource

    asked = signature(resource).parameters
    for name in ("actions", "sections", "panels", "tabs", "saved_filters"):
        assert name in asked


def test_what_is_taken_before_the_record_is_the_modules_own(wired) -> None:
    """D-1319: ``first`` is kept with the command; an action without one holds
    nothing."""
    taken = []

    def own(ctx, record_id, **said) -> Answer:
        return Answer(ALREADY_DONE, record_id, None, None, None)

    record_actions.carried_by(
        Receipt, "accept", own, first=lambda ctx, one: taken.append(one)
    )
    one = uuid4()
    record_actions.take_first(None, Receipt, "accept", one)
    record_actions.take_first(None, Receipt, "other", one)
    assert taken == [one]


def _says_nothing(ctx, record_id, **said):
    return None


def _says_none(ctx, record_id, **said) -> None:
    return None


@pytest.mark.parametrize("run", [_says_nothing, _says_none])
def test_a_function_that_states_no_answer_stops_the_start(wired, run) -> None:
    """D-2451: the road asks its answer for the outcome; None is a server error
    at the first press, so the start names the function instead."""
    with pytest.raises(ModuleRegistryError, match=run.__name__):
        record_actions.carried_by(Receipt, "accept", run)
    assert not record_actions.has_own(Receipt, "accept")
