"""scripts/press_answers.py on presses written for it. Written new, not run."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from scripts import press_answers


def _ask(name: str, kind: str = "text", required: bool = False) -> SimpleNamespace:
    return SimpleNamespace(name=name, kind=kind, required=required)


def _said(run: Any, *ask: Any, now: Any = None, works_out: Any = None) -> Any:
    spec = {"works_out": works_out}
    return SimpleNamespace(run=run, ask=ask, now=now, spec=spec, opens=True)


def _words(ctx: Any, record_id: Any, values: Mapping[str, Any]) -> Any:
    return {"why": values["why"]}


def _nothing(ctx: Any, record_id: Any, values: Mapping[str, Any]) -> None:
    return None


def _drops(ctx: Any, record_id: Any, values: Mapping[str, Any]) -> None:
    str(values.get("what"))


def _hands_on(ctx: Any, record_id: Any, values: Mapping[str, Any]) -> None:
    print(values)


def test_a_press_that_gives_a_value_back_is_said() -> None:
    assert press_answers.judged(_said(_words, _ask("why"))) == [
        "returns a value: {'why': values['why']}"
    ]


def test_an_answer_the_press_can_not_read_is_said() -> None:
    said = _said(_drops, _ask("what"), _ask("why"))
    assert press_answers.judged(said) == ["never reads: why"]
    assert press_answers.judged(_said(_nothing, _ask("why"))) == ["never reads: why"]


def test_what_may_be_read_is_not_said() -> None:
    assert press_answers.judged(_said(_hands_on, _ask("why"))) == []
    box = _ask("sure", "checkbox", True)
    assert press_answers.judged(_said(_nothing, box)) == []
    opened = _said(_nothing, _ask("seen"), now=lambda ctx, key: {"seen": ""})
    assert press_answers.judged(opened) == []
    previewed = _said(_nothing, _ask("why"), works_out=_words)
    assert press_answers.judged(previewed) == []


def test_a_wrapper_is_read_as_the_function_it_names() -> None:
    def wrapper(*asked: Any) -> Any:
        return _words(*asked)

    wrapper.__dict__["__runs__"] = f"{__name__}:_drops"
    said = _said(wrapper, _ask("what"), _ask("why"))
    assert press_answers.judged(said) == ["never reads: why"]
